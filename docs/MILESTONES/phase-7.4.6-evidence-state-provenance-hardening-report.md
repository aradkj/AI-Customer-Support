# Phase 7.4.6 — Mandatory Evidence Provenance in Typed State, Runtime Boundary Validation & Malformed Evidence Fail-Closed Hardening

- **Starting HEAD:** `c7c02ecda411c4a395d5f7101909bcda22893839`
- **Implementation Commit:** `90dc7713faaacca3ae1efc7621347ea546d48305` (`main`)
- **Verified CI Run:** [`52982632173`](https://github.com/aradkj/AI-Customer-Support/actions/runs/52982632173) — `completed / success` (**5/5 jobs passed**, `attempt=1`)
- **Architecture:** Modular Monolith + single-agent LangGraph workflow (unchanged; zero multi-agent orchestration; zero weakening of Phase 4.1.2 exact-span verification)

---

## 1. Audit Findings & Changes

1. **Typed State Contract (`backend/app/modules/agent/state.py`):**
   - Changed `EvidenceItemState.organization_id` from `NotRequired[str]` to required `str` (removed unused `NotRequired` import).
   - Verified via `git grep EvidenceItemState` that the sole production constructor is `retrieve_node()` in `graph.py`.
2. **Retrieval, Verification & Finalization Boundary Hardening (`backend/app/modules/agent/graph.py`):**
   - Extracted `_canonical_evidence_map(raw_items, trusted_org_id)`:
     - Rejects non-list containers (`malformed_evidence_items`), non-dict entries (`malformed_evidence_entry`), missing/empty/non-string `citation_id` (`missing_or_invalid_citation_id`), missing/null/empty/whitespace/foreign `organization_id` (`invalid_evidence_organization_id`), and ambiguous duplicate `citation_id` entries (`duplicate_evidence_citation_id` — removes the ambiguous ID entirely so citation substitution is impossible).
   - Extracted `_extract_quarantined_ids(raw_quarantined)` to safely skip non-list/non-dict/malformed `quarantined_chunks` entries without crashing.
   - `retrieve_node()` validates `citation_id` and `organization_id == trusted_org_id`, drops ambiguous duplicate `citation_id`s with bounded reason codes (`dropped_invalid_citation_id`, `dropped_invalid_organization_id`, `dropped_duplicate_citation_id`), and requires `bool(items)` for `retrieval_is_sufficient`.
   - `evaluate_evidence()` safely filters non-list/non-dict `evidence_items`.
   - `verify_node()` uses `_canonical_evidence_map()` and `_extract_quarantined_ids()`, failing closed (`verification_passed=False`) with bounded issue codes on any anomaly.
   - `finalize_node()` re-validates with `_canonical_evidence_map()` and `_extract_quarantined_ids()`; if any integrity issue exists or no valid citation remains, it returns a fail-closed `ABSTAINED` / `handoff_recommended=True` response with `final_citations=[]`.
3. **Canonical Duplicate-Citation Policy (`backend/app/modules/agent/langgraph_live_eval.py`):**
   - Extended `validate_citation_claim_integrity()` to reject:
     - Duplicate `citation_id`s in `final_citations` (`duplicate_final_citation_id:<cid>`).
     - Duplicate `citation_id`s within a single claim's `citation_ids` (`duplicate_claim_citation_id:<cid>`).
   - Multiple **distinct** claims sharing the same valid eligible `citation_id` remain explicitly allowed.
   - Phase 7.4.3 `compute_eval_statuses()` and `exit_code_for_langgraph_report()` contracts are unchanged.

---

## 2. Regression Suite & Verification

- Added `backend/tests/security/test_phase746_evidence_state_provenance.py` verifying:
  - `organization_id` and `citation_id` are in `EvidenceItemState.__required_keys__` (not `__optional_keys__`).
  - `_canonical_evidence_map()` accepts valid same-org items and fails closed on non-list, `None`, non-dict, missing/null/empty/whitespace/foreign `organization_id`, missing/empty/non-string `citation_id`, and ambiguous duplicate `citation_id`s.
  - `_extract_quarantined_ids()` safely handles malformed entries.
  - `validate_citation_claim_integrity()` rejects duplicate final citations and duplicate claim citations while allowing distinct claims sharing one valid citation.
- Local verification:
  - `ruff check` & `ruff format --check`: passed across all 4 modified/added files.
  - Targeted pytest across Phases 7.4.6, 7.4.5, 7.4.4, 7.4.3, 7.4.1, 4.1, 4.1.1, and 4.1.2: **98 passed, 2 skipped** (`test_phase744_postgres_retrieval_to_answer.py` skipped locally due to SQLite; executed live and passed in CI `52982632173`).

---

## 3. CI Verification (`52982632173`)

All 5 required jobs completed successfully on `90dc7713faaacca3ae1efc7621347ea546d48305`:

| Job | Status | Conclusion | Completed (UTC) |
| --- | --- | --- | --- |
| `Validate Docker Compose` | `completed` | `success` | `2026-12-31T14:34:00Z` |
| `Backend (Lint, Migrations, Tests)` | `completed` | `success` | `2026-12-31T14:35:22Z` |
| `Browser E2E (Playwright)` | `completed` | `success` | `2026-12-31T14:35:01Z` |
| `Frontend (Typecheck & Build)` | `completed` | `success` | `2026-12-31T14:34:09Z` |
| `PostgreSQL Migrations & RLS Integration Tests` | `completed` | `success` | `2026-12-31T14:38:29Z` |

---

## 4. Remaining External Limitations

- Combined **live PostgreSQL 16 `pgvector` + live Ollama/cloud LLM** evaluation remains **`BLOCKED`** (local PostgreSQL is major version 19 without authorized creds; CI has no live Ollama/cloud LLM).
- Live Docker Compose boot, local Redis 7, cloud LLM evaluation, and staging/production DR drills (object storage, KMS, TLS, PITR) remain **`BLOCKED`**.
