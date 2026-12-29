# Phase 7.1 Milestone Report — SSE Concurrent Fan-Out Ordering, Overflow Signaling & Webhook Decompression Safety

## Metadata

- **Milestone:** Phase 7.1 — SSE Concurrent Fan-Out Ordering, Overflow Signaling & Webhook Decompression Safety
- **Repository:** `https://github.com/aradkj/AI-Customer-Support.git`
- **Branch:** `main`
- **Starting HEAD:** `8917a8afcfe9b483102af1047bd962896b6f464c`
- **Implementation Commit:** `409dc84f9dde3e6620feb605d71e4e051eea18dd`
- **Verified CI Fix Commit:** `2518352c88cb9c3fba6d102edc37ff924ad76a36` (handles pre-buffered `httpx.MockTransport` responses alongside live `iter_raw()` streaming)
- **Architecture:** Modular Monolith + single-agent **LangGraph** workflow + React 18 / TypeScript / Vite 6

## Summary of Fixes

### 1. Concurrent SSE Publish Fan-Out Ordering (`backend/app/modules/events/bus.py`)
- **Root cause:** `publish()` previously allocated `seq` under `self._lock`, released `self._lock`, and then pushed to subscribers — allowing concurrent publishers to deliver events out of sequence.
- **Fix:** Moved strictly non-blocking in-memory fan-out (`sub.push(ev)` using `queue.put_nowait`) inside `with self._lock:`. Single strict lock acquisition order: `bus._lock -> sub._push_lock` (deadlock-free; zero network I/O under lock).
- **Sequence-gap semantics:** `EventSubscription.push()` now sets `resync_required = True` and `resync_reason = "sequence_gap"` instead of silently discarding out-of-order/duplicate sequences. Tracks `latest_known_seq`.
- **Verification:** `test_concurrent_multi_publisher_fanout_preserves_strict_order` (3 concurrent publishers × 2 subscribers × 25 rounds, barrier-synchronized) and `test_sequence_gap_sets_resync_required_instead_of_silent_drop`.

### 2. Wire-Level SSE `resync_required` Control Event (`backend/app/modules/events/router.py`)
- **Root cause:** `EventSubscription.resync_required` was set internally but never emitted by the SSE endpoint.
- **Fix:** Added `_format_resync_sse()` emitting:
  - `event: resync_required`
  - JSON payload: `schema_version: "v1"`, `reason` (`queue_overflow` | `sequence_gap`), `last_delivered_seq`, `latest_known_seq`, `recommended_action: "fetch_snapshot"`.
- Checked both immediately after `subscribe()` (replay overflow) and inside the live loop. Subscription closes deterministically afterward so slow consumers cannot accumulate unbounded control events.
- **Note on Frontend:** The current React frontend uses REST polling (no active `EventSource` consumer yet); the documented wire-level `resync_required` contract is ready and verified for SSE clients.

### 3. Outbound Webhook Decompression-Bomb Safety (`backend/app/modules/integrations/service.py`)
- Sends explicit `Accept-Encoding: identity` on every outbound webhook request.
- Rejects any response with compressed/unsupported `Content-Encoding` (`gzip`, `br`, `deflate`, etc.) **before reading or decompressing a single byte**, recording sanitized `unsupported_content_encoding (<enc>)` and closing the stream.
- Switched from `resp.iter_bytes()` (which transparently decompresses) to **`resp.iter_raw()`** while enforcing `webhook_max_response_bytes` (64 KiB) on both `Content-Length` and raw wire bytes.
- Verified with a 2 MiB gzip bomb (`chunks_yielded == 0`, `closed == True`), unsupported `br`, and normal `identity` 200 OK.

## Verification Results
- **Local:** Ruff format & check clean; `43 passed, 1 skipped (PG-only) in 23.39s` across all 6 Phase 6.1–7.1 security suites.
- **GitHub Actions CI (`52530572851` on `2518352c88cb9c3fba6d102edc37ff924ad76a36`):** **5/5 passed**
  - https://github.com/aradkj/AI-Customer-Support/actions/runs/52530572851
  - `162522663592` | Backend (Lint, Migrations, Tests) | **success**
  - `162522663093` | PostgreSQL Migrations & RLS Integration Tests | **success**
  - `162522663546` | Validate Docker Compose | **success**
  - `162522663526` | Frontend (Typecheck & Build) | **success**
  - `162522663361` | Browser E2E (Playwright) | **success**

## Remaining Limitations
- `InMemoryEventBus` remains single-worker/process-local (swap via `get_event_bus` for multi-replica deployments).
- Live LLM evaluation, live PostgreSQL `pg_dump`/`pg_restore` drill, and live Docker Compose runtime verification remain **BLOCKED** by external infra/credentials.
