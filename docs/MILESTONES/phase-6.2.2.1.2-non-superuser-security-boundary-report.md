# Phase 6.2.2.1.2 Milestone Report — Non-Superuser Provisioning Validation & SECURITY DEFINER Security Boundary Audit

## Metadata

- **Milestone:** Phase 6.2.2.1.2 — Non-Superuser Provisioning Validation & SECURITY DEFINER Security Boundary Audit
- **Repository:** `https://github.com/aradkj/AI-Customer-Support.git`
- **Branch:** `main`
- **Starting HEAD:** `d8df3cd16749103c3269132eae734c91dbe1fe93`
- **Implementation Commit:** `8f85931bef90b5db7ded78e8a8625775770ac6b8`
- **Architecture:** Modular Monolith + single-agent **LangGraph** workflow + React 18 / TypeScript / Vite 6

## PostgreSQL 16 Privilege Analysis (Bootstrap vs Routine)
- In PostgreSQL 16, granting or revoking the **`BYPASSRLS`** role attribute strictly requires `SUPERUSER`.
- Therefore, initial creation of `webhook_discovery_owner` (`BYPASSRLS`) or stripping `BYPASSRLS` from a drifted role is explicitly documented as a **bootstrap-only superuser operation**.
- `docs/OPERATIONS/webhook-worker-roles.sql` uses **conditional** `ALTER ROLE` and **conditional** ownership transfer (only issuing `GRANT CREATE` → `ALTER FUNCTION ... OWNER TO` → `REVOKE CREATE` when the owner actually differs) so routine verification and idempotent re-execution do not perform unnecessary privileged mutations.

## Summary of Hardening & Verification

### 1. Extended `SECURITY DEFINER` & Privilege-Surface Audit (`docs/OPERATIONS/webhook-worker-roles.sql`)
- Verifies exact signature `public.webhook_worker_discover_due_orgs(timestamptz, integer)`, exact owner (`webhook_discovery_owner`), **`prosecdef = true`**, **`lanname = 'plpgsql'`**, and **`proconfig = ARRAY['search_path=public, pg_temp']::text[]`** (no unexpected overrides).
- Verifies `proacl IS NOT NULL`, zero `PUBLIC` (`grantee = 0`) `EXECUTE`, `webhook_worker` `EXECUTE = true`, and **zero** unexpected grantees holding `EXECUTE`.
- Verifies exact `webhook_discovery_owner` privilege surface:
  - NO `SELECT` on `public.webhook_deliveries.payload_json`
  - NO `SELECT` on `integration_instances`, `tickets`, `audit_events`, or `users`
  - NO `INSERT` or `DELETE` on `webhook_scheduler_state`
  - NO `CREATE` on schema `public` after provisioning
- Verifies `webhook_worker` and `app_runtime` have zero access to `webhook_scheduler_state`, zero `CREATE` on `public`, and `webhook_worker` has no direct/indirect membership in `webhook_discovery_owner` or `app_runtime`.
- Verifies `relrowsecurity = true` AND `relforcerowsecurity = true` on `organizations`, `tickets`, `integration_instances`, `webhook_deliveries`, and `audit_events`.

### 2. CI Drift Reconciliation, Idempotency & Negative Check (`.github/workflows/ci.yml`)
- Seeds drifted roles (`webhook_discovery_owner` with `LOGIN SUPERUSER`, `app_runtime` and `webhook_worker` with `BYPASSRLS`, `webhook_worker` member of `webhook_discovery_owner`).
- Executes `docs/OPERATIONS/webhook-worker-roles.sql` **twice** (reconcile + idempotent rerun).
- Negative check: executes `docs/OPERATIONS/webhook-worker-roles.sql` as unprivileged `webhook_worker` and asserts `psycopg.errors.InsufficientPrivilege`.

### 3. Worker-Connection Catalog & Privilege-Surface Test (`test_phase622_fair_scheduler_and_keyring.py`)
- Extended `test_pg_provisioning_catalog_invariants_under_worker_connection` to assert `prosecdef = true`, `lanname = 'plpgsql'`, exact `proconfig = ['search_path=public, pg_temp']`, column-level denial on `webhook_deliveries.payload_json`, and table-level denial on `integration_instances`, `tickets`, `audit_events`, and `users` for `webhook_discovery_owner`.

## Verification Results
- **Local:** Ruff clean; `4 passed, 1 skipped (PG-only) in 5.01s`.
- **GitHub Actions CI (`52524421648` on `8f85931bef90b5db7ded78e8a8625775770ac6b8`):** **5/5 passed**
  - https://github.com/aradkj/AI-Customer-Support/actions/runs/52524421648
  - `162501749001` | Backend (Lint, Migrations, Tests) | **success**
  - `162501749110` | PostgreSQL Migrations & RLS Integration Tests (full `SECURITY DEFINER` audit + privilege surface + negative provisioning check) | **success**
  - `162501748532` | Validate Docker Compose | **success**
  - `162501748936` | Frontend (Typecheck & Build) | **success**
  - `162501748970` | Browser E2E (Playwright) | **success**

## Remaining Limitations
- Setting/clearing `BYPASSRLS` in PostgreSQL 16 inherently requires a superuser bootstrap identity; routine ACL audits and app/worker runtime remain strictly `NOSUPERUSER NOBYPASSRLS`.
- Phase 6 is not declared closed; stopped before Phase 7 pending independent review.
