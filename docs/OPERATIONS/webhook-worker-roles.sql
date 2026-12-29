-- =============================================================================
-- Reproducible, Idempotent PostgreSQL Least-Privilege Role Provisioning
-- Phase 6.2.2.1.2 — Non-Superuser Validation & SECURITY DEFINER Boundary Audit
-- =============================================================================
--
-- POSTGRESQL 16 PRIVILEGE BOUNDARY (Bootstrap vs Routine):
--   * Setting/revoking the `BYPASSRLS` attribute strictly requires SUPERUSER in PG 16.
--     Initial creation or attribute drift reconciliation for `BYPASSRLS` MUST run as
--     the privileged bootstrap identity.
--   * Once role attributes match the contract, routine ACL verification and idempotent
--     re-execution of this script do NOT require `SUPERUSER` or `BYPASSRLS` if the
--     provisioning identity owns the function/tables (or has ADMIN/GRANT OPTION).
--
-- OWNERSHIP-TRANSFER STRATEGY:
--   PostgreSQL requires the target owner (`webhook_discovery_owner`) to hold CREATE on the
--   containing schema (`public`) during `ALTER FUNCTION ... OWNER TO ...`.
--   This script grants CREATE only when needed for transfer, performs `ALTER FUNCTION`,
--   and IMMEDIATELY revokes CREATE, then fails closed if any role retains CREATE on `public`.
-- =============================================================================

-- 0. Fail fast if prerequisite migration objects are missing.
DO $$
BEGIN
    IF to_regclass('public.webhook_deliveries') IS NULL
       OR to_regclass('public.integration_instances') IS NULL
       OR to_regclass('public.audit_events') IS NULL
       OR to_regclass('public.webhook_scheduler_state') IS NULL THEN
        RAISE EXCEPTION 'Prerequisite tables missing. Run `alembic upgrade head` before provisioning roles.';
    END IF;
    IF to_regprocedure('public.webhook_worker_discover_due_orgs(timestamptz,integer)') IS NULL THEN
        RAISE EXCEPTION 'Prerequisite function public.webhook_worker_discover_due_orgs(timestamptz, integer) missing. Run `alembic upgrade head` first.';
    END IF;
END $$;

-- 1. API runtime role (LOGIN, NOSUPERUSER, NOBYPASSRLS, NOCREATEDB, NOCREATEROLE)
--    Conditional ALTER avoids requiring superuser when attributes are already compliant.
DO $$
DECLARE
    v_ok boolean;
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app_runtime') THEN
        CREATE ROLE app_runtime LOGIN PASSWORD 'REPLACE_WITH_KMS_SECRET_API'
            NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE;
    ELSE
        SELECT (rolcanlogin AND NOT rolsuper AND NOT rolbypassrls AND NOT rolcreatedb AND NOT rolcreaterole)
        INTO v_ok FROM pg_roles WHERE rolname = 'app_runtime';
        IF v_ok IS DISTINCT FROM true THEN
            ALTER ROLE app_runtime LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE;
        END IF;
    END IF;
END $$;

-- 2. Dedicated NON-LOGIN owner role for the minimal tenant-discovery SECURITY DEFINER RPC.
--    Holds BYPASSRLS ONLY so it can return eligible organization_id values without exposing
--    any payloads, ticket data, or secrets to webhook_worker.
DO $$
DECLARE
    v_ok boolean;
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'webhook_discovery_owner') THEN
        CREATE ROLE webhook_discovery_owner NOLOGIN
            NOSUPERUSER BYPASSRLS NOCREATEDB NOCREATEROLE;
    ELSE
        SELECT (NOT rolcanlogin AND NOT rolsuper AND rolbypassrls AND NOT rolcreatedb AND NOT rolcreaterole)
        INTO v_ok FROM pg_roles WHERE rolname = 'webhook_discovery_owner';
        IF v_ok IS DISTINCT FROM true THEN
            ALTER ROLE webhook_discovery_owner NOLOGIN NOSUPERUSER BYPASSRLS NOCREATEDB NOCREATEROLE;
        END IF;
    END IF;
END $$;

-- 3. Dedicated webhook worker runtime role (NOSUPERUSER NOBYPASSRLS; cannot SET ROLE to owner)
DO $$
DECLARE
    v_ok boolean;
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'webhook_worker') THEN
        CREATE ROLE webhook_worker LOGIN PASSWORD 'REPLACE_WITH_KMS_SECRET_WORKER'
            NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE;
    ELSE
        SELECT (rolcanlogin AND NOT rolsuper AND NOT rolbypassrls AND NOT rolcreatedb AND NOT rolcreaterole)
        INTO v_ok FROM pg_roles WHERE rolname = 'webhook_worker';
        IF v_ok IS DISTINCT FROM true THEN
            ALTER ROLE webhook_worker LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE;
        END IF;
    END IF;
