# Phase 7.5.6 — Diagnostic Content Classification, Strict Boolean Metadata & Persistence Boundary Completion

- **Starting HEAD:** `8a7db31228e13fa74e695cf247153a7ab9d1dcad`
- **Implementation Commit:** `02a81fb979ed91d1db0ff7fc1a6f023571dfe442` (`main`)
- **Verified CI Run (implementation):** [`53149073703`](https://github.com/aradkj/AI-Customer-Support/actions/runs/53149073703) — `completed / success` (**5/5 jobs passed**, `attempt=1`)
- **Architecture:** Modular Monolith + single-agent LangGraph workflow (unchanged; zero multi-agent orchestration)

---

## 1. Diagnostic Free-Text Classification & Privacy Policy (`service.py`)

| Field | Classification | Persisted Representation |
| --- | --- | --- |
| `claim_verification_results.claim` / `response_span` | Document/LLM free text | **Omitted** from persisted `diagnostics_json`. |
| `claim_verification_results.issues` | Machine reason codes | `_sanitize_code()`: strict `[A-Za-z0-9_:\-./]{1,128}` or `<prefix>:redacted` / `redacted_reason`. |
| `claim_verification_results.citation_ids` | Identifiers | `_safe_id()`: strict `[A-Za-z0-9_:\-.]{1,128}` only. |
| `conflicts.explanation` / `values` | Free text / policy values | **Omitted**; stores only `value_count` (int), validated `attribute`, and validated `chunk_ids`. |
| `quarantined_chunks` IDs (`chunk_id`, `citation_id`, `document_id`) | Identifiers | `_safe_id()` only; free-text or space-containing values dropped. |
| `quarantined_chunks.reason` | Controlled enum | `{"indirect_prompt_injection", "quarantined"}`; any other value normalized to `"quarantined"`. |
| `risk_reasons`, `evidence_reasons`, `verification_issues` | Machine reason codes | `_sanitize_code()` preserving safe machine prefixes (e.g. `uncovered_factual_unit:redacted`) while redacting any free-text suffix. |

Removed unused `_ALLOWED_CLAIM_RESULT_KEYS` and `_ALLOWED_CONFLICT_KEYS` constants.

---

## 2. Strict Boolean Validation (`_strict_bool_flag`)

Replaced generic `bool(final_state.get(...))` conversions with `_strict_bool_flag(raw, field_present=..., fail_closed_on_malformed=True)` for:
- `prompt_injection_detected` (`malformed_prompt_injection_flag`)
- `indirect_injection_detected` (`malformed_indirect_injection_flag`, reused for both `diagnostics_json` and `AuditEvent`)
- `handoff_recommended` (`malformed_handoff_flag`)

Rules:
- Absent key → `(False, False)`
- Actual `bool` → `(raw, False)`
- Present non-bool (`"false"`, `0`, `1`, `None`, objects) → `(True, True)` (fail-closed)
- For `outcome == "answered"`, any malformed boolean flag atomically converts persisted state to `ABSTAINED` + `handoff_recommended=True` + `citations_json=[]` + localized EN/FA safe abstention text.
- `verification_passed` continues to require exact `is True` for `ANSWERED`.

---

## 3. Regression Tests & Verification

- Added `backend/tests/security/test_phase756_diagnostic_and_boolean_integrity.py` (10 tests):
  - Secret sentinel redaction across `risk_reasons`, `evidence_reasons`, `verification_issues`, `quarantined_chunks` IDs/reason, `claim_verification_results` (`claim`, `response_span`, `issues`, `citation_ids`), and `conflicts` (`attribute`, `values`, `explanation`, `chunk_ids`).
  - Malformed non-bool values (`"false"`, `0`, `1`, `None`) for `prompt_injection_detected`, `indirect_injection_detected`, and `handoff_recommended` all fail closed to `ABSTAINED` with matching `AuditEvent`.
  - Valid boolean `False` flags on `ANSWERED` continue to succeed.
- Caught and fixed one real compatibility interaction during full regression run: `test_agent_phase412_exact_span_coverage.py::test_api_abstains_on_compound_claim_bypass` checks `i.startswith("uncovered_factual_unit:")`, so `_sanitize_code()` now preserves safe machine prefixes before `:` (`uncovered_factual_unit:redacted`) while redacting any free-text suffix.
- Local verification:
  - `ruff check` & `ruff format --check`: passed cleanly.
  - Phase 4.1.2 + Phase 7.5.6 re-run: **21/21 passed**.
  - Full Phase 4.1–7.5.6 suite: **199 passed, 2 skipped** (`test_phase744_postgres_retrieval_to_answer.py` skipped locally on SQLite; ran live and passed in CI `53149073703`).

---

## 4. CI Verification (`53149073703`)

All 5 required jobs completed successfully on `02a81fb979ed91d1db0ff7fc1a6f023571dfe442`:

| Job | Status | Conclusion | Completed (UTC) |
| --- | --- | --- | --- |
| `Backend (Lint, Migrations, Tests)` | `completed` | `success` | `2027-01-01T14:05:32Z` |
| `Browser E2E (Playwright)` | `completed` | `success` | `2027-01-01T14:05:06Z` |
| `PostgreSQL Migrations & RLS Integration Tests` | `completed` | `success` | `2027-01-01T14:07:32Z` |
| `Frontend (Typecheck & Build)` | `completed` | `success` | `2027-01-01T14:04:38Z` |
| `Validate Docker Compose` | `completed` | `success` | `2027-01-01T14:04:23Z` |

---

## 5. Remaining External Limitations

- **CI PostgreSQL 16 integration:** PASS (`53149073703`, non-live chat wiring).
- **Controlled-fixture live Ollama evaluation:** Verified in Phase 7.4.3 (`qwen2.5:7b-instruct` 3/3 `8/8` + OOD; `qwen3.5:9b` 1/3 under 30s timeout).
- **Combined live PG16 `pgvector` + live Ollama/cloud LLM, local Docker/Redis 7 runtime, cloud LLM eval, and staging/production DR:** `BLOCKED`.
