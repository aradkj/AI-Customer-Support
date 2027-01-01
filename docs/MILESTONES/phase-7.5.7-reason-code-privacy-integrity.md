# Phase 7.5.7 — Semantic Reason-Code Allowlisting, Identifier Contract Validation & Diagnostic Privacy Closure

- **Starting HEAD:** `33e74906a7fc8232f6f50244b8561f98a105a34c`
- **Implementation Commit:** `a1a7e80564ec5f6e886e5d3ad777702dd5159caa` (`main`)
- **Verified CI Run (implementation):** [`53166343042`](https://github.com/aradkj/AI-Customer-Support/actions/runs/53166343042) — **5/5 jobs `completed / success`** (`attempt=1`)
- **Architecture:** Modular Monolith + single-agent LangGraph workflow (unchanged; zero multi-agent orchestration)

---

## 1. Critical Finding Remediated (`backend/app/modules/agent/service.py`)

Previously, `_sanitize_code()` accepted any string matching `^[A-Za-z0-9_:\-./]{1,128}$`. Regex-safe secrets such as `TOP_SECRET_SENTINEL_XYZ_7788`, `CUSTOMER_PRIVATE_TOKEN_123456`, `document_derived_text_without_spaces`, and `ARBITRARY_PREFIX:TOP_SECRET_VALUE` could pass syntax validation and be persisted in diagnostics.

---

## 2. Semantic Reason-Code & Identifier Contracts

1. **Exact Allowlist (`_KNOWN_REASON_CODES`):** Derived directly from `git grep` across `classifier.py`, `evidence.py`, `graph.py`, `service.py`, `langgraph_live_eval.py`, and provider error codes. Any value not in `_KNOWN_REASON_CODES` is rejected unless it carries a known dynamic prefix below.
2. **Explicit Prefix Allowlist (`_KNOWN_REASON_PREFIXES`):** Includes `uncovered_factual_unit`, `indirect_injection_quarantined`, `unsupported_numeric_value`, `unsupported_response_numeric_value`, `unsupported_guarantee_term`, `unsupported_response_guarantee_term`, `claim_cites_quarantined_evidence`, `fabricated_citation`, `missing_evidence_record`, `unsupported_claim_citation`, `claim_citation_not_in_referenced_set`, `claim_cites_outdated_version`, `duplicate_final_citation_id`, `missing_citation_organization_id`, `empty_or_invalid_citation_organization_id`, `foreign_citation_organization_id`, `quarantined_final_citation`, `ineligible_final_citation`, `duplicate_claim_citation_id`, `claim_cites_quarantined_citation`, `claim_cites_ineligible_citation`, `final_citation_unbacked_by_supported_claim`, `unreferenced_final_citation`, `quarantined_referenced_citation`, `ineligible_referenced_citation`, and `retrieval_error`. Normalized strictly to `<known_prefix>:redacted`.
3. **Unknown / Arbitrary Input:** Replaced with `"redacted_reason"` (arbitrary prefixes are **never** preserved).
4. **Conflict Attributes (`_safe_conflicts`):** Restricted to exact membership in `_KNOWN_REASON_CODES` (removed `_SAFE_CODE_RE` fallback).
5. **Identifier Contract (`_safe_id`):** Accepts only:
   - Lowercase canonical UUIDv4 (`_UUID_RE`)
   - Canonical citation reference `cit:<ver>:<chunk>` (`_CITATION_ID_RE`)
   - Short lowercase non-underscore ID (`_SHORT_ID_RE = ^[a-z0-9][a-z0-9\-.]{0,23}$`)
   - Rejects uppercase/underscore-separated prose, `document_derived_text_without_spaces`, `TOP_SECRET_SENTINEL_XYZ_7788`, and oversized strings.

---

## 3. Adversarial Regression Tests & Verification

- Added `backend/tests/security/test_phase757_reason_code_privacy_integrity.py`:
  - Regex-safe sentinels (`TOP_SECRET_SENTINEL_XYZ_7788`, `CUSTOMER_PRIVATE_TOKEN_123456`, `document_derived_text_without_spaces`, `ARBITRARY_PREFIX:TOP_SECRET_VALUE`, `"x" * 60`) verified absent from both `AgentExecution.diagnostics_json` and `AuditEvent.metadata_json` while leaving customer-facing `ConversationMessage.content` unaffected.
  - Caught and tightened `_SHORT_ID_RE` when `document_derived_text_without_spaces` bypassed the initial 36-char underscore-permitting pattern.
  - Known codes, prefixed codes (`uncovered_factual_unit:redacted`, `fabricated_citation:redacted`), UUIDs, and `cit:<uuid>:<uuid>` identifiers preserved intact.
- Local verification:
  - `ruff check` & `ruff format --check`: passed cleanly (`All checks passed!`, `2 files already formatted`).
  - Phase 7.5.6 + Phase 7.5.7 re-run: **16/16 passed**.
  - Full Phase 4.1–7.5.7 run (prior to tightening `_SHORT_ID_RE`): **204 passed, 1 adversarial catch (fixed above), 2 skipped** (`test_phase744_postgres_retrieval_to_answer.py` skipped locally on SQLite; ran live and passed in CI `53166343042`).

---

## 4. CI Verification (`53166343042`)

All 5 required jobs completed successfully on `a1a7e80564ec5f6e886e5d3ad777702dd5159caa`:

| Job | Status | Conclusion | Completed (UTC) |
| --- | --- | --- | --- |
| `Backend (Lint, Migrations, Tests)` | `completed` | `success` | `2027-01-01T16:32:16Z` |
| `Validate Docker Compose` | `completed` | `success` | `2027-01-01T16:31:20Z` |
| `Browser E2E (Playwright)` | `completed` | `success` | `2027-01-01T16:32:07Z` |
| `PostgreSQL Migrations & RLS Integration Tests` | `completed` | `success` | `2027-01-01T16:34:14Z` |
| `Frontend (Typecheck & Build)` | `completed` | `success` | `2027-01-01T16:31:44Z` |

---

## 5. Remaining External Limitations

- **CI PostgreSQL 16 integration:** PASS (`53166343042`, non-live chat wiring).
- **Controlled-fixture live Ollama evaluation:** Verified in Phase 7.4.3 (`qwen2.5:7b-instruct` 3/3 `8/8` + OOD; `qwen3.5:9b` 1/3 under 30s timeout).
- **Combined live PG16 `pgvector` + live Ollama/cloud LLM, local Docker/Redis 7 runtime, cloud LLM eval, and staging/production DR:** `BLOCKED`.