END $$;

-- 4. Grants, ownership transfer (conditional temp CREATE), and revocations
DO $$
DECLARE
    v_fn regprocedure := 'public.webhook_worker_discover_due_orgs(timestamptz,integer)';
    v_owner name;
BEGIN
    -- Membership isolation (only revoke if currently present)
    IF pg_has_role('webhook_worker', 'webhook_discovery_owner', 'MEMBER') THEN
        REVOKE webhook_discovery_owner FROM webhook_worker;
    END IF;
    IF pg_has_role('webhook_worker', 'app_runtime', 'MEMBER') THEN
        REVOKE app_runtime FROM webhook_worker;
    END IF;

    -- Transfer ownership only when not already owned by webhook_discovery_owner.
    SELECT pg_get_userbyid(p.proowner) INTO v_owner FROM pg_proc p WHERE p.oid = v_fn;
    IF v_owner IS DISTINCT FROM 'webhook_discovery_owner' THEN
        GRANT CREATE ON SCHEMA public TO webhook_discovery_owner;
        ALTER FUNCTION public.webhook_worker_discover_due_orgs(timestamptz, integer)
            OWNER TO webhook_discovery_owner;
        REVOKE CREATE ON SCHEMA public FROM webhook_discovery_owner;
    END IF;

    -- Ensure no lingering CREATE privileges on schema public for runtime or discovery roles.
    IF has_schema_privilege('webhook_discovery_owner', 'public', 'CREATE') THEN
        REVOKE CREATE ON SCHEMA public FROM webhook_discovery_owner;
    END IF;
    IF has_schema_privilege('webhook_worker', 'public', 'CREATE') THEN
        REVOKE CREATE ON SCHEMA public FROM webhook_worker;
    END IF;
    IF has_schema_privilege('app_runtime', 'public', 'CREATE') THEN
        REVOKE CREATE ON SCHEMA public FROM app_runtime;
    END IF;
END $$;

