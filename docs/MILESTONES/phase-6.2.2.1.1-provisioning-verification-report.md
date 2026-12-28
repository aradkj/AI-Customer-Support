# Phase 6.2.2.1.1 Milestone Report — Executable Least-Privilege Provisioning, Ownership Transfer & Catalog Verification

## Metadata

- **Milestone:** Phase 6.2.2.1.1 — Executable Least-Privilege Provisioning, Ownership Transfer & Catalog Verification
- **Repository:** `https://github.com/aradkj/AI-Customer-Support.git`
- **Branch:** `main`
- **Starting HEAD:** `cfda3fad97c839abd14210caf232e7e5e853a43a`
- **Implementation Commit:** `6813b56a4268ec78db6f8c6a007a30c8371c154e`
- **Architecture:** Modular Monolith + single-agent **LangGraph** workflow + React 18 / TypeScript / Vite 6

## Summary of Changes

### 1. Executable Operational Script & Ownership Transfer (`docs/OPERATIONS/webhook-worker-roles.sql`)
- Fixed the ownership-transfer sequence:
  1. Fail fast if prerequisite tables (`webhook_deliveries`, `integration_instances`, `audit_events`, `webhook_scheduler_state`) or `public.webhook_worker_discover_due_orgs(timestamptz, integer)` are missing.
  2. Idempotently create or `ALTER ROLE` reconcile `app_runtime`, `webhook_discovery_owner`, and `webhook_worker`.
  3. Grant temporary `CREATE ON SCHEMA public TO webhook_discovery_owner;` **only** for the duration of `ALTER FUNCTION ... OWNER TO webhook_discovery_owner;`, then **immediately** `REVOKE CREATE ON SCHEMA public FROM webhook_discovery_owner;`.
  4. Revoke `PUBLIC` `EXECUTE` on the discovery RPC and grant `EXECUTE` strictly to `webhook_worker`.
  5. Revoke `webhook_discovery_owner` and `app_runtime` memberships from `webhook_worker`, revoke `CREATE` on `public` from all three roles, and revoke all direct access to `public.webhook_scheduler_state` from both `app_runtime` and `webhook_worker`.
- Added comprehensive **fail-closed catalog verification** checking:
  - Exact `pg_roles` attributes (`rolcanlogin`, `rolsuper`, `rolbypassrls`, `rolcreatedb`, `rolcreaterole`) for all three roles.
  - Non-membership (`pg_has_role(..., 'MEMBER') = false`) blocking direct/indirect `SET ROLE` escalation.
  - Zero `CREATE` privilege on `public` for `webhook_discovery_owner`, `webhook_worker`, and `app_runtime`.
  - Exact function owner (`webhook_discovery_owner`), non-NULL `proacl`, zero `PUBLIC` (`grantee = 0`) `EXECUTE`, and `webhook_worker` `EXECUTE = true`.
  - Zero `SELECT/INSERT/UPDATE/DELETE` access to `public.webhook_scheduler_state` for both `webhook_worker` and `app_runtime`.
  - Required `webhook_worker` grants (`SELECT, UPDATE` on `webhook_deliveries` and `integration_instances`; `INSERT` on `audit_events`).
  - `relrowsecurity = true` AND `relforcerowsecurity = true` on `organizations`, `tickets`, `integration_instances`, `webhook_deliveries`, and `audit_events`.

### 2. Real SQL Execution in CI (`.github/workflows/ci.yml`)
- Replaced the duplicated inline Python role-provisioning block with direct execution of `docs/OPERATIONS/webhook-worker-roles.sql` against PostgreSQL 16 after Alembic migrations.
- Seeds deliberately drifted roles (`app_runtime` with `BYPASSRLS`, `webhook_worker` with `BYPASSRLS` + membership in `webhook_discovery_owner`, `webhook_discovery_owner` with `LOGIN SUPERUSER`) before the **first** run to prove reconciliation.
- Runs `docs/OPERATIONS/webhook-worker-roles.sql` a **second** time immediately afterward to prove idempotency.

### 3. Worker-Connection Catalog Verification Test (`test_phase622_fair_scheduler_and_keyring.py`)
- Added `test_pg_provisioning_catalog_invariants_under_worker_connection` verifying exact role attributes, function owner, `EXECUTE` / `PUBLIC` ACLs, absent `CREATE` on `public`, `SET ROLE` denial, `webhook_scheduler_state` denial, and `FORCE RLS` directly from the real `webhook_worker` connection.

## Verification Results
- **Local:** Ruff clean; `4 passed, 1 skipped (PG-only) in 9.37s`.
- **GitHub Actions CI (`52334255762` on `6813b56a4268ec78db6f8c6a007a30c8371c154e`):** **5/5 passed**
  - https://github.com/aradkj/AI-Customer-Support/actions/runs/52334255762
  - `161860908707` | Backend (Lint, Migrations, Tests) | **success**
  - `161860908658` | PostgreSQL Migrations & RLS Integration Tests (real `docs/OPERATIONS/webhook-worker-roles.sql` executed twice against drifted roles + worker catalog assertions) | **success**
  - `161860908103` | Validate Docker Compose | **success**
  - `161860908653` | Frontend (Typecheck & Build) | **success**
  - `161860908373` | Browser E2E (Playwright) | **success**
