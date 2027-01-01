# Phase 7.5.9 — Cross-Field Identifier Coherence, Citation-to-Record Binding & Persistence Provenance Integrity

- **Starting HEAD:** `9eac7112299c05931623161071f7c60276833ae9`
- **Implementation Commit:** `223dfb30eb5c99c9c122ee864e969aa47c38d31a` (`main`)
- **Verified CI Run (implementation):** [`53169660469`](https://github.com/aradkj/AI-Customer-Support/actions/runs/53169660469) — `completed / success` (**5/5 jobs passed**, `attempt=1`)
- **Architecture:** Modular Monolith + single-agent LangGraph workflow (unchanged; zero multi-agent orchestration)

---

## 1. Cross-Field Identifier Coherence Invariants (`backend/app/modules/agent/service.py`)

| Relationship | Enforceable at Persistence Boundary? | Behavior |
| --- | --- | --- |
| `quarantined_chunks.citation_id` ↔ `chunk_id` | **Yes** | Embedded chunk UUID (`citation_id.split(":")[2]`) MUST equal `chunk_id`; contradictory entries are dropped. |
| `final_citations.citation_id` ↔ `version_id` / `chunk_id` | **Yes** | When `citation_id` is canonical `cit:<ver>:<chunk>` and `version_id` or `chunk_id` is present on the dict, it MUST match the embedded UUID; mismatch emits `inconsistent_final_citation_components` and fails closed atomically on `ANSWERED`. |
| `final_citations` ↔ `quarantined_chunks` | **Yes** | On `ANSWERED`, if any citation matches a quarantined `citation_id`, `chunk_id`, or embedded chunk UUID, fails closed atomically with `quarantined_citation_in_final_answer` → `ABSTAINED`, `handoff_recommended=True`, `citations_json=[]`, safe localized EN/FA message. |
| `claim_verification_results.citation_ids[]` uniqueness | **Yes** | Deduplicated deterministically while preserving order. |
| `conflicts.chunk_ids[]` uniqueness | **Yes** | Deduplicated deterministically while preserving order. |
| `document_id` ↔ `version_id` / `chunk_id` DB FK ownership | **DB / Retrieval boundary** | Cannot be verified purely from in-memory diagnostic dicts without querying PostgreSQL; authoritatively enforced by `HybridRetrievalService`, `CitationService.resolve()`, and PostgreSQL `FORCE RLS`. |

Added `_KNOWN_REASON_CODES` entries: `quarantined_citation_in_final_answer`, `inconsistent_final_citation_components`, and `inconsistent_quarantine_citation_chunk`.

---

## 2. Regression Tests & Verification

- Added `backend/tests/security/test_phase759_cross_field_identifier_coherence.py`:
  - `test_quarantine_mismatched_citation_and_chunk_id_dropped`
  - `test_answered_with_mismatched_final_citation_components_fails_closed`
  - `test_answered_citing_quarantined_chunk_fails_closed`
  - `test_coherent_answered_and_deduped_claim_conflict_ids_preserved`
- Local verification:
  - `ruff check` & `ruff format --check`: passed cleanly (`All checks passed!`, `2 files already formatted`).
  - Full Phase 4.1–7.5.9 suite: **232 passed, 2 skipped** (`test_phase744_postgres_retrieval_to_answer.py` skipped locally on SQLite; ran live and passed in CI `53169660469`).

---

## 3. CI Verification (`53169660469`)

All 5 required jobs completed successfully on `223dfb30eb5c99c9c122ee864e969aa47c38d31a`:

| Job | Status | Conclusion | Completed (UTC) |
| --- | --- | --- | --- |
| `Frontend (Typecheck & Build)` | `completed` | `success` | `2027-01-01T16:59:16Z` |
| `Backend (Lint, Migrations, Tests)` | `completed` | `success` | `2027-01-01T17:00:14Z` |
| `PostgreSQL Migrations & RLS Integration Tests` | `completed` | `success` | `2027-01-01T17:02:26Z` |
| `Browser E2E (Playwright)` | `completed` | `success` | `2027-01-01T16:59:45Z` |
| `Validate Docker Compose` | `completed` | `success` | `2027-01-01T16:59:05Z` |

---

## 4. Remaining External Limitations

- **CI PostgreSQL 16 integration:** PASS (`53169660469`, non-live chat wiring).
- **Controlled-fixture live Ollama evaluation:** Verified in Phase 7.4.3 (`qwen2.5:7b-instruct` 3/3 `8/8` + OOD; `qwen3.5:9b` 1/3 under 30s timeout).
- **Combined live PG16 `pgvector` + live Ollama/cloud LLM, local Docker/Redis 7 runtime, cloud LLM eval, and staging/production DR:** `BLOCKED`.
