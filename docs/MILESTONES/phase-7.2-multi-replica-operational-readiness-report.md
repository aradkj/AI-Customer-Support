# Phase 7.2 Milestone Report — Multi-Replica Event Delivery & Operational Readiness

## Metadata

- **Milestone:** Phase 7.2 — Multi-Replica Event Delivery & Operational Readiness
- **Repository:** `https://github.com/aradkj/AI-Customer-Support.git`
- **Branch:** `main`
- **Starting HEAD:** `9d05286a8253f67d28e43cd129f67f3843ecba2c`
- **Implementation Commit:** `9c9a344e70cbff6721dc387c36a100ec88c41c37`
- **Architecture:** Modular Monolith + single-agent **LangGraph** workflow + React 18 / TypeScript / Vite 6

## Summary of Changes

### 1. Multi-Replica Redis Streams EventBus (`backend/app/modules/events/redis_bus.py`, `core/config.py`)
- Implemented `RedisStreamsEventBus` and `RedisEventSubscription` conforming to the existing `EventBus` protocol.
- **Explicit config:** `EVENT_BUS_BACKEND=memory|redis` (never silently downgrades to `InMemoryEventBus` when `redis` is selected), `EVENT_BUS_STREAM_PREFIX`, `EVENT_BUS_STREAM_MAXLEN`.
- **Tenant namespace isolation:** strict regex validation on `organization_id` (rejects key separators/wildcards); per-org stream key `{prefix}:{org_id}`.
- **Ordering & bounded retention:** global atomic `INCR` sequencing across replicas, `XADD ... MAXLEN ~ <maxlen>`, server-side `is_internal_only` filtering, and explicit `resync_required` (`reason="retention_expired"` / `"queue_overflow"`).
- Added optional dependency `redis>=5.0.0` in `backend/pyproject.toml` and wired a real **`redis:7-alpine`** service container into the CI PostgreSQL integration job.

### 2. PostgreSQL Backup & Restore Verification Script (`scripts/verify_pg_backup_restore.ps1`)
- Custom-format `pg_dump --format=custom --no-owner --no-privileges`, isolated `pg_restore` verification DB, Alembic revision check, `ENABLE + FORCE RLS` check, core table row counts, deterministic cleanup (`finally`), and zero credential logging.

### 3. Reproducible Live LLM Evaluation Runner (`backend/app/modules/agent/live_eval.py`)
- CLI-runnable (`python -m app.modules.agent.live_eval --provider ... --model ... --output eval.json`) using existing `ChatProvider` / `ChatRequest` contracts and EN/FA cases.
- Records provider/model identity, latency (`p50`/`p95`), token usage, intent & risk accuracy.
- Reports honest `status="blocked_no_live_provider"` when no live credentials are configured; never fabricates results.

## Verification Results
- **Local:** Ruff check & format clean; `2 passed, 1 skipped (live Redis in CI) in 0.04s`.
- **GitHub Actions CI (`52532040282` on `9c9a344e70cbff6721dc387c36a100ec88c41c37`):** **5/5 passed**
  - https://github.com/aradkj/AI-Customer-Support/actions/runs/52532040282
  - `162527700107` | Backend (Lint, Migrations, Tests) | **success**
  - `162527700250` | PostgreSQL Migrations & RLS Integration Tests (incl. live `redis:7-alpine` multi-replica `RedisStreamsEventBus` test) | **success**
  - `162527700301` | Validate Docker Compose | **success**
  - `162527700285` | Frontend (Typecheck & Build) | **success**
  - `162527699627` | Browser E2E (Playwright) | **success**

## Explicitly Blocked External Checks
- **Live PostgreSQL `pg_dump` / `pg_restore` drill:** Script provided; not executed on this Windows workstation (no local `pg_dump`/`psql`/Docker).
- **Live LLM evaluation (Ollama / cloud):** Runner provided; no live credentials in CI.
- **Full Docker Compose runtime stack:** Static `docker compose config -q` verified in CI; no local Docker daemon.
