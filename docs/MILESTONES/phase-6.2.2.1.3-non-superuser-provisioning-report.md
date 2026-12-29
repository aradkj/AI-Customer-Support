# Phase 6.2.2.1.3 Milestone Report — Positive Non-Superuser Routine Provisioning & Deployment Identity Verification

## Metadata

- **Milestone:** Phase 6.2.2.1.3 — Positive Non-Superuser Routine Provisioning & Deployment Identity Verification
- **Repository:** `https://github.com/aradkj/AI-Customer-Support.git`
- **Branch:** `main`
- **Starting HEAD:** `fcfb07f2088f503aa515502099e0bb7adb8ddecb`
- **Implementation Commit:** `755c04365323e804db4d5736827367c0043d6910`
- **Verified CI Fix Commit:** `eb008470d2a7f476718e8045423c9b83f908963b` (`GRANT` no-op verified via `pg_proc.proacl` since PG 16 emits `WARNING` rather than `ERROR` without `GRANT OPTION`)
- **Architecture:** Modular Monolith + single-agent **LangGraph** workflow + React 18 / TypeScript / Vite 6

## Summary of Changes

### 1. Conditional Routine Grants & Full Catalog Checks (`docs/OPERATIONS/webhook-worker-roles.sql`)
- Converted the trailing `GRANT`/`REVOKE` section into conditional idempotent guards (`has_schema_privilege`, `has_table_privilege`, `has_column_privilege`, `has_function_privilege`, and `aclexplode(proacl)` checks).
- Allows a dedicated **`NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE`** routine deployment identity (`webhook_deployer`, granted **only** `USAGE ON SCHEMA public`) to execute the **complete real operational SQL file** twice without requiring `SUPERUSER`, `BYPASSRLS`, `CREATEROLE`, or broad `GRANT OPTION`.
- Fails loudly if any drift condition requires privileged bootstrap reconciliation.

### 2. Real Positive Non-Superuser CI Execution (`.github/workflows/ci.yml`)
- **Stage 1 (Bootstrap, `support` superuser):** seeds deliberately drifted roles, runs `docs/OPERATIONS/webhook-worker-roles.sql` twice (reconcile + idempotent rerun), and creates `webhook_deployer` (`LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE`, `USAGE ON SCHEMA public` only).
- **Stage 2 (Positive non-superuser routine provisioning, separate real connection authenticated as `webhook_deployer`):**
  - Verifies exact attributes `(True, False, False, False, False)`.
  - Executes the **complete real `docs/OPERATIONS/webhook-worker-roles.sql` TWICE** successfully (proving positive non-superuser execution & idempotency).
  - Negative escalation checks directly as `webhook_deployer`: asserts `InsufficientPrivilege` for `ALTER ROLE webhook_deployer BYPASSRLS`, `ALTER ROLE webhook_deployer SUPERUSER`, `GRANT webhook_discovery_owner TO webhook_deployer`, `SET ROLE webhook_discovery_owner`, and `SELECT * FROM public.webhook_scheduler_state`.
- **Stage 3 (Worker negative checks, `webhook_worker` connection):** asserts `InsufficientPrivilege` for `ALTER ROLE webhook_worker BYPASSRLS`, `SET ROLE webhook_discovery_owner`, `SELECT * FROM public.webhook_scheduler_state`, and `GRANT EXECUTE ON FUNCTION ... TO PUBLIC`.

## Verification Results
- **GitHub Actions CI (`52526288573` on `eb008470d2a7f476718e8045423c9b83f908963b`):** **5/5 passed**
  - https://github.com/aradkj/AI-Customer-Support/actions/runs/52526288573
  - `162508093832` | Backend (Lint, Migrations, Tests) | **success**
  - `162508093943` | PostgreSQL Migrations & RLS Integration Tests (Stage 1 bootstrap × 2 + Stage 2 positive `webhook_deployer` × 2 + negative escalation checks + PG RLS/fairness/concurrency) | **success**
  - `162508093428` | Validate Docker Compose | **success**
  - `162508093815` | Frontend (Typecheck & Build) | **success**
  - `162508093915` | Browser E2E (Playwright) | **success**

## Remaining Limitations
- PostgreSQL 16 inherently requires `SUPERUSER` for initial creation or drift reconciliation of the `BYPASSRLS` attribute; that step remains strictly isolated to Stage 1 bootstrap.
- Phase 6 is not declared closed; stopped before Phase 7 pending independent review.
