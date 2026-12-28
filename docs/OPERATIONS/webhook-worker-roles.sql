-- Reproducible PostgreSQL Least-Privilege Role Provisioning (Phase 6.2.2)
-- Run as a privileged bootstrap/deployment identity AFTER `alembic upgrade head`.
-- Replace placeholder passwords with strong secrets from your KMS / secrets manager.

-- 1. API runtime role (no superuser, no bypass RLS)
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app_runtime') THEN
        CREATE ROLE app_runtime LOGIN PASSWORD 'REPLACE_WITH_KMS_SECRET_API'
            NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE;
    END IF;
END $$;
GRANT USAGE ON SCHEMA public TO app_runtime;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO app_runtime;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO app_runtime;
REVOKE ALL ON TABLE public.webhook_scheduler_state FROM app_runtime;

-- 2. Dedicated NON-LOGIN owner role for the minimal tenant-discovery SECURITY DEFINER RPC.
--    Holds BYPASSRLS ONLY so it can return eligible organization_id values without exposing
--    any payloads, ticket data, or secrets to webhook_worker.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'webhook_discovery_owner') THEN
        CREATE ROLE webhook_discovery_owner NOLOGIN
            NOSUPERUSER BYPASSRLS NOCREATEDB NOCREATEROLE;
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

-- Transfer RPC ownership to the dedicated NOLOGIN role.
ALTER FUNCTION public.webhook_worker_discover_due_orgs(timestamptz, integer)
    OWNER TO webhook_discovery_owner;
REVOKE ALL ON FUNCTION public.webhook_worker_discover_due_orgs(timestamptz, integer) FROM PUBLIC;

-- 3. Dedicated webhook worker runtime role (NOSUPERUSER NOBYPASSRLS; cannot SET ROLE to owner)
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'webhook_worker') THEN
        CREATE ROLE webhook_worker LOGIN PASSWORD 'REPLACE_WITH_KMS_SECRET_WORKER'
            NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE;
    END IF;
END $$;
GRANT USAGE ON SCHEMA public TO webhook_worker;
GRANT SELECT, UPDATE ON TABLE public.webhook_deliveries TO webhook_worker;
GRANT SELECT, UPDATE ON TABLE public.integration_instances TO webhook_worker;
GRANT INSERT ON TABLE public.audit_events TO webhook_worker;
GRANT EXECUTE ON FUNCTION public.webhook_worker_discover_due_orgs(timestamptz, integer)
    TO webhook_worker;
REVOKE ALL ON TABLE public.webhook_scheduler_state FROM webhook_worker;
