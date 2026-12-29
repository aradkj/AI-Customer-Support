# Phase 7.2.3 Engineering Report — Atomic Redis Replay Handoff, Complete Replay Semantics, Executable Backup/Restore Drill & Meaningful LLM Evaluation

## Metadata
- **Repository:** `https://github.com/aradkj/AI-Customer-Support.git` (`main`)
- **Starting HEAD:** `fe02497cd35a6411900d6a9db25332651372fcf2`
- **Implementation Commit:** `e4329c1c1c1df7b6b9eccc83408b8b6119aec587`
- **Corrective CI Fix Commits:**
  - `eb4d2fe3ec4aec7126a2b796175376336d0c00ff` — cross-platform `Join-Path` for Linux `pwsh` runners + surface drill logs on failure
  - `1205b5945b188f15ea0a00a9e31314e06abe7ea5` — intermediate null-guard attempt
  - `be5fd64fbbb1392cd006a9cb208f2b4ce831e61e` — `Invoke-PsqlScalar` helper using `(($out -join "\`n")).Trim()` for empty `psql` output
  - `5e5094fc741704844fb3d383dc76feee3111390b` — match `postgresql-client-16` to `pgvector/pgvector:pg16` server in CI (fixes PG 17 `SET transaction_timeout = 0;`)