-- Apply minimal grants only when missing or drifted (allows routine NOSUPERUSER
-- verification identity `webhook_deployer` to run the entire script idempotently
-- without requiring broad table ownership or GRANT OPTION).
DO $$
BEGIN
    IF NOT has_schema_privilege('app_runtime', 'public', 'USAGE') THEN
        GRANT USAGE ON SCHEMA public TO app_runtime;
    END IF;
    IF NOT has_table_privilege('app_runtime', 'public.webhook_deliveries', 'SELECT')
       OR NOT has_table_privilege('app_runtime', 'public.webhook_deliveries', 'INSERT')
       OR NOT has_table_privilege('app_runtime', 'public.webhook_deliveries', 'UPDATE')
       OR NOT has_table_privilege('app_runtime', 'public.webhook_deliveries', 'DELETE') THEN
        GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO app_runtime;
        GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO app_runtime;
    END IF;
    IF has_table_privilege('app_runtime', 'public.webhook_scheduler_state', 'SELECT')
       OR has_table_privilege('app_runtime', 'public.webhook_scheduler_state', 'INSERT')
       OR has_table_privilege('app_runtime', 'public.webhook_scheduler_state', 'UPDATE')
       OR has_table_privilege('app_runtime', 'public.webhook_scheduler_state', 'DELETE') THEN
        REVOKE ALL ON TABLE public.webhook_scheduler_state FROM app_runtime;
    END IF;

    IF NOT has_schema_privilege('webhook_discovery_owner', 'public', 'USAGE') THEN
        GRANT USAGE ON SCHEMA public TO webhook_discovery_owner;
    END IF;
    IF NOT has_column_privilege('webhook_discovery_owner', 'public.webhook_deliveries', 'organization_id', 'SELECT')
       OR NOT has_column_privilege('webhook_discovery_owner', 'public.webhook_deliveries', 'status', 'SELECT')
       OR NOT has_column_privilege('webhook_discovery_owner', 'public.webhook_deliveries', 'terminal_failure', 'SELECT')
       OR NOT has_column_privilege('webhook_discovery_owner', 'public.webhook_deliveries', 'attempts', 'SELECT')
       OR NOT has_column_privilege('webhook_discovery_owner', 'public.webhook_deliveries', 'max_attempts', 'SELECT')
       OR NOT has_column_privilege('webhook_discovery_owner', 'public.webhook_deliveries', 'next_retry_at', 'SELECT')
       OR NOT has_column_privilege('webhook_discovery_owner', 'public.webhook_deliveries', 'lease_expires_at', 'SELECT') THEN
        GRANT SELECT (
            organization_id,
            status,
            terminal_failure,
            attempts,
            max_attempts,
            next_retry_at,
            lease_expires_at
        ) ON TABLE public.webhook_deliveries TO webhook_discovery_owner;
    END IF;
    IF NOT has_table_privilege('webhook_discovery_owner', 'public.webhook_scheduler_state', 'SELECT')
       OR NOT has_table_privilege('webhook_discovery_owner', 'public.webhook_scheduler_state', 'UPDATE') THEN
        GRANT SELECT, UPDATE ON TABLE public.webhook_scheduler_state TO webhook_discovery_owner;
    END IF;
    IF EXISTS (
        SELECT 1
        FROM pg_proc p
        CROSS JOIN LATERAL aclexplode(COALESCE(p.proacl, ARRAY[]::aclitem[])) a
        WHERE p.oid = 'public.webhook_worker_discover_due_orgs(timestamptz,integer)'::regprocedure
          AND a.grantee = 0
          AND a.privilege_type = 'EXECUTE'
    ) OR (
        SELECT proacl IS NULL FROM pg_proc
        WHERE oid = 'public.webhook_worker_discover_due_orgs(timestamptz,integer)'::regprocedure
    ) THEN
        REVOKE ALL ON FUNCTION public.webhook_worker_discover_due_orgs(timestamptz, integer) FROM PUBLIC;
    END IF;

    IF NOT has_schema_privilege('webhook_worker', 'public', 'USAGE') THEN
        GRANT USAGE ON SCHEMA public TO webhook_worker;
    END IF;
    IF has_table_privilege('webhook_worker', 'public.webhook_scheduler_state', 'SELECT')
       OR has_table_privilege('webhook_worker', 'public.webhook_scheduler_state', 'INSERT')
       OR has_table_privilege('webhook_worker', 'public.webhook_scheduler_state', 'UPDATE')
       OR has_table_privilege('webhook_worker', 'public.webhook_scheduler_state', 'DELETE') THEN
        REVOKE ALL ON TABLE public.webhook_scheduler_state FROM webhook_worker;
    END IF;
    IF NOT has_table_privilege('webhook_worker', 'public.webhook_deliveries', 'SELECT')
       OR NOT has_table_privilege('webhook_worker', 'public.webhook_deliveries', 'UPDATE') THEN
        GRANT SELECT, UPDATE ON TABLE public.webhook_deliveries TO webhook_worker;
    END IF;
    IF NOT has_table_privilege('webhook_worker', 'public.integration_instances', 'SELECT')
       OR NOT has_table_privilege('webhook_worker', 'public.integration_instances', 'UPDATE') THEN
        GRANT SELECT, UPDATE ON TABLE public.integration_instances TO webhook_worker;
    END IF;
    IF NOT has_table_privilege('webhook_worker', 'public.audit_events', 'INSERT') THEN
        GRANT INSERT ON TABLE public.audit_events TO webhook_worker;
    END IF;
    IF NOT has_function_privilege(
        'webhook_worker',
        'public.webhook_worker_discover_due_orgs(timestamptz,integer)'::regprocedure,
        'EXECUTE'
    ) THEN
        GRANT EXECUTE ON FUNCTION public.webhook_worker_discover_due_orgs(timestamptz, integer)
            TO webhook_worker;
    END IF;
END $$;

-- 5. Comprehensive fail-closed catalog & SECURITY DEFINER boundary verification
DO $$
DECLARE
    v_ok boolean;
    v_owner name;
    v_prosecdef boolean;
    v_lang name;
    v_proconfig text[];
    v_proacl aclitem[];
    v_tbl text;
    v_rls boolean;
    v_force_rls boolean;
    v_unexpected_exec text;
    v_fn regprocedure := 'public.webhook_worker_discover_due_orgs(timestamptz,integer)';
