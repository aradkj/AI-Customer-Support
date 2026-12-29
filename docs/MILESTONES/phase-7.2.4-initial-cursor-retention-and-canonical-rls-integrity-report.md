# Phase 7.2.4 Engineering Report — Initial Cursor Retention Safety, Per-Organization In-Memory Sequencing & Canonical RLS Policy Integrity

## Metadata
- **Repository:** `https://github.com/aradkj/AI-Customer-Support.git` (`main`)
- **Starting HEAD:** `be97a3119b3f0911014f5744eae66ec4d7e86e09`
- **Starting HEAD CI Run (`52545605624`):** `completed / success` (5/5 jobs)
- **Implementation Commit:** `98bdad5ef75b67abb5b4a8297416308395b14b78`
- **Corrective Commits:**
  - `36b063dc2950d6433d3c9c493743c9da95bd61d0` — align Phase 7.1 replay overflow assertion with canonical `replay_limit_exceeded` contract
  - `9514976bc41200b7184eb0f50c3f06d914a92469` — fix exact index name `ix_tickets_org_status_priority` in CI tamper drill
- **Verified CI Run (`9514976`):** [`52547702488`](https://github.com/aradkj/AI-Customer-Support/actions/runs/52547702488) — **5/5 passed**
  - `162581612188` | `Backend (Lint, Migrations, Tests)` | `success` (187/187 SQLite tests, 88% coverage)
  - `162581611041` | `PostgreSQL Migrations & RLS Integration Tests` | `success` (201/201 PG + live Redis tests + real `pwsh` PG 16 backup/restore positive drill + 5 safety negative drills + 10 real tampering drills)
  - `162581612140` | `Frontend (Typecheck & Build)` | `success`
  - `162581612068` | `Validate Docker Compose` | `success`
  - `162581610426` | `Browser E2E (Playwright)` | `success`
- **Architecture:** Modular Monolith + single-agent LangGraph workflow (preserved).

---

## 1. Initial Cursor Retention & Per-Organization Sequencing (`PASS`)
### Redis Retention Before vs After
- **Before (Phase 7.2.3):** `if after_seq > 0 and oldest_seq > after_seq + 1:` allowed a new subscriber with `after_seq=0` on a trimmed stream (`oldest_seq > 1`) to silently replay only the retained tail as `complete`.
- **After (Phase 7.2.4):** `if oldest_seq > after_seq + 1:` applies uniformly to `after_seq=0` and `after_seq>0` across `recent_with_status()`, `subscribe()`, `_prime_replay()`, `once=true`, and persistent SSE streaming. Missing/rewound sequence counters behind stream entries fail closed with `resync_reason="counter_stream_inconsistent"`.

### InMemory Per-Organization Sequence Model
- Replaced global `self._seq` with per-organization `self._seqs: dict[str, int]` in [bus.py](file:///c:/AI/AI-Customer-Support/backend/app/modules/events/bus.py) so `InMemoryEventBus` matches `RedisStreamsEventBus` exactly:
  - Contiguous sequence starting at `1` per organization.
  - Zero cross-organization cursor or retention interference.
  - Internal-only events advance the org counter without leaking payloads.
  - Unified `replay_limit_exceeded`, `cursor_ahead`, `retention_expired`, and `invalid_cursor` semantics in both `recent_with_status()` and `subscribe()`.

### Strict Cursor Validation
- [router.py](file:///c:/AI/AI-Customer-Support/backend/app/modules/events/router.py): Caps `Last-Event-ID` length (≤ 19 digits) and signed int64 max (`9_223_372_036_854_775_807`). Negative, malformed, or oversized cursors fail closed with `status="invalid_cursor"`. Precedence when both `after_seq` and `Last-Event-ID` are valid: `max(after_seq, last_event_id)`.

## 2. Canonical Migration-Derived RLS & Schema Manifest (`PASS`)
- Added reproducible generator [generate_rls_catalog.py](file:///c:/AI/AI-Customer-Support/scripts/generate_rls_catalog.py) producing [expected_rls_catalog.json](file:///c:/AI/AI-Customer-Support/docs/OPERATIONS/expected_rls_catalog.json) (`phase7.2.4-v1`) directly from migrations `0002`–`0008`:
  - `required_extensions`: `["vector"]`
  - 25 `table_specs` with `schema`, `table`, `source_migration`, `tenant_column`, `rls_enabled`, `rls_forced`, `primary_key_columns`, `required_columns`, `required_indexes`, and exact `policies` (`policyname`, `permissive`, `cmd`, `roles`, `using_required`, `with_check_required`, normalized `USING` and `WITH CHECK` expressions + operand-order alternates).
- Verified reproducibly in pytest via `test_canonical_rls_catalog_matches_migrations_reproducibly`.

## 3. Exact Post-Restore RLS & Schema Verification (`PASS`)
- Upgraded [verify_pg_backup_restore.ps1](file:///c:/AI/AI-Customer-Support/scripts/verify_pg_backup_restore.ps1) to validate every table spec against `pg_extension`, `pg_class`, `information_schema.columns`, `pg_index`, `pg_indexes`, and `pg_policies`:
  - Exact policy count (rejects missing AND extra/unexpected policies).
  - Exact `policyname`, `permissive`, `cmd`, and `roles`.
  - Normalized `USING` and `WITH CHECK` equality (strips casts/whitespace/parens; rejects `USING (true)`, `USING (true OR ...)`, `WITH CHECK (true OR ...)`, altered predicates, missing `WITH CHECK`, wrong role/command, restrictive swaps).
  - Cleanup failures set `$cleanupFailed = $true` and throw visibly after `finally`.

### Real PostgreSQL 16 CI Drill Results (Run `52547702488`)
- **Positive drill** (`-StrictRowCounts`, archive retained, isolated DB dropped): **PASS**
- **5 Safety negative drills** (invalid `VerifyDbName`, collision, existing DB preserved, missing `PGDATABASE`, corrupt archive): **PASS**
- **10 Real tampering drills:**
  1. `using_true` — **REJECTED (PASS)**
  2. `using_true_or` — **REJECTED (PASS)**
  3. `check_true_or` — **REJECTED (PASS)**
  4. `extra_policy` — **REJECTED (PASS)**
  5. `wrong_role` — **REJECTED (PASS)**
  6. `wrong_cmd` — **REJECTED (PASS)**
  7. `altered_pred` — **REJECTED (PASS)**
  8. `missing_pol` — **REJECTED (PASS)**
  9. `missing_idx` (`ix_tickets_org_status_priority`) — **REJECTED (PASS)**
  10. `missing_col` (`tickets.organization_id`) — **REJECTED (PASS)**

## 4. Live LLM Evaluation Regression (`PASS` deterministic / `BLOCKED` live provider)
- Preserved Phase 7.2.3 strict separation of `execution_status` vs `evaluation_status`, 9 EN/FA behavioral cases, optional `agent_runner` citation check, secret redaction, and explicit CLI exit codes `0`–`5`.
- No live Ollama/cloud LLM provider executed in CI or locally.

---

## PASS / PARTIAL / BLOCKED Matrix

| Area | Status | Verification Scope |
| --- | --- | --- |
| Redis initial cursor zero retention & consistency | **PASS** | Deterministic unit + real `redis:7-alpine` CI (`XTRIM`) |
| InMemory per-org sequencing & initial cursor retention | **PASS** | Deterministic unit + SSE integration tests |
| Canonical migration-derived RLS manifest | **PASS** | Reproducible generator test in CI |
| Exact post-restore RLS & schema catalog verifier | **PASS** | Real PostgreSQL 16 CI positive + 15 negative drills |
| Backup/restore safety & cleanup visibility | **PASS** | Real `pwsh` execution on PG 16 in CI run `52547702488` |
| Live LLM eval execution vs quality contract | **PASS** (deterministic) | Deterministic fake-provider tests |
| Live Ollama / cloud LLM semantic evaluation | **BLOCKED** | No live LLM provider configured |
| Full Docker Compose multi-service runtime stack | **BLOCKED** | Static `config -q` passes; no local Docker daemon |
| Staging / production DR drill (incl. object storage & KMS) | **BLOCKED** | No staging/production environment provisioned |

## Local Verification
- Ruff format & lint: **PASS** (6 files clean).
- Targeted local pytest (`test_phase72*`, `test_phase722*`, `test_phase723*`, `test_phase724*`, `test_phase7_sse*`): **`21 passed, 3 skipped`** (live Redis executed in CI).
