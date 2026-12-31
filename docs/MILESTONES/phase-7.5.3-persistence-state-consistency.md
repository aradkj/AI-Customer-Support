# Phase 7.5.3 — Outcome-to-Persistence State Consistency, Atomic Handoff Integrity & Cross-Record Invariant Audit

- **Starting HEAD:** `cdc9fb335567f96d8bdb17948e731c07c416b367`
- **Implementation Commit:** `b3195baa768a722b324a85b4d9221a22ebeabeba` (`main`)
- **Verified CI Run:** [`52998048574`](https://github.com/aradkj/AI-Customer-Support/actions/runs/52998048574) — `completed / success` (**5/5 jobs passed**, `attempt=1`)
- **Architecture:** Modular Monolith + single-agent LangGraph workflow (unchanged; zero multi-agent orchestration)

---

## 1. Outcome Invariant Matrix

| Outcome | Citations Required | Verification Requirement | Persisted Handoff & Conversation Sync |
| --- | --- | --- | --- |
| `ANSWERED` | Non-empty, valid, unique, same-org (all-or-nothing) | `verification_passed is not False` and `verification_issues == []` | Preserves verified text & citations on both `ConversationMessage` and `AgentExecution`. |
| `CLARIFICATION` | None (unexpected invalid/foreign cleared to `[]`) | N/A | Preserves clarification text; `handoff_recommended` follows state. |
| `ABSTAINED` | None (unexpected invalid/foreign cleared to `[]`) | N/A | Safe localized EN/FA message when converted; ticket handoff triggered. |
| `HANDOFF_RECOMMENDED` | None (unexpected invalid/foreign cleared to `[]`) | N/A | Always forces `handoff_recommended=True` & `Conversation.status="handoff_requested"`. |
| `REFUSED` | None (unexpected invalid/foreign cleared to `[]`) | N/A | Preserves localized refusal semantics; never converted to `ANSWERED`. |
| Unknown / `None` / empty / malformed / `FAILED` | Rejected atomically (`[]`) | Fails closed (`invalid_or_unknown_outcome`) | Converted to `ABSTAINED` + `handoff_recommended=True` + safe EN/FA message; raw text never persisted. |

---

## 2. Proven Defects & Fixes (`backend/app/modules/agent/service.py`)

1. **`ANSWERED` could coexist with `verification_passed=False` or non-empty `verification_issues` (Fixed):**
   - Added explicit checks so any `ANSWERED` outcome with `verification_passed is False` (`verification_failed_flag`) or non-empty `verification_issues` (`verification_issues_present`) is atomically converted to `ABSTAINED` + `handoff_recommended=True` + `citations_json=[]` + safe localized EN/FA text.
2. **`HANDOFF_RECOMMENDED` with `handoff_recommended=False` desynchronized `Conversation.status` (Fixed):**
   - Derived `persisted_handoff = (bool(final_state.get("handoff_recommended")) or persisted_outcome == AgentOutcome.HANDOFF_RECOMMENDED.value) if atomic_ok else True` so `AgentExecution`, `Conversation.status`, `AuditEvent`, and handoff ticket creation always agree.
3. **Malformed `diagnostics_json` / `verification_issues` values could crash persistence (Fixed):**
   - Added `_safe_str_list()`, `_safe_list()`, and `_safe_dict()` helpers to normalize malformed containers safely without crashing or splitting bare strings into characters.

---

## 3. Regression Tests & Verification

- Added `backend/tests/security/test_phase753_persistence_state_consistency.py` verifying actual persisted DB records across:
  - `ANSWERED` + `verification_passed=False` → converted to `ABSTAINED`, safe message, `citations_json=[]`, `Conversation.status="handoff_requested"`, matching `AuditEvent`.
  - `ANSWERED` + non-empty `verification_issues` (FA) → converted to `ABSTAINED`, zero raw leak.
  - `HANDOFF_RECOMMENDED` + `handoff_recommended=False` → synced `Conversation.status`, `AgentExecution`, `AuditEvent`, and ticket creation.
  - Handoff ticket creation failure → honest `ticket_creation_status="failed"` with rollback and RLS context restoration.
  - Malformed diagnostics fields → safe normalized empty containers, zero crash.
- Local verification:
  - `ruff check` & `ruff format --check`: passed on both changed/added files (`All checks passed!`, `2 files already formatted`).
  - Targeted pytest across Phases 7.5.3, 7.5.2, 7.5.1, 7.5, 7.4.8, 7.4.7, 7.4.6, 7.4.5, 7.4.4, 7.4.3, 7.4.1, 4.1, 4.1.1, 4.1.2, and tenant isolation: **170 passed, 2 skipped** (`test_phase744_postgres_retrieval_to_answer.py` skipped locally on SQLite; ran live and passed in CI `52998048574`).

---

## 4. CI Verification (`52998048574`)

All 5 required jobs completed successfully on `b3195baa768a722b324a85b4d9221a22ebeabeba`:

| Job | Status | Conclusion | Completed (UTC) |
| --- | --- | --- | --- |
| `PostgreSQL Migrations & RLS Integration Tests` | `completed` | `success` | `2026-12-31T16:20:49Z` |
| `Browser E2E (Playwright)` | `completed` | `success` | `2026-12-31T16:18:54Z` |
| `Validate Docker Compose` | `completed` | `success` | `2026-12-31T16:17:50Z` |
| `Frontend (Typecheck & Build)` | `completed` | `success` | `2026-12-31T16:17:55Z` |
| `Backend (Lint, Migrations, Tests)` | `completed` | `success` | `2026-12-31T16:19:07Z` |

---

## 5. Transaction & External Limitations

- `ConversationMessage`, `AgentExecution`, `Conversation` update, and `AuditEvent` commit in a **single transaction**. Ticket creation runs in a subsequent transaction with explicit rollback and honest `ticket_creation_status="failed"` on error.
- **CI PostgreSQL 16 integration:** PASS (`52998048574`, non-live chat wiring).
- **Controlled-fixture live Ollama evaluation:** Verified in Phase 7.4.3 (`qwen2.5:7b-instruct` 3/3 `8/8` + OOD; `qwen3.5:9b` 1/3 under 30s timeout).
- **Combined live PG16 `pgvector` + live Ollama/cloud LLM, local Docker/Redis 7 runtime, cloud LLM eval, and staging/production DR:** `BLOCKED`.