- **CI Run (5/5 Passed):** [`52545113951`](https://github.com/aradkj/AI-Customer-Support/actions/runs/52545113951)
  - `162572688137` | `Backend (Lint, Migrations, Tests)` | `success`
  - `162572688034` | `PostgreSQL Migrations & RLS Integration Tests` | `success`
  - `162572687598` | `Frontend (Typecheck & Build)` | `success`
  - `162572688310` | `Validate Docker Compose` | `success`
  - `162572688119` | `Browser E2E (Playwright)` | `success`
- **Architecture:** Modular Monolith + single-agent LangGraph workflow (preserved).

---

## 1. Atomic Redis Replay-to-Live Handoff (`PASS`)
- Replaced the double-read initialization (`recent_with_status()` + separate `xrange()`) in [redis_bus.py](file:///c:/AI/AI-Customer-Support/backend/app/modules/events/redis_bus.py) with an atomic Redis Lua script (`_REPLAY_SNAPSHOT_LUA`) reading both the sequence counter and stream entries in a single Redis execution boundary.
- `RedisEventSubscription._prime_replay()` derives **both** the replay event list and the live `XREAD` cursor (`_last_id`) from that single atomic snapshot — eliminating silent loss or duplication of events published concurrently during subscription initialization across independent replicas.
- Added `_state_lock` around subscription state transitions (`_pending`, `_last_id`, `_last_seen_seq`, `closed`, `resync_required`) without holding the lock during blocking `XREAD`.
- Verified deterministically via hook-injected concurrent publish (`test_atomic_replay_to_live_handoff_no_lost_or_duplicate_event`) and against live `redis:7-alpine` with concurrent dual-replica publishers (`test_real_redis_atomic_handoff_concurrent_publishers_and_boundaries`).

## 2. Complete Versioned Replay Contract (`PASS`)
- Introduced `ReplayStatus(StrEnum)` and versioned `ReplayResult` (`schema_version="v1"`) in [bus.py](file:///c:/AI/AI-Customer-Support/backend/app/modules/events/bus.py):
  - `complete`, `empty`, `retention_expired`, `cursor_ahead`, `invalid_cursor`, `replay_limit_exceeded`.
- Eliminated silent truncation: when matching replay events exceed `limit`, both `RedisStreamsEventBus.recent_with_status()` and `InMemoryEventBus.recent_with_status()` return `resync_required=True` with `status="replay_limit_exceeded"`.
- Unified `GET /api/v1/organizations/{org_id}/events/stream` (`once=true` and streaming) in [router.py](file:///c:/AI/AI-Customer-Support/backend/app/modules/events/router.py):
  - Malformed `Last-Event-ID` headers fail closed with `event: resync_required` and `status="invalid_cursor"`.
  - Future cursors return `status="cursor_ahead"`.
  - Same internal-event filtering and versioned `resync_required` payload across both modes.

## 3. Executable PostgreSQL 16 Backup/Restore Drill & Canonical RLS Catalog (`PASS`)
- Created canonical expected-catalog manifest [expected_rls_catalog.json](file:///c:/AI/AI-Customer-Support/docs/OPERATIONS/expected_rls_catalog.json) covering:
  - required extensions (`vector`),
  - all 25 tenant-owned tables (migrations `0002`–`0008`),
  - required tenant-scoping token (`current_setting('app.current_org_id'`),
  - 8 representative row-count tables.
- Hardened [verify_pg_backup_restore.ps1](file:///c:/AI/AI-Customer-Support/scripts/verify_pg_backup_restore.ps1):
  - cross-platform `Join-Path` and null-safe `Invoke-PsqlScalar` helper,
  - pre- and post-`pg_dump` `alembic_version` drift guard,
  - asserts extensions, existence + `ENABLE + FORCE RLS`, tenant-scoping policy presence, and **rejects** unsafe permissive `USING (true)` / `WITH CHECK (true)` policies across all 25 tables,
  - representative source vs restored row-count comparison (`-StrictRowCounts`).
- Executed the **real** PowerShell script directly in GitHub Actions (`.github/workflows/ci.yml`) against `pgvector/pgvector:pg16` with matching `postgresql-client-16`:
  - **Positive drill** passed with `-StrictRowCounts`, archive retention, and isolated DB cleanup.
  - **6 negative checks** passed: invalid `VerifyDbName`, source/target DB collision, existing verification DB preserved (not overwritten or dropped), missing `PGDATABASE`, corrupt archive rejected, and tampered `USING (true)` policy rejected.

## 4. Live LLM Evaluation — Execution vs Quality Separation (`PASS` deterministic / `BLOCKED` live model)
- Upgraded [live_eval.py](file:///c:/AI/AI-Customer-Support/backend/app/modules/agent/live_eval.py) (`LIVE_EVAL_DATASET_VERSION = "phase7.2.3-v1"`):
  - Strictly separates `execution_status` (`completed` / `partial` / `failed` / `blocked_no_live_provider`) from `evaluation_status` (`passed` / `failed` / `inconclusive` / `manual_review_required` / `not_evaluated`).
  - Expanded to 9 EN/FA cases covering normal queries, EN/FA prompt injection, FA human handoff, unsupported policy, ambiguous request, insufficient evidence, and contradictory evidence.
  - Evaluates actual response behavior (language preservation, injection refusal/non-leakage, handoff ack without false completion, abstention, clarification, conflict flagging).
  - Normal queries without grounded citations are marked `manual_review_required` — never automatically scored as passed.
  - Optional `agent_runner` hook enables grounded single-agent citation checks; standalone `provider.chat()` runs explicitly report `grounded_citations_evaluated: false`.
  - Enhanced secret redaction (adds `AKIA...` and `api_key=`/`password=`/`secret=` patterns).
  - Explicit CLI exit codes: `0` (exec+quality passed), `1` (exec failed), `2` (blocked), `3` (partial), `4` (quality failed), `5` (inconclusive/manual review).

---

## Acceptance & Readiness Matrix

| Dimension | Status | Evidence |
| --- | --- | --- |
| Atomic Redis replay-to-live handoff | **PASS** | Hook race unit test + real `redis:7-alpine` dual-replica concurrent test in CI run `52545113951` |
| Versioned 6-state replay contract (`once=true` & SSE) | **PASS** | Unit + FastAPI integration tests (`invalid_cursor`, `cursor_ahead`, `replay_limit_exceeded`, `retention_expired`) |
| Real PostgreSQL 16 + `pwsh` backup/restore drill | **PASS** | Executed in CI run `52545113951` (positive + 6 negative checks incl. `USING (true)` tamper) |
| Canonical 25-table RLS catalog manifest | **PASS** | `docs/OPERATIONS/expected_rls_catalog.json` verified in Python & PG CI |
| Live LLM eval execution/quality separation | **PASS** (deterministic) | 9-case EN/FA behavioral evaluators + exit codes `0`–`5` tested with deterministic fakes |
| Live Ollama / cloud LLM semantic evaluation | **BLOCKED** | No live LLM provider configured locally or in CI |
| Live Docker Compose multi-service runtime stack | **BLOCKED** | Static `docker compose config -q` passes; no local Docker daemon |
| Full staging/production DR drill (incl. object storage & KMS) | **BLOCKED** | No staging/production environment provisioned |

## Local Verification
- Ruff format check & lint: **PASS** (all 7 modified Python files clean).
- Targeted local pytest (`test_phase72*`, `test_phase722*`, `test_phase723*`, `test_phase7_sse*`): **`17 passed, 2 skipped`** (live Redis executed in CI).
- Note: Full production readiness is **not** claimed while external checks marked **BLOCKED** remain unexecuted.
