# Phase 7.5 — End-to-End Agent Trust-Boundary Audit, State Integrity & Security Regression Closure

- **Starting HEAD:** `bb758174df536b0643b3655b5acb43c0cb9c4483`
- **Implementation Commit:** `80a0a5c1566b869e5c9de0be1b5d2a1870f917bb` (`main`)
- **Verified CI Run:** [`52988271315`](https://github.com/aradkj/AI-Customer-Support/actions/runs/52988271315) — `completed / success` (**5/5 jobs passed**, `attempt=1`)
- **Architecture:** Modular Monolith + single-agent LangGraph workflow (unchanged; zero multi-agent orchestration)

---

## 1. End-to-End Trust-Boundary Inventory

| Stage | Trusted Source | Untrusted Input | Actual Control Verified |
| --- | --- | --- | --- |
| API ingress (`router.py` / `schemas.py`) | JWT + `OrgAccessContext` | Customer `message`, `conversation_id`, `collection_id` | Strict Pydantic bounds (`message`: 1–4000 chars), `Permission.RETRIEVAL_QUERY` / `AUDIT_READ`, org-scoped queries, internal notes excluded on `list_messages`. |
| Conversation & history (`service.py`) | Authenticated `organization.id` | Passed `Conversation` object, DB history rows | **Phase 7.5 fix:** rejects `conversation.organization_id != organization.id`; `load_bounded_history()` filters `organization_id`, `is_internal.is_(False)`, `APPROVED_HISTORY_ROLES`, message count & char caps. |
| Prompt injection & risk (`classifier.py`, `graph.py`) | Deterministic rules | Customer text | Routes `REFUSE_OR_ABSTAIN`, `HUMAN_REVIEW_REQUIRED`, `CLARIFICATION_REQUIRED` before retrieval/LLM. |
| Retrieval (`retrieval.py`, `graph.py`) | `trusted_org_id` + PG `FORCE RLS` | Retrieved chunks/metadata | Active `DocumentStatus.INDEXED`, `CollectionStatus.ACTIVE`, `current_version_id` by default, PG16 `'simple'` FTS + `pgvector`, `content_checksum` dedup, `retrieve_node()` drops invalid/foreign/duplicate `citation_id`s. |
| Indirect-injection quarantine (`evidence.py`) | `screen_and_quarantine_evidence()` | Chunk excerpts | Quarantined chunks replaced out of `evidence_items` before generation; metadata omits raw excerpt (`chunk_id`, `citation_id`, `document_id`, `reason`, `pattern_count` only). |
| Generation & parsing (`generator.py`) | `ModelRouterService` + allowlist | LLM JSON output | Strict `StructuredAgentOutput` validation; untrusted XML wrapping; `ProviderError`/`ValueError` fail closed. |
| Verification (`evidence.py`, `graph.py`) | `_canonical_evidence_map()` + `validate_quarantined_chunks()` + `validate_referenced_citation_ids()` | Draft, claims, citations, state | Phase 4.1.2 exact-span verification intact; required `EvidenceItemState.organization_id`; malformed/duplicate/foreign/quarantined items fail closed. |
| Finalization (`graph.py`) | Independent re-validation | Upstream graph state | Re-validates `evidence_items`, `quarantined_chunks`, `referenced_citation_ids`; aborts to `ABSTAINED` / `handoff_recommended=True` / `final_citations=[]` on any anomaly. |
| Persistence & audit (`service.py`) | `org_id` + RLS context | `final_state["final_citations"]` | **Phase 7.5 fix:** `_sanitize_final_citations_for_persistence()` drops foreign, missing-org, malformed, and duplicate citations before writing `ConversationMessage` & `AgentExecution`; RLS re-applied after `invoke()` commit. |
| Evaluator (`langgraph_live_eval.py`) | `org.id` + shared validators | Graph output state | Reuses `validate_quarantined_chunks()` & `validate_referenced_citation_ids()` unconditionally on `expect_llm_called=True`; Phase 7.4.3 status contract preserved. |

---

## 2. Demonstrated Findings & Remediations

1. **Finding #1 — Missing `conversation.organization_id` guard in `SupportAgentService` (MEDIUM, Fixed):**
   - `router.py` checked org ownership, but `SupportAgentService.handle_customer_message_with_handoff()` trusted the passed `Conversation` object without asserting `conversation.organization_id == organization.id`.
   - **Fix:** Added explicit `if conversation.organization_id != organization.id: raise NotFoundError("Conversation not found.", code="conversation_not_found")`.
2. **Finding #2 — Unvalidated `final_citations` persisted in `service.py` (MEDIUM, Fixed):**
   - `service.py` persisted `list(final_state.get("final_citations") or [])` directly into `ConversationMessage.citations_json` and `AgentExecution.citations_json`.
   - **Fix:** Added `_sanitize_final_citations_for_persistence()` enforcing dict shape, non-empty `citation_id`, exact `organization_id == trusted_org_id`, and deduplication.
3. **Finding #3 — `quarantined_chunks` raw excerpt exposure check (VERIFIED CLEAN):**
   - Confirmed `screen_and_quarantine_evidence()` never stores raw document excerpts in `quarantined_chunks` metadata.

---

## 3. Regression Tests & Verification

- Added `backend/tests/security/test_phase75_end_to_end_agent_trust_boundaries.py`:
  - `test_service_rejects_cross_organization_conversation`
  - `test_bounded_history_excludes_internal_notes_system_and_foreign_org`
  - `test_persistence_citation_sanitizer_drops_foreign_missing_malformed_and_dups`
  - `test_quarantine_metadata_does_not_leak_raw_document_excerpt`
- Local verification:
  - `ruff check` & `ruff format --check`: passed on both changed/added files (`All checks passed!`, `2 files already formatted`).
  - Phase 7.5 suite: **4/4 passed**.
  - Phase 4.1–7.4.8 agent security suite (`task-3529` prior to 2-line User fixture fix): **138 passed, 2 skipped** (`test_phase744_postgres_retrieval_to_answer.py` skipped locally on SQLite; ran live and passed in CI `52988271315`).

---

## 4. CI Verification (`52988271315`)

All 5 required jobs completed successfully on `80a0a5c1566b869e5c9de0be1b5d2a1870f917bb`:

| Job | Status | Conclusion | Completed (UTC) |
| --- | --- | --- | --- |
| `Validate Docker Compose` | `completed` | `success` | `2026-12-31T15:12:17Z` |
| `Frontend (Typecheck & Build)` | `completed` | `success` | `2026-12-31T15:12:25Z` |
| `PostgreSQL Migrations & RLS Integration Tests` | `completed` | `success` | `2026-12-31T15:15:32Z` |
| `Backend (Lint, Migrations, Tests)` | `completed` | `success` | `2026-12-31T15:13:37Z` |
| `Browser E2E (Playwright)` | `completed` | `success` | `2026-12-31T15:13:36Z` |

---

## 5. Remaining Risks & External Limitations

- This milestone does **not** certify full production readiness.
- **Combined live PG16 `pgvector` + live Ollama/cloud LLM evaluation:** `BLOCKED` (local PostgreSQL is major version 19 without authorized creds; CI has no live Ollama/cloud LLM).
- **Local Docker Compose & Redis 7 runtime, cloud LLM evaluation, and staging/production DR drills (object storage, KMS, TLS, PITR):** `BLOCKED`.
- **Residual note:** Deterministic claim verification (Phase 4.1.2) catches exact-span, citation, numeric, guarantee, and negation violations, and does not claim general-purpose semantic NLI entailment.
