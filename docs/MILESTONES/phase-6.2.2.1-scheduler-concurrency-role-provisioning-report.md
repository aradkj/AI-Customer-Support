# Phase 6.2.2.1 Milestone Report — SQLite Scheduler Initialization Race & Idempotent Role Provisioning

## Metadata

- **Milestone:** Phase 6.2.2.1 — SQLite Scheduler Initialization Race & Idempotent Role Provisioning
- **Repository:** `https://github.com/aradkj/AI-Customer-Support.git`
- **Branch:** `main`
- **Starting HEAD:** `4534e2b5c61ba0268dc49ae3e98f4d59af515040`
- **Implementation Commit:** `db3128710e2395a4963f0df6807653e2832a6fb4`
- **Architecture:** Modular Monolith + single-agent **LangGraph** workflow + React 18 / TypeScript / Vite 6

## Summary of Changes

### 1. Atomic SQLite Scheduler Initialization (`integrations/worker.py`)
- Replaced the non-atomic `SELECT`-then-`INSERT` singleton initialization on `webhook_scheduler_state` (which triggered `sqlite3.IntegrityError: UNIQUE constraint failed: webhook_scheduler_state.id` in CI run `52331670475`) with an atomic:
  `INSERT INTO webhook_scheduler_state (id, last_org_id, updated_at) VALUES ('default', NULL, :u) ON CONFLICT(id) DO NOTHING`.
- Re-reads `last_org_id` afterward and always updates via `UPDATE ... WHERE id = 'default'`.
- Explicitly documented that SQLite lacks `SELECT ... FOR UPDATE`; strict multi-replica cursor serialization is guaranteed on PostgreSQL via `public.webhook_worker_discover_due_orgs(...)`.

### 2. Concurrent Initialization Regression Test (`test_phase622_fair_scheduler_and_keyring.py`)
- Added `test_concurrent_scheduler_init_empty_table_no_integrity_error`: deletes `webhook_scheduler_state`, synchronizes two concurrent workers on a `threading.Barrier(2)`, runs **20 consecutive iterations**, and asserts zero `IntegrityError` and exactly one `("default",)` row.

### 3. Idempotent Role Provisioning & Catalog Verification (`docs/OPERATIONS/webhook-worker-roles.sql`)
- Updated provisioning script to explicitly reconcile existing roles with `ALTER ROLE ...` (`app_runtime`, `webhook_worker`, `webhook_discovery_owner`).
- Added explicit `REVOKE webhook_discovery_owner FROM webhook_worker;`, `REVOKE CREATE ON SCHEMA public FROM webhook_discovery_owner;`, and `REVOKE CREATE ON SCHEMA public FROM webhook_worker;`.
- Added a fail-loud catalog verification `DO $$ ... RAISE EXCEPTION ... END $$;` checking `rolcanlogin`, `rolsuper`, `rolbypassrls`, `rolcreatedb`, `rolcreaterole`, `pg_has_role` non-membership, and exact function ownership (`webhook_discovery_owner`).

## Verification Results
- **Local:**
  - Ruff check & format: `All checks passed!`
  - Phase 6.2.2 + 6.2.2.1 suite: `4 passed in 6.52s` (incl. 20x barrier-synchronized empty-table init race iterations, 115-org starvation test, 2-worker concurrency test)
- **GitHub Actions CI (`52332779755` on `db3128710e2395a4963f0df6807653e2832a6fb4`):** **5/5 passed**
  - https://github.com/aradkj/AI-Customer-Support/actions/runs/52332779755
  - `161855835839` | Backend (Lint, Migrations, Tests) | **success**
  - `161855835710` | PostgreSQL Migrations & RLS Integration Tests (`webhook_discovery_owner` + `webhook_worker` + 115-org fairness + 2-worker concurrency) | **success**
  - `161855834884` | Validate Docker Compose | **success**
  - `161855835440` | Frontend (Typecheck & Build) | **success**
  - `161855835468` | Browser E2E (Playwright) | **success**
