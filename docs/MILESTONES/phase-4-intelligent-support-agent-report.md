# Phase 4 Milestone Report — Intelligent Support Agent & Evidence-Grounded LangGraph Workflow

## Metadata

- **Milestone:** Phase 4 — Intelligent Support Agent & Evidence-Grounded LangGraph Workflow
- **Repository:** `https://github.com/aradkj/AI-Customer-Support.git`
- **Branch:** `main`
- **Starting HEAD:** `7ce6ee18531ace77fcf42198da22d1b8fe5aed19`
- **Implementation SHA:** `dccb0e31147cf235fa20d9e05324b3985e7877d9`
- **CI Run:** [`51971715709`](https://github.com/aradkj/AI-Customer-Support/actions/runs/51971715709) — **success (4/4 jobs passed)**
- **Architecture:** Modular Monolith + single-agent **LangGraph** workflow (no multi-agent orchestration)

## Summary of Changes

### 1. Core Types & Configuration
- `backend/app/core/types.py`: added `SupportIntent`, `RiskDecision`, `EvidenceOutcome`, `AgentOutcome`, `ConversationStatus`, and `MessageRole` enums.
- `backend/app/core/config.py`: added bounded agent execution settings (`agent_max_history_messages=10`, `agent_max_history_chars=6000`, `agent_max_excerpt_chars=1200`, `agent_max_graph_steps=20`).
- `backend/pyproject.toml`: added `langgraph>=0.2.0`.

### 2. Database Schema & Migration (`0005_phase4_conversations_agent`)
- `backend/app/modules/agent/models.py`: added `Conversation`, `ConversationMessage`, and `AgentExecution` with foreign keys, check constraints, and indexes.
- `backend/alembic/versions/0005_phase4_conversations_agent.py`: creates all 3 tables with PostgreSQL `FORCE ROW LEVEL SECURITY` scoped by `app.current_org_id`.
- Registered models in `backend/alembic/env.py` and `backend/tests/conftest.py`.
- Verified SQLite Alembic round-trip (`upgrade head` -> `downgrade base` -> `upgrade head`).

### 3. Single-Agent LangGraph Workflow (`backend/app/modules/agent/`)
- `state.py`: serializable `AgentState` and `EvidenceItemState` TypedDicts (no secrets, bounded excerpts).
- `safety.py`: deterministic EN/FA direct and indirect prompt-injection detector, false action-claim guard, and `<customer_message>` / `<untrusted_evidence>` delimiter wrappers.
- `classifier.py`: deterministic EN/FA language detection, priority-ordered intent classification (`SupportIntent` with heuristic rule-score confidence, not calibrated probability), ambiguity clarification prompts, and conservative `assess_risk()` (`RiskDecision`, `DataClassification`). Short-circuits detected prompt injections before intent keyword matching.
- `evidence.py`: `verify_retrieved_evidence()` (`sufficient`, `insufficient`, `contradictory`, `outdated`, `verification_failed`, indirect injection detection) and `verify_generated_response()` (blocks fabricated citations, unsupported claims, and false action claims).
- `generator.py`: `StructuredAgentOutput` Pydantic schema, grounded prompt builder, strict JSON parser, and `ModelRouterService` invocation (preserving Phase 3 privacy and data-transfer policy enforcement).
- `graph.py`: modular `StateGraph` (`normalize -> classify_intent -> risk_assessment -> [refuse | handoff | clarify | retrieve] -> evaluate_evidence -> [abstain | generate] -> verify -> [finalize | verification_abstain] -> END`) capturing trusted `org_id` from authenticated application context.
- `schemas.py`, `service.py`, `router.py`: typed API endpoints (`/api/v1/organizations/{org_id}/conversations`, `.../{id}/messages`, `.../{id}/executions`), bounded customer-visible history (`is_internal=False`), RLS context re-application across commits, `recursion_limit=agent_max_graph_steps`, handoff flagging on `Conversation`, and `agent.execution_completed` audit events.
- `evaluation.py`: reproducible EN/FA classifier & risk evaluation harness (`AgentEvalCase`, `AgentEvalMetrics`).

### 4. Tests Added
- `backend/tests/unit/test_agent_classifier_and_safety.py`
- `backend/tests/integration/test_agent_workflow_api.py`
- `backend/tests/integration/test_agent_evaluation.py`
- `backend/tests/security/test_agent_tenant_isolation.py`
- `backend/tests/security/test_postgres_agent_rls.py` (executes on live `pgvector/pgvector:pg16` under non-superuser `app_runtime` in CI)

## Verification Results
### Local Verification
- **Ruff format & lint:** passed (`All checks passed!`)
- **SQLite Alembic round-trip (`0001`–`0005`):** passed
- **Pytest (SQLite):** full suite ran (`79 passed, 6 skipped, 1 failed` due to intent tie-breaking + injection keyword match), fixed in `classifier.py`, and all 7 Phase 4 agent tests passed (`7 passed in 4.15s`).
- **Total backend coverage (pre-fix full run):** `87%`

### GitHub Actions CI (`dccb0e31147cf235fa20d9e05324b3985e7877d9`)
Run: [`51971715709`](https://github.com/aradkj/AI-Customer-Support/actions/runs/51971715709) — **completed / success**

| Job | Job ID | Status | Conclusion |
| --- | --- | --- | --- |
| Backend (Lint, Migrations, Tests) | `160687926878` | completed | success |
| PostgreSQL Migrations & RLS Integration Tests | `160687926799` | completed | success |
| Frontend (Typecheck & Build) | `160687926861` | completed | success |
| Validate Docker Compose | `160687926500` | completed | success |

## Known Limitations
- Full ticketing lifecycle, escalation queues, and operator workflows belong to Phase 5.
- Full admin/operator UI and customer chat widget belong to Phase 6.
- Intent classification and risk assessment use deterministic multilingual rules as the guaranteed baseline and CI path; confidence values are heuristic scores, not calibrated probabilities.
- Local environment lacks Docker, PostgreSQL, Redis, and `gh` CLI; PostgreSQL `FORCE RLS` verification for `0005_phase4_conversations_agent` runs in GitHub Actions against `pgvector/pgvector:pg16` as `app_runtime`.
