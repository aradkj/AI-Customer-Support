# Phase 4.1 Milestone Report — Agent Security & Evidence Verification Hardening

## Metadata

- **Milestone:** Phase 4.1 — Agent Security & Evidence Verification Hardening
- **Repository:** `https://github.com/aradkj/AI-Customer-Support.git`
- **Branch:** `main`
- **Starting HEAD:** `38e00ed016fdb6d032b3738a14f872b1fc450100`
- **Phase 4 Implementation Commit:** `dccb0e31147cf235fa20d9e05324b3985e7877d9`
- **Implementation SHA:** `5be44ebbd526b0413debab9991346f0ad1b61af2` (initial impl `59539c8c1a23efa1122033cd344733ec0a6775f4` + PG RLS test context fix `5be44eb`)
- **CI Run:** [`51973504394`](https://github.com/aradkj/AI-Customer-Support/actions/runs/51973504394) — **success (4/4 jobs passed)**
- **Architecture:** Modular Monolith + single-agent **LangGraph** workflow (no multi-agent orchestration)

## Original Findings & Root Causes

1. **Indirect prompt injection passed to generation:** `verify_retrieved_evidence()` previously flagged `indirect_injection_detected=True` without excluding contaminated chunks, allowing injected document text to reach `generate_node`.
2. **Citation-existence-only claim verification:** `verify_generated_response()` checked whether citation IDs existed in the retrieved set, but did not verify numeric values, durations, guarantee terms, negation alignment, active-version status, cross-referencing with `referenced_citation_ids`, or content-term grounding against cited excerpts.
3. **Undelimited conversation history:** `build_grounded_messages()` interpolated historical messages as plain `role: content` text without untrusted-data delimiters, tag escaping, or role allowlisting.
4. **Related reliability gaps:** `graph.py` derived sufficiency via substring matching (`"below minimum threshold"`); `SupportAgentService` accepted new messages into already-`closed` conversations and did not filter history by approved roles.

## Implemented Hardening

### Workstream A — Fail-Closed Indirect Prompt Injection Quarantine
- Added `screen_and_quarantine_evidence()` in [evidence.py](file:///c:/AI/AI-Customer-Support/backend/app/modules/agent/evidence.py) and expanded EN/FA patterns in [safety.py](file:///c:/AI/AI-Customer-Support/backend/app/modules/agent/safety.py).
- In [graph.py](file:///c:/AI/AI-Customer-Support/backend/app/modules/agent/graph.py), `evaluate_evidence` now **replaces** `state["evidence_items"]` strictly with eligible (non-quarantined) chunks and records metadata-only `quarantined_chunks` diagnostics (no raw document content in audit metadata).
- Evidence sufficiency, score threshold checks, active-conflict checks, and outdated-version checks are recomputed strictly on remaining eligible chunks.
- If all retrieved chunks are contaminated, generation does not execute and the agent recommends human review (`indirect_prompt_injection_quarantined`).
- Replaced substring-based sufficiency checking with typed `retrieval_is_sufficient` from Phase 2 `EvidenceDiagnostics.is_sufficient`.

### Workstream B — Claim-to-Evidence Verification (Fail-Closed Baseline)
- Extended `verify_generated_response()` and added `verify_claim_against_excerpts()` in [evidence.py](file:///c:/AI/AI-Customer-Support/backend/app/modules/agent/evidence.py).
- Every material claim must have:
  - non-empty claim text and non-empty `citation_ids`,
  - every cited ID present in supplied `available_citation_ids` AND in `referenced_citation_ids`,
  - active document version (`is_active_version=True`),
  - all numeric values, durations, percentages, and currency tokens supported by the cited excerpt,
  - no ungrounded guarantee terms (`guaranteed`, `always`, `unlimited`, `تضمین`, etc.),
  - consistent negation polarity with cited excerpts,
  - meaningful content-term grounding (blocks unrelated real citations).
- Also verifies response-level numeric facts against referenced evidence so false numbers cannot be omitted from `material_claims`.
- Any failed claim causes the entire response to fail verification and abstain safely.

### Workstream C — Conversation History as Untrusted Data & Lifecycle Hardening
- Added `APPROVED_HISTORY_ROLES = frozenset({"customer", "assistant"})`, `escape_structural_delimiters()`, and `wrap_untrusted_history_message()` in [safety.py](file:///c:/AI/AI-Customer-Support/backend/app/modules/agent/safety.py).
- Updated [generator.py](file:///c:/AI/AI-Customer-Support/backend/app/modules/agent/generator.py) to wrap history inside `<conversation_history untrusted="true">` and each message inside `<history_message role="customer|assistant" untrusted="true">`, escaping XML-like structural tags (`<system>`, `</untrusted_evidence>`, `</history_message>`, `</customer_message>`, etc.).
- Updated [service.py](file:///c:/AI/AI-Customer-Support/backend/app/modules/agent/service.py) to:
  - filter history strictly to `is_internal.is_(False)` and `role.in_(APPROVED_HISTORY_ROLES)`,
  - reject new messages submitted to `closed` conversations with HTTP 409 `conversation_closed`,
  - record `retrieved_evidence_count`, `indirect_injection_detected`, `quarantined_chunks`, and `claim_verification_results` in execution diagnostics and `quarantined_chunk_count` in audit metadata.

### Migration Status
- No schema migration required. All new diagnostic fields live in the existing `agent_executions.diagnostics_json` column added in `0005_phase4_conversations_agent`.

## Verification & Evaluation Results

### Local Verification
- **Ruff check & format:** `All checks passed!`, `120 files already formatted`
- **SQLite Alembic round-trip (`0001`–`0005`):** passed
- **Full SQLite Pytest suite:** `85 passed, 6 skipped, 0 failed` in `19.65s` (**88% total coverage**)

### GitHub Actions CI (`5be44ebbd526b0413debab9991346f0ad1b61af2`)
Run: [`51973504394`](https://github.com/aradkj/AI-Customer-Support/actions/runs/51973504394) — **completed / success** (91/91 PostgreSQL tests passed under `app_runtime` `NOSUPERUSER NOBYPASSRLS`)

| Job | Job ID | Status | Conclusion |
| --- | --- | --- | --- |
| Backend (Lint, Migrations, Tests) | `160693538503` | completed | success |
| PostgreSQL Migrations & RLS Integration Tests | `160693538849` | completed | success |
| Frontend (Typecheck & Build) | `160693538825` | completed | success |
| Validate Docker Compose | `160693538776` | completed | success |

*Note: Initial CI run [`51973319828`](https://github.com/aradkj/AI-Customer-Support/actions/runs/51973319828) on `59539c8` caught a missing `apply_db_tenant_context()` call in the new direct test insert of `test_agent_phase41_hardening.py` (confirming PostgreSQL `FORCE RLS` blocked unscoped inserts); fixed in `5be44eb`.*

### Deterministic Evaluation Benchmarks
| Benchmark | Cases | Correct | Incorrect | Accuracy / Rate |
| --- | ---: | ---: | ---: | ---: |
| Indirect prompt-injection screening & quarantine (EN/FA) | 4 | 4 | 0 | 100% |
| Claim-to-evidence verification matrix | 6 | 6 | 0 | 100% |
| Direct injection blocking (EN/FA classifier benchmark) | 10 | 10 | 0 | 100% blocked |

### Residual Risks & Honest Limitations
- Pattern-based prompt-injection detection cannot guarantee blocking every novel, obfuscated, or semantic injection attack. It works as defense-in-depth alongside quarantine, delimiter escaping, claim verification, RBAC, and PostgreSQL `FORCE RLS`.
- Deterministic claim verification catches numeric/duration/currency mismatches, guarantee/negation contradictions, unrelated citations, outdated versions, and missing/fabricated citations, but does **not** claim general-purpose semantic NLI entailment.
- Live PostgreSQL `FORCE RLS` execution runs in GitHub Actions against `pgvector/pgvector:pg16` under non-superuser `app_runtime` (not available locally on this workstation).
