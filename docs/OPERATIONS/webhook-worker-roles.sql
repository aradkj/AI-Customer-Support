-- =============================================================================
-- Reproducible, Idempotent PostgreSQL Least-Privilege Role Provisioning
-- Phase 6.2.2.1.1 — Executable Provisioning, Ownership Transfer & Verification
-- =============================================================================
--
-- REQUIRED EXECUTION IDENTITY:
--   Run as the privileged migration / bootstrap identity AFTER `alembic upgrade head`.
--   That identity must be able to:
--     1. CREATE / ALTER roles (CREATEROLE or superuser; BYPASSRLS reconciliation requires
--        a superuser or a role with explicit ADMIN privilege on BYPASSRLS in PG 16+).
--     2. GRANT / REVOKE privileges on schema `public`, target tables, and the discovery RPC.
--     3. Transfer ownership of `public.webhook_worker_discover_due_orgs(timestamptz, integer)`
--        to `webhook_discovery_owner` (requires membership in the target role OR superuser).
--
-- POST-RUN PASSWORD STEP:
--   This script intentionally sets placeholder passwords only when creating new roles.
--   Immediately set strong KMS-managed passwords for `app_runtime` and `webhook_worker`:
--     ALTER ROLE app_runtime PASSWORD '<kms-secret>';
--     ALTER ROLE webhook_worker PASSWORD '<kms-secret>';
--
-- OWNERSHIP-TRANSFER STRATEGY:
--   PostgreSQL requires the target owner (`webhook_discovery_owner`) to hold CREATE on the
--   containing schema (`public`) during `ALTER FUNCTION ... OWNER TO ...`.
--   This script wraps the transfer with a temporary `GRANT CREATE`, executes `ALTER FUNCTION`,
--   and IMMEDIATELY executes `REVOKE CREATE`, then asserts via catalog checks that neither
--   `webhook_discovery_owner` nor `webhook_worker` retains CREATE on `public`.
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
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app_runtime') THEN
        CREATE ROLE app_runtime LOGIN PASSWORD 'REPLACE_WITH_KMS_SECRET_API'
            NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE;
    ELSE
        ALTER ROLE app_runtime LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE;
    END IF;
END $$;
GRANT USAGE ON SCHEMA public TO app_runtime;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO app_runtime;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO app_runtime;
REVOKE ALL ON TABLE public.webhook_scheduler_state FROM app_runtime;
REVOKE CREATE ON SCHEMA public FROM app_runtime;

-- 2. Dedicated NON-LOGIN owner role for the minimal tenant-discovery SECURITY DEFINER RPC.
--    Holds BYPASSRLS ONLY so it can return eligible organization_id values without exposing
--    any payloads, ticket data, or secrets to webhook_worker.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'webhook_discovery_owner') THEN
        CREATE ROLE webhook_discovery_owner NOLOGIN
            NOSUPERUSER BYPASSRLS NOCREATEDB NOCREATEROLE;
    ELSE
        ALTER ROLE webhook_discovery_owner NOLOGIN NOSUPERUSER BYPASSRLS NOCREATEDB NOCREATEROLE;
    END IF;
END $$;
GRANT USAGE ON SCHEMA public TO webhook_discovery_owner;
GRANT SELECT (
    organization_id,
    status,
    terminal_failure,
    attempts,
    max_attempts,
    next_retry_at,
    lease_expires_at
) ON TABLE public.webhook_deliveries TO webhook_discovery_owner;
GRANT SELECT, UPDATE ON TABLE public.webhook_scheduler_state TO webhook_discovery_owner;

-- Safe temporary CREATE grant ONLY for the duration of ownership transfer.
GRANT CREATE ON SCHEMA public TO webhook_discovery_owner;
ALTER FUNCTION public.webhook_worker_discover_due_orgs(timestamptz, integer)
    OWNER TO webhook_discovery_owner;
REVOKE CREATE ON SCHEMA public FROM webhook_discovery_owner;
REVOKE ALL ON FUNCTION public.webhook_worker_discover_due_orgs(timestamptz, integer) FROM PUBLIC;

-- 3. Dedicated webhook worker runtime role (NOSUPERUSER NOBYPASSRLS; cannot SET ROLE to owner)
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'webhook_worker') THEN
        CREATE ROLE webhook_worker LOGIN PASSWORD 'REPLACE_WITH_KMS_SECRET_WORKER'
            NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE;
    ELSE
        ALTER ROLE webhook_worker LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE;
    END IF;
END $$;
REVOKE webhook_discovery_owner FROM webhook_worker;
REVOKE app_runtime FROM webhook_worker;
GRANT USAGE ON SCHEMA public TO webhook_worker;
REVOKE CREATE ON SCHEMA public FROM webhook_worker;
REVOKE ALL ON TABLE public.webhook_scheduler_state FROM webhook_worker;
GRANT SELECT, UPDATE ON TABLE public.webhook_deliveries TO webhook_worker;
GRANT SELECT, UPDATE ON TABLE public.integration_instances TO webhook_worker;
GRANT INSERT ON TABLE public.audit_events TO webhook_worker;
GRANT EXECUTE ON FUNCTION public.webhook_worker_discover_due_orgs(timestamptz, integer)
    TO webhook_worker;

-- 4. Comprehensive fail-closed catalog verification
DO $$
DECLARE
    v_ok boolean;
    v_owner name;
    v_proacl aclitem[];
    v_tbl text;
    v_rls boolean;
    v_force_rls boolean;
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

    -- Function owner & ACL (PUBLIC must NOT retain EXECUTE; webhook_worker MUST have EXECUTE)
    SELECT pg_get_userbyid(p.proowner), p.proacl
    INTO v_owner, v_proacl
    FROM pg_proc p
    WHERE p.oid = v_fn;

    IF v_owner IS DISTINCT FROM 'webhook_discovery_owner' THEN
        RAISE EXCEPTION 'webhook_worker_discover_due_orgs owner must be webhook_discovery_owner, got %', v_owner;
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

    RAISE NOTICE 'OK: All Phase 6.2.2.1.1 role, ACL, ownership, and FORCE RLS assertions passed.';
END $$;
