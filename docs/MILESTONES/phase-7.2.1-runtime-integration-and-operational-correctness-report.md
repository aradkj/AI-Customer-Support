# Phase 7.2.1 Milestone Report — Redis Runtime Integration, Correct Event Sequencing, Executable Live LLM Evaluation & Secure PostgreSQL Backup Verification

## Metadata

- **Milestone:** Phase 7.2.1 — Redis Runtime Integration, Correct Event Sequencing, Executable Live LLM Evaluation & Secure PostgreSQL Backup Verification
- **Repository:** `https://github.com/aradkj/AI-Customer-Support.git`
- **Branch:** `main`
- **Starting HEAD:** `5d4667c6257147dca68ebf6abfc65d584fb43203`
- **Implementation Commit:** `124803dc92e6b18cc797321d8407a55db3f803cb`
- **Verified CI Fix Commit:** `48e5b93225e127262803224e5f4556e814a73580` (explicit `xtrim(maxlen=50, approximate=False)` for deterministic Redis `retention_expired` test)
- **Architecture:** Modular Monolith + single-agent **LangGraph** workflow + React 18 / TypeScript / Vite 6

## Summary of Fixes

### 1. Runtime `EVENT_BUS_BACKEND` Wiring (`events/factory.py`, `main.py`, `events/router.py`, `api/v1/health.py`)
- Added `build_event_bus(settings)` factory selecting `InMemoryEventBus` (`memory`) or `RedisStreamsEventBus.from_url(...)` (`redis`).
- Fails loudly on startup if `EVENT_BUS_BACKEND=redis` and Redis is unreachable or `REDIS_URL` is missing (never silently downgrades to `memory`).
- Closes owned Redis resources cleanly in FastAPI lifespan shutdown.
- `get_event_bus(request)` reads `request.app.state.event_bus` (preserves FastAPI dependency overrides).
- `/api/v1/ready` performs live Redis `PING` when `redis` is configured and returns HTTP `503 degraded` if unavailable; `/api/v1/metrics` reports `event_bus_backend` and bounded Redis counters (`publish_failures`, `replay_count`, `retention_expirations`, `resync_events`) with zero tenant/customer labels.

### 2. Per-Organization Atomic Redis Lua Sequencing (`events/redis_bus.py`)
- Replaced the single global `{prefix}:seq` counter with **per-organization** sequence counters `{prefix}:{org_id}:seq` and isolated stream keys `{prefix}:{org_id}`.
- Added atomic server-side Redis **Lua script** (`_PUBLISH_LUA`) executing `INCR` + `XADD ... MAXLEN ~ <maxlen>` atomically.
- Organization B publishing 80+ events NEVER triggers false `retention_expired` for Organization A (verified against live `redis:7-alpine` in CI across two independent `FastAPI` apps).
- Added strict stream prefix regex validation (`_SAFE_PREFIX_RE`).

### 3. Executable Live LLM Evaluation CLI (`agent/live_eval.py`)
- Wired `main()` to the real `ProviderRegistry` via `_build_default_registry(get_settings())`.
- Validates provider existence, enabled state, and `AICapability.CHAT`; exits with code `2` and `status="blocked_no_live_provider"` when unavailable (never claims `completed` without a real provider call).
- Separates `deterministic_classifier` metrics from `live_model_observation` (`returned_provider_id`, `returned_model`, `finish_reason`, redacted `response_excerpt`, `manual_review_required: true`).

### 4. Hardened PostgreSQL Backup & Restore Script (`scripts/verify_pg_backup_restore.ps1`)
- Switched exclusively to libpq environment authentication (`PGHOST`, `PGPORT`, `PGUSER`, `PGDATABASE`, `PGPASSWORD`/`PGPASSFILE`) — zero passwords in command-line URLs.
- Strict identifier regex validation (`^support_platform_restore_verify([a-z0-9_]{0,24})$`), refuses to overwrite existing DBs, only drops `$createdVerifyDb`.
- Runs `pg_restore --list` before restore and asserts `alembic_version` + `ENABLE + FORCE RLS` with non-zero exit codes.

## Verification Results
- **Local:** Ruff format & check clean; `5 passed, 2 skipped (live Redis in CI) in 0.09s`.
- **GitHub Actions CI (`52533863354` on `48e5b93225e127262803224e5f4556e814a73580`):** **5/5 passed**
  - https://github.com/aradkj/AI-Customer-Support/actions/runs/52533863354
  - `162533963061` | Backend (Lint, Migrations, Tests) | **success**
  - `162533962510` | PostgreSQL Migrations & RLS Integration Tests (184/184 PG + live `redis:7-alpine` two-app per-org Lua sequencing) | **success**
  - `162533962902` | Validate Docker Compose | **success**
  - `162533963089` | Frontend (Typecheck & Build) | **success**
  - `162533962917` | Browser E2E (Playwright) | **success**

## Explicitly Blocked External Checks
- Live PostgreSQL `pg_dump`/`pg_restore` drill (no local `pg_dump`/`psql`/Docker on this workstation).
- Live LLM evaluation against real Ollama/cloud credentials (no live credentials in CI).
- Full Docker Compose runtime stack verification (static `docker compose config -q` verified in CI).
