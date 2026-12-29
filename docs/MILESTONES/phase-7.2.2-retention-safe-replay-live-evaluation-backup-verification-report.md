# Phase 7.2.2 Milestone Report — Redis Retention-Safe Replay, Strict Live Evaluation & Verifiable PostgreSQL Backup/Restore

## Metadata

- **Milestone:** Phase 7.2.2 — Redis Retention-Safe Replay, Strict Live Evaluation & Verifiable PostgreSQL Backup/Restore
- **Repository:** `https://github.com/aradkj/AI-Customer-Support.git`
- **Branch:** `main`
- **Starting HEAD:** `7b1f9954fbd3984d1c73f15ed6ae4017164acf67`
- **Implementation Commit:** `bd0ff196fa3f213d57252d7f2723f32824307ea4`
- **Architecture:** Modular Monolith + single-agent **LangGraph** workflow + React 18 / TypeScript / Vite 6

## Summary of Changes

### 1. Retention-Safe Redis Replay & Strict Atomic Publishing (`events/redis_bus.py`, `events/router.py`)
- **Active subscription gap detection:** `RedisEventSubscription.get()` now tracks `_last_seen_seq` across ALL events (including internal-only ones). Filtered internal events advance `_last_seen_seq` without triggering false gaps; genuine missing sequences trigger `resync_required=True` + `resync_reason="retention_expired"` and stop delivery immediately.
- **Explicit replay contract (`ReplayResult`) & `once=true` route:** Added `recent_with_status()` distinguishing complete replay, empty stream, and retention expiration (including empty stream where Redis counter > `after_seq`). Updated `GET /events/stream?once=true` to emit `event: resync_required` when retention expired.
- **Removed unsafe non-atomic fallback:** `publish()` now strictly requires Redis `EVAL` (Lua `_PUBLISH_LUA` performing atomic `INCR` + `XADD ... MAXLEN ~`); clients lacking `eval()` fail loudly with `RuntimeError`.

### 2. Strict Live Evaluation Allowlist, Truthful Statuses & Redaction (`agent/live_eval.py`)
- **Strict model validation:** `resolve_live_provider()` now fails closed when `registry.get_model(provider_id, model_id)` returns `None`, checks `descriptor.provider_id == provider_id`, checks `AICapability.CHAT`, and checks `callable(getattr(provider, "chat", None))` before calling `provider.chat()`.
- **Truthful statuses & exit codes:** `completed` (`0`, all cases succeeded), `partial` (`3`, mixed success/failure), `failed` (`1`, zero succeeded), `blocked_no_live_provider` (`2`, provider/model unconfigured or invalid).
- **Safe report redaction:** `redact_excerpt()` strips `sk-...` API keys, `Bearer ...` tokens, and `v1:`/`v2:` encrypted secret envelopes before persisting excerpts.

### 3. Hardened PostgreSQL Backup & Restore Script (`scripts/verify_pg_backup_restore.ps1`)
- Captures source `alembic_version` before backup and asserts **exact equality** after restore.
- Asserts `ENABLE + FORCE ROW LEVEL SECURITY` **and** `pg_policies` presence on **all 25 tenant-owned tables** from migrations `0002`–`0008`.
- Millisecond+PID backup filenames prevent collisions; checks exit codes on every native PostgreSQL command; libpq env-auth only (zero credentials on CLI args).

## Verification Results
- **Local:** Ruff format & check clean; `10 passed, 2 skipped (live Redis in CI) in 0.88s` across Phase 7.2 / 7.2.1 / 7.2.2 suites.
- **GitHub Actions CI (`52541301844` on `bd0ff196fa3f213d57252d7f2723f32824307ea4`):** **5/5 passed**
  - https://github.com/aradkj/AI-Customer-Support/actions/runs/52541301844
  - `162559523023` | Backend (Lint, Migrations, Tests) | **success**
  - `162559522867` | PostgreSQL Migrations & RLS Integration Tests (PG16 + live `redis:7-alpine` + active/once retention-safe replay + strict `live_eval`) | **success**
  - `162559522962` | Validate Docker Compose | **success**
  - `162559522435` | Frontend (Typecheck & Build) | **success**
  - `162559522872` | Browser E2E (Playwright) | **success**

## Explicitly Blocked External Checks
- Live PostgreSQL `pg_dump`/`pg_restore` drill execution (no local `pg_dump`/`psql`/Docker on this workstation).
- Live LLM evaluation against real Ollama/cloud credentials (no live credentials in CI).
- Full Docker Compose runtime stack verification (static `docker compose config -q` verified in CI).
