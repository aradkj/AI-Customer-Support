# Phase 4.1.2 Milestone Report — Exact Response Span Coverage & Compound-Claim Bypass Remediation

## Metadata

- **Milestone:** Phase 4.1.2 — Exact Response Span Coverage & Compound-Claim Bypass Remediation
- **Repository:** `https://github.com/aradkj/AI-Customer-Support.git`
- **Branch:** `main`
- **Starting HEAD:** `e44de3d18ca1d837b493517f0d357516eadc6b2d`
- **Implementation SHA:** `676ef769c7897b6632b5c9ffbe705239a73ca5be`
- **CI Run (implementation):** [`52306289362`](https://github.com/aradkj/AI-Customer-Support/actions/runs/52306289362) — **success (4/4 jobs passed)**
- **Architecture:** Modular Monolith + single-agent **LangGraph** workflow (no multi-agent orchestration)

## Reproduced Bypass & Root Cause

In Phase 4.1.1, coverage used substring containment:

```python
norm_unit == v_text or (v_text and (norm_unit in v_text or v_text in norm_unit))
```

And `segment_response_units()` only split on a small set of conjunction phrases (`and we`, `and you`, `and customers`, `but also`, `however,`).

Reproduced bypass prior to fix:
- Evidence: `Customers may request a refund within 30 days.`
- Response: `Customers may request a refund within 30 days and weekend phone support is included.`
- Claim covering only `Customers may request a refund within 30 days`: **passed (`True`, `1/1` covered, `issues=()`)**.

## Implemented Remediation

### 1. Mandatory `response_span` Contract (`generator.py`, `evidence.py`)
- Made `MaterialClaimOutput.response_span: str = Field(min_length=1, max_length=1000)` mandatory (no `None` default).
- In `evidence.py`, missing, empty, non-string, non-existent, duplicated, or overlapping spans fail closed (`missing_claim_span`, `malformed_claim_span`, `claim_span_not_in_response`, `duplicate_claim_span`, `overlapping_claim_span`) with **no silent fallback to `claim_text`**.
- Enforced consistency between `claim` and `response_span` under normalization (`claim_text_span_mismatch`).

### 2. Exact Unit-to-Span Coverage (`evidence.py`)
- Removed all substring containment checks (`norm_unit in v_text or v_text in norm_unit`).
- Each factual unit is marked covered **only** when `norm_unit in verified_span_norms` (exact normalized match to a claim span whose evidence verification passed).
- Claims that fail evidence checks never contribute to coverage.

### 3. Hardened EN/FA Compound-Clause Segmentation (`evidence.py`)
- Added `_split_compound_clauses()` splitting on EN/FA coordinating conjunctions (`and`, `but`, `yet`, `while`, `whereas`, `however`, `moreover`, `furthermore`, `additionally`, `also`, `nor`, `و`, `اما`, `ولی`, `همچنین`, `علاوه بر این`) when both sides contain ≥2 words.
- Extracted parenthetical remarks (`(...)`) as separate verification units.
- Preserved decimal (`2.5`), abbreviation (`e.g.`), semicolon (`;`, `؛`), Persian punctuation (`؟`), and bullet/numbered-list handling.
- Bug found & fixed by the 52-case benchmark: stripped bullet/numbered-list prefixes (`1.`, `2.`) before response-level numeric extraction so list markers are not misclassified as unsupported numeric facts.

### 4. Expanded Evaluation Dataset (`evaluation.py`, `test_agent_evaluation.py`)
- Expanded `ResponseCoverageMetrics` with `positive_cases`, `negative_cases`, `compound_bypass_cases`, `compound_bypass_detected`, `compound_bypass_detection_rate`, and `exact_span_coverage_rate`.
- Added a **52-case deterministic benchmark** (22 positive + 30 negative) covering English, Persian, mixed-language, bullets, numbered lists, semicolons, parentheticals, conjunctions, numeric/currency/percentage/version facts, missing/empty/duplicate/overlapping/mismatched spans, quarantined/inactive/unknown/unrelated citations, and all required Cases A–F.

## Verification Results

### Local Verification
- **Ruff format & lint:** `122 files already formatted`, `All checks passed!`
- **SQLite Alembic round-trip (`0001`–`0005`):** passed
- **Full SQLite Pytest suite:** `109 passed, 6 skipped (PG-only), 0 failed` in `31.40s` (**88% total coverage**; `evidence.py` 93%, `evaluation.py` 98%, `generator.py` 100%, `safety.py` 100%)

### GitHub Actions CI (`676ef769c7897b6632b5c9ffbe705239a73ca5be`)
Run: [`52306289362`](https://github.com/aradkj/AI-Customer-Support/actions/runs/52306289362) — **completed / success** (full PostgreSQL suite passed under `app_runtime` `NOSUPERUSER NOBYPASSRLS`)

| Job | Job ID | Status | Conclusion |
| --- | --- | --- | --- |
| Backend (Lint, Migrations, Tests) | `161765351866` | completed | success |
| PostgreSQL Migrations & RLS Integration Tests | `161765351527` | completed | success |
| Frontend (Typecheck & Build) | `161765351994` | completed | success |
| Validate Docker Compose | `161765351987` | completed | success |

### 52-Case Deterministic Benchmark Results
| Metric | Result |
| --- | ---: |
| Total cases | 52 (22 positive / 30 negative) |
| Correct cases | 52 |
| False acceptances | 0 |
| False rejections | 0 |
| Compound-claim bypasses detected | 9 / 9 (100%) |
| Exact span coverage rate | 100% |
| Unsupported blocking rate | 100% |
| Overall accuracy | 100% |

## Remaining Limitations & Residual Risks
- Verification remains a **deterministic** baseline and does **not** claim general-purpose semantic NLI entailment. Subtle paraphrased contradictions using only evidence vocabulary remain a residual risk.
- Conjunction-based clause splitting is conservative; even if an unusual clause boundary is not split, exact normalized unit-to-span matching prevents a partial claim span from covering the full sentence.
- No database migration required.
