# Phase 8.1 — Product Integrity, Real-Time Reliability, End-to-End Acceptance & Cross-Module Consistency

- **Starting `HEAD`:** `8ab48e2f66f40577c0ed09881c7dfab646cd660f`
- **Implementation Commit:** `eda3d59c2f05e3322634c4fe9aba05d753837428`
- **Verified CI Run (`eda3d59c2f05e3322634c4fe9aba05d753837428`):** [`53177924607`](https://github.com/aradkj/AI-Customer-Support/actions/runs/53177924607) — **`completed / success`** (**5/5 jobs passed**)
- **Architecture:** Modular Monolith + single-agent LangGraph workflow (unchanged; zero multi-agent orchestration)

---

## 1. Confirmed Findings & Remediations

### A. SSE Protocol & Reconnection Reliability (`frontend/src/api/sseParser.ts`, `frontend/src/api/sse.ts`)
- **CRLF / CR line endings broken:** Previously split only on `\n\n`, dropping `\r\n\r\n` and `\r\r` framed events. Extracted pure `createSSEParser()` supporting LF, CRLF, and CR uniformly.
- **Trailing event dropped at EOF:** Now calls `decoder.decode()` and `parser.flush()` on stream completion so a final event without a trailing blank line is preserved.
- **Spec-violating `data:` trimming:** Replaced `.trim()` with `stripSingleLeadingSpace()` so intentional leading/trailing whitespace inside multi-line `data:` values is preserved.
- **Unbounded buffer:** Added `DEFAULT_MAX_SSE_BUFFER_BYTES` (256 KiB) with fail-closed `onOverflow()` triggering `resync_required` recovery.
- **`invalid_cursor` loop & listener leak:** Resets `lastSeq = 0` when `resync_required` reports `status === "invalid_cursor"`; removes `abort` event listeners when backoff timers fire normally; ignores `id:` containing NUL characters per SSE spec.
- **Multi-replica note (honest):** `build_event_bus()` returns `org_event_bus` in `in_memory` mode (same singleton used by `TicketService`). In `redis` mode, `TicketService` still publishes to the module-level `org_event_bus`; cross-replica ticket SSE wiring remains a future operational improvement.

### B. Conversation Stale-Request & Double-Submit Guards (`frontend/src/pages/ChatPage.tsx`)
- Guarded `sendText()` against duplicate submission while `sending === true` and ignored stale responses/errors if the user switched conversations before the request resolved.

### C. Ticket Transition Parity & Complete Activity Timeline (`frontend/src/pages/OperatorInboxPage.tsx`)
- Mirrored backend `ALLOWED_TICKET_TRANSITIONS` so the status dropdown disables invalid jumps (backend remains the authoritative enforcer).
- Added `selectedIdRef` guard in `loadDetail()` so fast ticket switching cannot display stale history.
- Expanded **Activity Timeline** to render persisted `system_event` entries alongside `assignments` and `escalations`.

### D. Knowledge Lifecycle & Analytics Privacy Verification (`backend/tests/integration/test_phase81_acceptance.py`)
- Confirmed `DocumentProcessor.process_job()` preserves valid indexed `v1` (`current_version_id` and `current_version_number`) when `v2` fails extraction/processing.
- Confirmed retrying a `succeeded` job fails closed (`409`), archiving excludes the document from hybrid retrieval, and deleting returns `404` and removes dependent retrieval hits.
- Confirmed `/analytics/overview` counts match authoritative DB records (`total_tickets`, `open_unresolved_tickets`, `unassigned_tickets`, `handoff_conversations`, `active_conversations`, `failed_documents`, `operator_workload`) and `recent_activity` leaks **zero** customer message or internal note contents.
- Confirmed cross-tenant isolation (`403` on cross-org analytics, Org B sees only its own `organization.created` event).

---

## 2. Files Changed

- **New:** `frontend/src/api/sseParser.ts` (pure, zero-dependency SSE parser)
- **New:** `frontend/src/api/sse.test.ts` (6 deterministic SSE protocol tests run via `node --test`)
- **New:** `backend/tests/integration/test_phase81_acceptance.py` (2 cross-module acceptance tests)
- **Updated:** `frontend/src/api/sse.ts`, `frontend/src/pages/ChatPage.tsx`, `frontend/src/pages/OperatorInboxPage.tsx`, `frontend/tsconfig.json` (`exclude: ["src/**/*.test.ts"]`)

*(No database migrations required. Pre-existing unstaged line-ending touch in `scripts/verify_pg_backup_restore.ps1` kept untouched.)*

---

## 3. Verification Results

- **Local SSE protocol tests (`node --test src/api/sse.test.ts`):** exit `0`, **6 passed, 0 failed** (80.8ms).
- **Local frontend (`npm.cmd run typecheck` & `npm.cmd run build`):** exit `0`, 0 TS errors, `vite build` 42 modules in 380ms.
- **Local backend (`ruff check`, `ruff format --check`, `test_phase81_acceptance.py`):** exit `0`, **2 passed, 0 failed**.
- **GitHub Actions CI [`53177924607`](https://github.com/aradkj/AI-Customer-Support/actions/runs/53177924607) (`eda3d59c2f05e3322634c4fe9aba05d753837428`):**
  - `Frontend (Typecheck & Build)`: `completed / success` (`2027-01-01T18:06:50Z`)
  - `PostgreSQL Migrations & RLS Integration Tests`: `completed / success` (`2027-01-01T18:09:40Z`)
  - `Validate Docker Compose`: `completed / success` (`2027-01-01T18:06:43Z`)
  - `Browser E2E (Playwright)`: `completed / success` (`2027-01-01T18:07:31Z`)
  - `Backend (Lint, Migrations, Tests)`: `completed / success` (`2027-01-01T18:08:10Z`)

---

## 4. Remaining Limitations

- Cross-replica `TicketService` publishing to `RedisStreamsEventBus` (when `EVENT_BUS_BACKEND=redis`): not yet injected into `TicketService` (`in_memory` single-worker works end-to-end).
- Combined live PG16 `pgvector` + live Ollama/cloud LLM end-to-end evaluation: `BLOCKED` (external staging required).
- Local Docker / Redis 7 runtime verification, cloud LLM eval, and staging/production DR drill: `BLOCKED` (external infrastructure required).
