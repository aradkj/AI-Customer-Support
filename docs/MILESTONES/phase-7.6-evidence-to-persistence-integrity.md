# Phase 7.6 — Comprehensive Evidence-to-Persistence Integrity, Quarantine Identity & RAG Trust-Boundary Closure

- **Starting HEAD:** `4aee683d3ab9622eb7bf5957f1e1b03b0758476e`
- **Implementation Commit:** `99acc2392b259a7ab44dce21c104b5db1cfccd51` (`main`)
- **Verified CI Run (implementation):** [`53173084797`](https://github.com/aradkj/AI-Customer-Support/actions/runs/53173084797) — `completed / success` (**5/5 jobs passed**, `attempt=1`)
- **Architecture:** Modular Monolith + single-agent LangGraph workflow (unchanged; zero multi-agent orchestration)

---

## 1. Critical Gap Remediated (`backend/app/modules/agent/service.py`)

In Phase 7.5.9, `q_chunks` was populated only from `quarantined_chunks[].chunk_id`. A `citation_id`-only quarantine entry (valid `cit:<ver1>:<chunkX>`, no explicit `chunk_id`) left `q_chunks` empty, allowing a final citation referencing `cit:<ver2>:<chunkX>` (same quarantined chunk under a different version) to bypass the quarantine check.

Additionally, malformed or contradictory quarantine entries were silently dropped from `safe_quarantined` without failing closed on `ANSWERED`.

### Remediation — `_collect_quarantine_identities()`
Extracted `_collect_quarantine_identities(raw, *, field_present, max_items)` returning `(safe_entries, q_cids, q_chunks, q_errors)`:
1. Extracts **all** validated quarantine identities:
   - explicit `chunk_id`
   - embedded chunk UUID inside every valid canonical `citation_id` (`cit_str.split(":")[2]`)
   - canonical `citation_id` itself
2. When `citation_id` and `chunk_id` disagree, drops the contradictory entry from persisted diagnostics, emits `inconsistent_quarantine_citation_chunk`, **and retains both chunk UUIDs in `q_chunks`** so contradiction cannot weaken the boundary.
3. Deduplicates identical coherent quarantine entries deterministically.
4. Distinguishes absent key (`field_present=False`) and explicit empty `[]` (both valid empty) from explicit `None`/non-list (`malformed_quarantine_state`), non-dict entries (`malformed_quarantine_entry`), and invalid IDs (`invalid_quarantine_identifier`).
5. On `ANSWERED`, any `q_errors` **or** any match against `q_cids`/`q_chunks` atomically converts persisted state to `ABSTAINED`, `handoff_recommended=True`, `citations_json=[]`, localized EN/FA safe abstention text, synced `Conversation.status` and `AuditEvent`.

---

## 2. Data-Flow & Ownership Boundaries

`HybridRetrievalService` (PG16 `FORCE RLS`, `INDEXED`, `ACTIVE`, `current_version_id` by default, `content_checksum` dedup) → `retrieve_node()` (`organization_id == trusted_org_id`, unique `citation_id`) → `evaluate_evidence()` (indirect-injection quarantine, removes contaminated chunks before generation) → `generate_node()` (strict `StructuredAgentOutput`) → `verify_node()` (Phase 4.1.2 exact-span verification + canonical evidence/quarantine/reference validators) → `finalize_node()` (independent re-validation) → `SupportAgentService` (conversation org check, exact `verification_passed is True`, explicit `AgentOutcome` allowlist, all-or-nothing atomic citation integrity, `_collect_quarantine_identities()`, cross-field coherence, strict boolean validation, semantic reason-code allowlists, field-specific UUIDv4/`cit:<uuid4>:<uuid4>` contracts, single-transaction core persistence, separate ticket transaction with honest failure reporting).

Database FK ownership between `document_id`, `version_id`, and `chunk_id` is authoritatively enforced by `HybridRetrievalService`, `CitationService.resolve()`, and PostgreSQL `FORCE RLS` — never claimed from syntactic UUID checks alone.

---

## 3. Regression Tests & Verification

- Added `backend/tests/security/test_phase76_evidence_to_persistence_integrity.py` (10 tests):
  - `citation_id`-only quarantine blocks same chunk under a different version (`CIT_V2_C1`).
  - `chunk_id`-only quarantine blocks final citation omitting optional `chunk_id` (FA safe abstention).
  - `None`, `"corrupt"`, `["not-a-dict"]`, contradictory `citation_id`/`chunk_id`, and invalid IDs all fail closed on `ANSWERED`.
  - Deduplication and embedded chunk extraction verified directly.
  - Multiple quarantine records still permit unrelated eligible citations.
  - Ticket creation failure after quarantine-triggered abstention remains honest (`ticket_creation_status="failed"`).
- Updated 3 exact-list assertions in `test_phase753`, `test_phase756`, and `test_phase757` to expect the newly emitted `malformed_quarantine_state` / `invalid_quarantine_identifier` codes.
- Local verification:
  - `ruff check` & `ruff format --check`: passed across all 5 files (`All checks passed!`, `5 files already formatted`).
  - Full backend pytest suite (`backend\tests`): **17 PG/Redis-only tests skipped** (run live in CI); all other tests passed after updating the 3 exact-list assertions (re-verified **31/31 passed** across `test_phase76`, `test_phase753`, `test_phase756`, and `test_phase757`).

---

## 4. CI Verification (`53173084797`)

All 5 required jobs completed successfully on `99acc2392b259a7ab44dce21c104b5db1cfccd51`:

| Job | Status | Conclusion | Completed (UTC) |
| --- | --- | --- | --- |
| `Backend (Lint, Migrations, Tests)` | `completed` | `success` | `2027-01-01T17:27:58Z` |
| `Browser E2E (Playwright)` | `completed` | `success` | `2027-01-01T17:28:00Z` |
| `Validate Docker Compose` | `completed` | `success` | `2027-01-01T17:26:37Z` |
| `PostgreSQL Migrations & RLS Integration Tests` | `completed` | `success` | `2027-01-01T17:30:24Z` |
| `Frontend (Typecheck & Build)` | `completed` | `success` | `2027-01-01T17:26:46Z` |

---

## 5. Remaining External Limitations

- **CI PostgreSQL 16 integration:** PASS (`53173084797`, non-live chat wiring).
- **Controlled-fixture live Ollama evaluation:** Verified in Phase 7.4.3 (`qwen2.5:7b-instruct` 3/3 `8/8` + OOD; `qwen3.5:9b` 1/3 under 30s timeout).
- **Combined live PG16 `pgvector` + live Ollama/cloud LLM, local Docker/Redis 7 runtime, cloud LLM eval, and staging/production DR:** `BLOCKED`.
