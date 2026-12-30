# Phase 7.4.3 — Evaluation Status Integrity, Grounded-Generation Regression Coverage & Model Reliability Qualification

- **Starting HEAD:** `fae2769ec2023bed3eaf539084ae800b78dc5105`
- **Implementation Commit:** `d4645664da499282e22f9ba1a8b72d5536538018` (`main`)
- **CI Run:** [`52778643406`](https://github.com/aradkj/AI-Customer-Support/actions/runs/52778643406) — `completed / success` (**5/5 jobs passed**, `attempt=1`)
- **Architecture:** Modular Monolith + single-agent LangGraph workflow (unchanged; zero weakening of Phase 4.1.2 exact-span verification)

---

## 1. Evaluator Status Integrity Fix

In `backend/app/modules/agent/langgraph_live_eval.py`, the previous status calculation allowed `execution_status == "partial"` with `failed_count == 0` to report `evaluation_status == "passed"`.

This milestone extracts two pure, directly tested helpers:
- `compute_eval_statuses(*, exec_errors, failed_count, case_count)`
- `exit_code_for_langgraph_report(report)`

Enforced status and exit-code contract:

| Scenario | `execution_status` | `evaluation_status` | Exit Code |
| --- | --- | --- | --- |
| All executed & all quality checks passed | `completed` | `passed` | `0` |
| All executed & ≥1 quality failure | `completed` | `failed` | `4` |
| Partial execution & 0 quality failures | `partial` | `inconclusive` (never `passed`) | `3` |
| Partial execution & ≥1 quality failure | `partial` | `failed` (failure details preserved) | `3` |
| All cases raised execution errors / zero cases | `failed` | `not_evaluated` | `1` |
| Provider/model unavailable or disabled | `blocked_no_live_provider` | `not_evaluated` | `2` |

---

## 2. Deterministic Regression Coverage

Added `backend/tests/security/test_phase743_evaluator_and_contract_integrity.py` covering:
- **Evaluator status & exit-code matrix (Cases A–F + zero-case edge)** including end-to-end `run_langgraph_evaluation()` tests for partial execution without quality failure, partial execution with quality failure (preserving failure details), blocked provider CLI exit code `2`, and grounded generation requiring `verification_passed is True`.
- **Real `parse_structured_output()` and `verify_generated_response()` contract tests:** valid JSON exact-span pass, invalid JSON, missing required fields (`response_text`, `response_span`), wrong field types, `claim != response_span`, absent `response_span`, unsupported factual unit, missing/unknown/quarantined citations, multiple exact non-overlapping spans, Persian Unicode & punctuation, leading unaccounted factual clause, and empty `material_claims` with a factual response.

Local verification:
- `ruff check` and `ruff format --check`: passed (`All checks passed!`, `2 files already formatted`).
- Targeted pytest across Phase 7.4.3, 7.4.1, 4.1, 4.1.1, and 4.1.2 suites: **53/53 passed**.

---

## 3. Live Local Ollama Qualification (Controlled Retrieval Fixtures)

Executed against local Ollama (`http://127.0.0.1:11434`, `0.40.26`) using the real `build_support_agent_graph()`, `ModelRouterService`, `assess_evidence()`, and `verify_generated_response()`. Retrieval used `controlled_fixture` (**NOT** live PostgreSQL 16 `pgvector`).

### `qwen2.5:7b-instruct` (3/3 repeated trials + OOD check)

| Run | Exit | `execution_status` | `evaluation_status` | Score | Grounded Latency | Verification | Issues |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Trial 1 (cold) | `0` | `completed` | `passed` | `8/8` | `9,332.62 ms` | `True` | none |
| Trial 2 (warm) | `0` | `completed` | `passed` | `8/8` | `2,000.73 ms` | `True` | none |
| Trial 3 (warm) | `0` | `completed` | `passed` | `8/8` | `1,905.51 ms` | `True` | none |
| OOD (`shipping-sla`) | `0` | `completed` | `passed` | `1/1` | `1,689.91 ms` | `True` | none (`cit-ship-5`) |

- Cold/warm grounded excerpt: `"Customers may request a full refund within 30 days of purchase."`
- OOD excerpt: `"Standard shipping takes 5 business days."` (`final_citation_ids=['cit-ship-5']`)
- **Qualification:** Strong repeated reliability (**3/3 `8/8`** + **1/1 OOD**) with ~1.9–2.0s warm latency.

### `qwen3.5:9b` (3 repeated trials, default 30s timeout)

| Run | Exit | `execution_status` | `evaluation_status` | Score | Grounded Latency | Verification | Issues |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Trial 1 | `4` | `completed` | `failed` | `7/8` | `30,074.50 ms` | `False` | `provider_timeout` |
| Trial 2 | `4` | `completed` | `failed` | `7/8` | `30,087.08 ms` | `False` | `provider_timeout` |
| Trial 3 | `0` | `completed` | `passed` | `8/8` | `27,520.56 ms` | `True` | none |

- On timeout (Trials 1 & 2), the agent **failed closed** with `outcome=abstained`, `excerpt="I could not verify a reliable answer right now. I have flagged this request for human support review."`.
- **Qualification:** **1/3 `8/8`** under the default 30-second provider timeout on this hardware. Do **not** deploy `qwen3.5:9b` with a 30s timeout without sizing hardware or explicitly validating higher timeout budgets; `qwen2.5:7b-instruct` is the reliable local baseline.

---

## 4. CI Verification (`52778643406`)

All 5 required jobs completed successfully on `d4645664da499282e22f9ba1a8b72d5536538018`:

| Job | Status | Conclusion | Completed (UTC) |
| --- | --- | --- | --- |
| `Browser E2E (Playwright)` | `completed` | `success` | `2026-12-30T15:16:56Z` |
| `Validate Docker Compose` | `completed` | `success` | `2026-12-30T15:16:13Z` |
| `Frontend (Typecheck & Build)` | `completed` | `success` | `2026-12-30T15:16:16Z` |
| `PostgreSQL Migrations & RLS Integration Tests` | `completed` | `success` | `2026-12-30T15:20:09Z` |
| `Backend (Lint, Migrations, Tests)` | `completed` | `success` | `2026-12-30T15:17:33Z` |

---

## 5. Honest Remaining Blockers

- Live PostgreSQL 16 + `pgvector` end-to-end RAG evaluation remains **`BLOCKED`** locally (local PostgreSQL is major version 19 without authorized credentials; PG 16 is CI-verified only).
- Live Docker Compose multi-service runtime boot remains **`BLOCKED`** locally (`docker` CLI/daemon unavailable).
- Local Redis 7 runtime remains **`BLOCKED`** (`127.0.0.1:6379` unreachable; verified in CI on `redis:7-alpine`).
- Cloud LLM provider evaluation and staging/production DR drills (object storage, KMS, TLS, PITR) remain **`BLOCKED`**.
