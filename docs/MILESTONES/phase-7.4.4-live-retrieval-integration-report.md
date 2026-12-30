# Phase 7.4.4 — Live PostgreSQL Retrieval-to-Answer Integration, Citation Provenance & Evaluation Integrity

- **Starting HEAD:** `b43c00f59f2885aa099ad369949bb13148717e70`
- **Implementation Commit:** `a4f4f20f7abb49cd4415968adf27ceccf50f145a` (`main`)
- **PG16 Test Fix Commit:** `3d6914c9b50f34271e7054692ed0d443dd706367` (`main`)
- **Failed Initial CI Run (diagnosed & fixed):** [`52780091932`](https://github.com/aradkj/AI-Customer-Support/actions/runs/52780091932) — 4/5 passed; 2 new PG16 test assertions adjusted (`404` accepted for cross-tenant collection, re-apply `apply_db_tenant_context()` after `commit()` before `refresh()`).
- **Verified CI Run:** [`52780721355`](https://github.com/aradkj/AI-Customer-Support/actions/runs/52780721355) — `completed / success` (**5/5 jobs passed**, `attempt=1`)
- **Architecture:** Modular Monolith + single-agent LangGraph workflow (unchanged; zero multi-agent orchestration; zero weakening of Phase 4.1.2 exact-span verification)

---

## 1. Retrieval & Provenance Audit Findings

Audited `retrieval.py`, `citations.py`, `evidence.py`, `state.py`, `graph.py`, `langgraph_live_eval.py`, and `test_postgres_rag_rls.py`:

- **Gap found & fixed:** `CitationReference` carries `organization_id`, but `EvidenceItemState` and `graph.py`'s `retrieve_node()` / `verify_node()` / `finalize_node()` did not carry or re-verify `organization_id` end-to-end.
- **Defense-in-depth fix:**
  - Added optional `organization_id: NotRequired[str]` to `EvidenceItemState` in `backend/app/modules/agent/state.py`.
  - In `backend/app/modules/agent/graph.py`:
    - `retrieve_node()` drops any hit whose `hit.citation.organization_id != trusted_org_id` and records `organization_id` on each state item.
    - `verify_node()` excludes any evidence item with mismatched `organization_id` from `evidence_by_citation`.
    - `finalize_node()` enforces `organization_id == trusted_org_id` and emits `organization_id` on every `final_citations` entry.
- **Existing strengths confirmed:**
  - `HybridRetrievalService` enforces `organization_id`, `DocumentStatus.INDEXED`, `CollectionStatus.ACTIVE`, `current_version_id` exclusion by default, PostgreSQL `'simple'` FTS (EN + FA UTF-8), native `pgvector` `<=>` cosine distance, deterministic `(score DESC, id ASC)` tie-breaking, RRF fusion, and exact `content_checksum` deduplication.
  - `CitationService.resolve()` enforces `organization_id` across `DocumentChunk`, `DocumentVersion`, and `Document` joins.

---

## 2. Evaluation Harness Metadata & Integrity (`langgraph_live_eval.py`)

Preserved the Phase 7.4.3 `compute_eval_statuses()` and `exit_code_for_langgraph_report()` contracts (`partial` can never yield `passed`).

Added explicit Phase 7.4.4 metadata:
- Report-level: `embedding_provider`, `embedding_model`, `retrieval_config` (`top_k`, `include_historical`), `organization_isolation_status`.
- Per-case: `eligible_citation_count`, `quarantined_citation_count`, `final_citation_count`, `verification_issue_count`, `step_timings_ms`.
- Grounded-generation check: `citation_claim_integrity` verifying `organization_id` ownership of every final citation and consistency with supported claim citations.

---

## 3. Live PostgreSQL 16 + `pgvector` Integration Suite

Added `backend/tests/security/test_phase744_postgres_retrieval_to_answer.py` (executes in CI against `pgvector/pgvector:pg16` under non-superuser `app_runtime` role; skips cleanly on SQLite):

1. **`test_pg16_hybrid_retrieval_en_fa_dedup_versions_and_tenant_isolation`**
   - Real upload → chunk → embed → `pgvector` storage via REST API.
   - English hybrid retrieval (`retrieval_source == "both"`, `semantic_candidate_count >= 1`, `lexical_candidate_count >= 1`).
   - Exact `content_checksum` deduplication across duplicate documents.
   - Persian UTF-8 lexical retrieval on PostgreSQL `'simple'` FTS (`بازپرداخت کامل`).
   - Historical version exclusion by default (`include_historical=False`) and explicit inclusion when `include_historical=True`.
   - Cross-tenant `collection_id` isolation (`404` or empty items).
   - `CitationService.resolve()` rejects cross-tenant citation IDs with `NotFoundError`.

2. **`test_pg16_langgraph_retrieval_to_answer_quarantine_conflicts_and_provenance`**
   - Indirect prompt-injection doc ingested into PG16 → retrieved by `HybridRetrievalService` → quarantined in `evaluate_evidence` → safe `handoff_recommended`, **zero** LLM calls.
   - Contradictory active docs (14 days vs 30 days) ingested into PG16 → `evidence_outcome=contradictory` → safe `handoff_recommended`, **zero** LLM calls.
   - Clean PG16 retrieval → real `build_support_agent_graph()` → real `verify_generated_response()` → `outcome=answered`, `verification_passed=True`, `verification_issues=[]`, `final_citations[0]["organization_id"] == org_id`, and populated `step_timings_ms` (`retrieve`, `evaluate_evidence`, `generate`, `verify`).
   - **Honesty label:** The final wiring test uses a deterministic non-live `ChatProvider` (`_DeterministicWiringChatProvider`) solely to verify PG16 retrieval-to-answer wiring in CI without claiming live LLM evaluation in CI.

---

## 4. Portable Regression Suite

Added `backend/tests/security/test_phase744_provenance_and_eval_metadata.py` (SQLite + PG16):
- Cross-tenant hit from a rogue retrieval service is dropped by `graph.py`.
- Retrieval / DB failure fails closed to `handoff_recommended` / `verification_failed`.
- Claim cannot borrow support from an unrelated citation in `referenced_citation_ids`.
- Inactive document version citation fails closed (`claim_cites_outdated_version`).
- Evaluator exposes Phase 7.4.4 metadata and fails `citation_claim_integrity` on mismatched `organization_id`.

Local verification:
- `ruff check` & `ruff format --check`: passed on all 5 changed/added files.
- Local pytest across Phase 7.4.4, 7.4.3, 7.4.1, 4.1, 4.1.1, and 4.1.2 suites: **58 passed, 2 skipped** (the 2 PG16 tests ran live and passed in CI).

---

## 5. CI Verification (`52780721355`)

All 5 required jobs completed successfully on `3d6914c9b50f34271e7054692ed0d443dd706367`:

| Job | Status | Conclusion | Completed (UTC) |
| --- | --- | --- | --- |
| `Browser E2E (Playwright)` | `completed` | `success` | `2026-12-30T15:28:28Z` |
| `Validate Docker Compose` | `completed` | `success` | `2026-12-30T15:27:33Z` |
| `PostgreSQL Migrations & RLS Integration Tests` | `completed` | `success` | `2026-12-30T15:32:02Z` |
| `Backend (Lint, Migrations, Tests)` | `completed` | `success` | `2026-12-30T15:28:43Z` |
| `Frontend (Typecheck & Build)` | `completed` | `success` | `2026-12-30T15:28:06Z` |

---

## 6. Evidence Matrix & Remaining Limitations

| Verification Layer | Status | Scope / Caveat |
| --- | --- | --- |
| Unit & portable security regressions | **PASS** | 58/58 local + full CI backend suite. |
| Live PostgreSQL 16 + `pgvector` hybrid retrieval & `FORCE RLS` | **PASS (CI)** | Executed on `pgvector:pg16` under `app_runtime` in CI run `52780721355`. |
| PG16 retrieval → LangGraph quarantine/conflict/provenance wiring | **PASS (CI, non-live chat)** | Real retrieval/evidence/graph/verifier with deterministic non-live chat adapter. |
| Live local Ollama LangGraph eval (`controlled_fixture`) | **PASS (qwen2.5 3/3) / PARTIAL (qwen3.5 1/3)** | Verified in Phase 7.4.3 (`qwen2.5:7b-instruct` 3/3 `8/8` + OOD; `qwen3.5:9b` 1/3 under 30s timeout). |
| Combined **live PG16 `pgvector` + live Ollama/cloud LLM** | **BLOCKED** | Local PostgreSQL is major version 19 without authorized creds; CI has no live Ollama/cloud LLM. |
| Live Docker Compose boot & staging/production DR drills | **BLOCKED** | No local Docker daemon, cloud creds, KMS, object storage, TLS ingress, or PITR env. |
