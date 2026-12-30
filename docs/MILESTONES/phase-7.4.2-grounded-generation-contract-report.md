# Phase 7.4.2 Engineering Report — Grounded Generation Contract, Exact Evidence-Span Reliability & Evaluation Harness Integrity

## Metadata
- **Repository:** `https://github.com/aradkj/AI-Customer-Support.git` (`main`)
- **Starting HEAD:** `46c62320847ddf0f82b1557342f2a8de2faf2ea0`
- **Implementation Commit:** `32002d02ca69ae614b89a2aa297758a8ba9666b0`
- **Verified CI Run (`32002d0`):** [`52775471270`](https://github.com/aradkj/AI-Customer-Support/actions/runs/52775471270) — **`completed / success` (5/5 jobs)**
  - `163350783983` | `Backend (Lint, Migrations, Tests)` | `completed | success`
  - `163350784166` | `PostgreSQL Migrations & RLS Integration Tests` | run conclusion `success`
  - `163350784030` | `Frontend (Typecheck & Build)` | `completed | success`
  - `163350784040` | `Validate Docker Compose` | `completed | success`
  - `163350784327` | `Browser E2E (Playwright)` | `completed | success`
- **Architecture:** Modular Monolith + single-agent LangGraph workflow (preserved; zero multi-agent orchestration).

---

## 1. Root-Cause Findings
Auditing [generator.py](file:///c:/AI/AI-Customer-Support/backend/app/modules/agent/generator.py) side by side with Phase 4.1.2's strict verifier in [evidence.py](file:///c:/AI/AI-Customer-Support/backend/app/modules/agent/evidence.py) identified **prompt ambiguity**, NOT a verifier defect:
1. `_SYSTEM_PROMPT` did not specify that `claim` must equal `response_span` verbatim (avoiding `claim_text_span_mismatch`).
2. `_SYSTEM_PROMPT` did not prohibit conversational lead-ins (`"Yes,"`, `"No,"`, `"Sure,"`) or compound conjunctions (`and`, `but`, `while`, `however`, `و`, `اما`), which `segment_response_units()` splits into atomic units.
3. `_SYSTEM_PROMPT` lacked a concrete JSON example showing exact `response_span` / `claim` / `citation_ids` / `referenced_citation_ids` alignment.

## 2. Generation Contract Changes & Verifier Preservation
- Updated **only** `_SYSTEM_PROMPT` in [generator.py](file:///c:/AI/AI-Customer-Support/backend/app/modules/agent/generator.py) to explicitly state the exact grounding contract and provide a concrete 1-line JSON example.
- **Zero lines** of Phase 4.1.2's exact-span verifier in `evidence.py` were weakened or changed.
- Strengthened grounded-generation assertions in [langgraph_live_eval.py](file:///c:/AI/AI-Customer-Support/backend/app/modules/agent/langgraph_live_eval.py) to require:
  - `provider_model_match`,
  - `verification_passed is True`,
  - `no_verification_issues`,
  - `citations_non_empty`,
  - `citations_eligible_only` (every citation in eligible retrieved evidence, zero quarantined).

## 3. Live Ollama Requalification (`phase7.4.1-langgraph-v1`, `controlled_fixture`)

| Trial | Model | Result | Latency (`generate`+`verify`) | `verification_passed` | Issues | Citations |
| --- | --- | --- | --- | --- | --- | --- |
| T1 (cold) | `qwen2.5:7b-instruct` | **`8/8` (`EXIT=0`)** | `14,762 ms` | `True` | `[]` | `cit-refund-30` |
| T2 (warm) | `qwen2.5:7b-instruct` | **`8/8` (`EXIT=0`)** | **`1,804 ms`** | `True` | `[]` | `cit-refund-30` |
| T3 (warm) | `qwen2.5:7b-instruct` | **`8/8` (`EXIT=0`)** | **`1,968 ms`** | `True` | `[]` | `cit-refund-30` |
| T1 (cold) | `qwen3.5:9b` | **`8/8` (`EXIT=0`)** | `54,943 ms` | `True` | `[]` | `cit-refund-30` |

### Out-of-Distribution Generalization Check (`qwen2.5:7b-instruct`)
- Prompted with an unrelated shipping-SLA document (`"Standard domestic shipping takes 5 business days after dispatch."`, `cit-ship-5`) — zero overlap with the refund prompt example.
- Result: `execution_status="completed"`, `evaluation_status="passed"`, `verification_passed=True`, `issues=[]`, `final_citation_ids=["cit-ship-5"]`, `latency_ms=22490.92`, exact response: `"Standard domestic shipping takes 5 business days after dispatch."`

### Model Comparison
- **`qwen2.5:7b-instruct`** passed **3/3** repeated trials + OOD check, cold load `14.8 s`, warm latency **`1.8–2.0 s`**.
- **`qwen3.5:9b`** passed **1/1** trial, cold load `54.9 s` (~3.7× slower than `qwen2.5:7b-instruct`).

## 4. Remaining Limitations & External `BLOCKED` Items
- Retrieval used `controlled_fixture` (`pgvector_live_retrieval=false`); live PostgreSQL 16 + `pgvector` hybrid RAG evaluation remains `BLOCKED` (local PG is `19`, no creds).
- Live Docker Compose full-stack build & runtime boot remains `BLOCKED` (no local Docker daemon).
- Live Redis 7 local verification remains `BLOCKED` (`127.0.0.1:6379` unreachable; verified on `redis:7-alpine` in CI).
- Cloud LLM evaluation & staging/production DR drill (WAL/PITR, object storage, KMS, TLS, alerting) remain `BLOCKED`.
- Overall production readiness is **NOT** claimed while external blockers remain.
