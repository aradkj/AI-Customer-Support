# Phase 7.5.2 — Strict Agent Outcome Allowlist & Fail-Closed Persistence State Validation

- **Starting HEAD:** `bc7d8b9f4b03fb420acc4668b83a1ac46134fd9c`
- **Implementation Commit:** `b761b4dd354bf826dad42111894ae5c671a98ff1` (`main`)
- **Verified CI Run:** [`52990661002`](https://github.com/aradkj/AI-Customer-Support/actions/runs/52990661002) — `completed / success` (**5/5 jobs passed**, `attempt=1`)
- **Architecture:** Modular Monolith + single-agent LangGraph workflow (unchanged; zero multi-agent orchestration)

---

## 1. Permissive Behavior Remediated

- **Previous Phase 7.5.1 behavior:** `_validate_final_citations_atomically()` checked `is_grounded_answer = outcome == AgentOutcome.ANSWERED.value` and treated every other string (including unknown, empty, missing, malformed, or `failed`) as a legitimate no-citation outcome.
- **Reachability:** Not reachable through an unmodified `build_support_agent_graph()` run, **but reachable** if a corrupted state, custom wrapper, or future regression returns an unknown/missing/invalid outcome.

---

## 2. Explicit Outcome Allowlist (`backend/app/modules/agent/service.py`)

Using the canonical `AgentOutcome` enum:

- **Category A — Grounded answer (`_GROUNDED_OUTCOMES`):**
  - `AgentOutcome.ANSWERED` (`"answered"`) — requires non-empty, valid, unique, same-org citations (all-or-nothing).
- **Category B — Legitimate no-citation outcomes (`_LEGITIMATE_NO_CITATION_OUTCOMES`):**
  - `AgentOutcome.CLARIFICATION` (`"clarification"`)
  - `AgentOutcome.ABSTAINED` (`"abstained"`)
  - `AgentOutcome.HANDOFF_RECOMMENDED` (`"handoff_recommended"`)
  - `AgentOutcome.REFUSED` (`"refused"`)
- **Category C — Invalid / unknown / disallowed (including `failed`, `""`, `"   "`, `None`, non-strings, uppercase `"ANSWERED"`):**
  - Always fails closed with `(False, [], ["invalid_or_unknown_outcome"])`.
  - `SupportAgentService` persists `outcome="abstained"`, `handoff_recommended=True`, `citations_json=[]`, localized EN/FA safe abstention text (never persists raw unverified text), `abstention_reason="verification_failed: invalid_or_unknown_outcome"`, and records `"invalid_or_unknown_outcome"` in `diagnostics_json["verification_issues"]`.

---

## 3. Regression Tests & Verification

- Added `backend/tests/security/test_phase752_outcome_allowlist_persistence.py` covering all legitimate no-citation outcomes, valid `answered`, `answered` with missing citations, unknown/empty/whitespace/`None`/non-string/wrong-case/`failed` outcomes, and an end-to-end DB persistence test asserting actual persisted `ConversationMessage` and `AgentExecution` records.
- Local verification:
  - `ruff check` & `ruff format --check`: passed on both changed/added files (`All checks passed!`, `2 files already formatted`).
  - Targeted pytest across Phases 7.5.2, 7.5.1, 7.5, 7.4.8, 7.4.7, 7.4.6, 7.4.5, 7.4.4, 7.4.3, 7.4.1, 4.1, 4.1.1, 4.1.2, and tenant isolation: **165 passed, 2 skipped** (`test_phase744_postgres_retrieval_to_answer.py` skipped locally on SQLite; ran live and passed in CI `52990661002`).

---

## 4. CI Verification (`52990661002`)

All 5 required jobs completed successfully on `b761b4dd354bf826dad42111894ae5c671a98ff1`:

| Job | Status | Conclusion | Completed (UTC) |
| --- | --- | --- | --- |
| `Browser E2E (Playwright)` | `completed` | `success` | `2026-12-31T15:29:27Z` |
| `Validate Docker Compose` | `completed` | `success` | `2026-12-31T15:28:19Z` |
| `Frontend (Typecheck & Build)` | `completed` | `success` | `2026-12-31T15:28:28Z` |
| `Backend (Lint, Migrations, Tests)` | `completed` | `success` | `2026-12-31T15:29:37Z` |
| `PostgreSQL Migrations & RLS Integration Tests` | `completed` | `success` | `2026-12-31T15:31:25Z` |

---

## 5. Remaining External Limitations

- **CI PostgreSQL 16 integration:** PASS (`52990661002`, non-live chat wiring).
- **Controlled-fixture live Ollama evaluation:** Verified in Phase 7.4.3 (`qwen2.5:7b-instruct` 3/3 `8/8` + OOD; `qwen3.5:9b` 1/3 under 30s timeout).
- **Combined live PG16 `pgvector` + live Ollama/cloud LLM:** `BLOCKED`.
- **Local Docker Compose & Redis 7 runtime / Staging & production DR:** `BLOCKED`.