BEGIN
    -- Role attributes
    SELECT (rolcanlogin AND NOT rolsuper AND NOT rolbypassrls AND NOT rolcreatedb AND NOT rolcreaterole)
    INTO v_ok FROM pg_roles WHERE rolname = 'app_runtime';
    IF v_ok IS DISTINCT FROM true THEN
        RAISE EXCEPTION 'app_runtime role attributes violate least-privilege contract';
    END IF;

    SELECT (rolcanlogin AND NOT rolsuper AND NOT rolbypassrls AND NOT rolcreatedb AND NOT rolcreaterole)
    INTO v_ok FROM pg_roles WHERE rolname = 'webhook_worker';
    IF v_ok IS DISTINCT FROM true THEN
        RAISE EXCEPTION 'webhook_worker role attributes violate least-privilege contract';
    END IF;

    SELECT (NOT rolcanlogin AND NOT rolsuper AND rolbypassrls AND NOT rolcreatedb AND NOT rolcreaterole)
    INTO v_ok FROM pg_roles WHERE rolname = 'webhook_discovery_owner';
    IF v_ok IS DISTINCT FROM true THEN
        RAISE EXCEPTION 'webhook_discovery_owner role attributes violate least-privilege contract';
    END IF;

    -- Membership isolation (blocks direct & indirect SET ROLE escalation)
    IF pg_has_role('webhook_worker', 'webhook_discovery_owner', 'MEMBER') THEN
        RAISE EXCEPTION 'webhook_worker must NOT be a member of webhook_discovery_owner';
    END IF;
    IF pg_has_role('webhook_worker', 'app_runtime', 'MEMBER') THEN
        RAISE EXCEPTION 'webhook_worker must NOT be a member of app_runtime';
    END IF;

    -- Schema CREATE privileges MUST NOT persist
    IF has_schema_privilege('webhook_discovery_owner', 'public', 'CREATE') THEN
        RAISE EXCEPTION 'webhook_discovery_owner must NOT retain CREATE on schema public';
    END IF;
    IF has_schema_privilege('webhook_worker', 'public', 'CREATE') THEN
        RAISE EXCEPTION 'webhook_worker must NOT have CREATE on schema public';
    END IF;
    IF has_schema_privilege('app_runtime', 'public', 'CREATE') THEN
        RAISE EXCEPTION 'app_runtime must NOT have CREATE on schema public';
    END IF;

    -- SECURITY DEFINER function metadata, search_path, language, owner & exact ACL
    SELECT pg_get_userbyid(p.proowner), p.prosecdef, l.lanname, p.proconfig, p.proacl
    INTO v_owner, v_prosecdef, v_lang, v_proconfig, v_proacl
    FROM pg_proc p
    JOIN pg_language l ON l.oid = p.prolang
    WHERE p.oid = v_fn;

    IF v_owner IS DISTINCT FROM 'webhook_discovery_owner' THEN
        RAISE EXCEPTION 'webhook_worker_discover_due_orgs owner must be webhook_discovery_owner, got %', v_owner;
    END IF;
    IF v_prosecdef IS DISTINCT FROM true THEN
        RAISE EXCEPTION 'webhook_worker_discover_due_orgs must be SECURITY DEFINER';
    END IF;
    IF v_lang IS DISTINCT FROM 'plpgsql' THEN
        RAISE EXCEPTION 'webhook_worker_discover_due_orgs language must be plpgsql, got %', v_lang;
    END IF;
    IF v_proconfig IS DISTINCT FROM ARRAY['search_path=public, pg_temp']::text[] THEN
        RAISE EXCEPTION 'webhook_worker_discover_due_orgs search_path config mismatch: %', v_proconfig;
    END IF;
    IF v_proacl IS NULL THEN
        RAISE EXCEPTION 'webhook_worker_discover_due_orgs has default NULL ACL (PUBLIC EXECUTE allowed)';
    END IF;
    IF EXISTS (
        SELECT 1
        FROM aclexplode(v_proacl) a
        WHERE a.grantee = 0 AND a.privilege_type = 'EXECUTE'
    ) THEN
        RAISE EXCEPTION 'PUBLIC must NOT have EXECUTE on webhook_worker_discover_due_orgs';
    END IF;
    IF NOT has_function_privilege('webhook_worker', v_fn, 'EXECUTE') THEN
        RAISE EXCEPTION 'webhook_worker must have EXECUTE on webhook_worker_discover_due_orgs';
    END IF;
    -- No unexpected grantee beyond owner and webhook_worker may hold EXECUTE.
    SELECT string_agg(pg_get_userbyid(a.grantee), ', ')
    INTO v_unexpected_exec
    FROM aclexplode(v_proacl) a
    WHERE a.privilege_type = 'EXECUTE'
      AND a.grantee <> 0
      AND pg_get_userbyid(a.grantee) NOT IN ('webhook_discovery_owner', 'webhook_worker');
    IF v_unexpected_exec IS NOT NULL THEN
        RAISE EXCEPTION 'Unexpected roles hold EXECUTE on discovery RPC: %', v_unexpected_exec;
    END IF;

    -- Exact discovery owner privilege surface (no payload/secrets/unrelated tables)
    IF has_column_privilege('webhook_discovery_owner', 'public.webhook_deliveries', 'payload_json', 'SELECT') THEN
        RAISE EXCEPTION 'webhook_discovery_owner must NOT have SELECT on webhook_deliveries.payload_json';
    END IF;
    IF has_table_privilege('webhook_discovery_owner', 'public.integration_instances', 'SELECT') THEN
        RAISE EXCEPTION 'webhook_discovery_owner must NOT have SELECT on integration_instances';
    END IF;
    IF has_table_privilege('webhook_discovery_owner', 'public.tickets', 'SELECT') THEN
        RAISE EXCEPTION 'webhook_discovery_owner must NOT have SELECT on tickets';
    END IF;
    IF has_table_privilege('webhook_discovery_owner', 'public.audit_events', 'SELECT') THEN
        RAISE EXCEPTION 'webhook_discovery_owner must NOT have SELECT on audit_events';
    END IF;
    IF has_table_privilege('webhook_discovery_owner', 'public.users', 'SELECT') THEN
        RAISE EXCEPTION 'webhook_discovery_owner must NOT have SELECT on users';
    END IF;
    IF has_table_privilege('webhook_discovery_owner', 'public.webhook_scheduler_state', 'DELETE')
       OR has_table_privilege('webhook_discovery_owner', 'public.webhook_scheduler_state', 'INSERT') THEN
        RAISE EXCEPTION 'webhook_discovery_owner must only have SELECT/UPDATE on webhook_scheduler_state';
    END IF;

    -- Control-plane scheduler state table MUST be inaccessible to runtime roles
    IF has_table_privilege('webhook_worker', 'public.webhook_scheduler_state', 'SELECT')
       OR has_table_privilege('webhook_worker', 'public.webhook_scheduler_state', 'INSERT')
       OR has_table_privilege('webhook_worker', 'public.webhook_scheduler_state', 'UPDATE')
       OR has_table_privilege('webhook_worker', 'public.webhook_scheduler_state', 'DELETE') THEN
        RAISE EXCEPTION 'webhook_worker must NOT have direct access to public.webhook_scheduler_state';
    END IF;
    IF has_table_privilege('app_runtime', 'public.webhook_scheduler_state', 'SELECT')
       OR has_table_privilege('app_runtime', 'public.webhook_scheduler_state', 'INSERT')
       OR has_table_privilege('app_runtime', 'public.webhook_scheduler_state', 'UPDATE')
       OR has_table_privilege('app_runtime', 'public.webhook_scheduler_state', 'DELETE') THEN
        RAISE EXCEPTION 'app_runtime must NOT have direct access to public.webhook_scheduler_state';
    END IF;

    -- Required worker table privileges
    IF NOT (
        has_table_privilege('webhook_worker', 'public.webhook_deliveries', 'SELECT')
        AND has_table_privilege('webhook_worker', 'public.webhook_deliveries', 'UPDATE')
        AND has_table_privilege('webhook_worker', 'public.integration_instances', 'SELECT')
        AND has_table_privilege('webhook_worker', 'public.integration_instances', 'UPDATE')
        AND has_table_privilege('webhook_worker', 'public.audit_events', 'INSERT')
    ) THEN
        RAISE EXCEPTION 'webhook_worker is missing required least-privilege table grants';
    END IF;

    -- Required FORCE ROW LEVEL SECURITY on core tenant-owned tables
    FOREACH v_tbl IN ARRAY ARRAY[
        'public.organizations',
        'public.tickets',
        'public.integration_instances',
        'public.webhook_deliveries',
        'public.audit_events'
    ] LOOP
        SELECT c.relrowsecurity, c.relforcerowsecurity
        INTO v_rls, v_force_rls
        FROM pg_class c
        WHERE c.oid = to_regclass(v_tbl);
        IF v_rls IS DISTINCT FROM true OR v_force_rls IS DISTINCT FROM true THEN
            RAISE EXCEPTION 'Table % must have ENABLE + FORCE ROW LEVEL SECURITY (rls=%, force=%)',
                v_tbl, v_rls, v_force_rls;
        END IF;
    END LOOP;

    RAISE NOTICE 'OK: All Phase 6.2.2.1.2 role, SECURITY DEFINER, ACL, privilege-surface, and FORCE RLS assertions passed.';
END $$;
