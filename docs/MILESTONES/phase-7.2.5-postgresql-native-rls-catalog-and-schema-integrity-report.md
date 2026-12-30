# Phase 7.2.5 Engineering Report — PostgreSQL-Native Canonical RLS Catalog, Semantic Policy Verification & Complete Schema Integrity

## Metadata
- **Repository:** `https://github.com/aradkj/AI-Customer-Support.git` (`main`)
- **Starting HEAD:** `93f3b5a626ead6f2893d779c1c7f5083b9e4c0b2` (prior CI run [`52548375934`](https://github.com/aradkj/AI-Customer-Support/actions/runs/52548375934): `completed / success`, 5/5)
- **Implementation Commit:** `7038d20ecc26a73dc64133327cb4d289527647d9`
- **Corrective CI Fix Commit:** `d479f9ded0729d5b4e0d505e328b661bf1430edc` — fixed exact unique constraint name `uq_organizations_slug` & surfaced tamper setup errors
- **Verified CI Run (`d479f9d`):** [`52756635232`](https://github.com/aradkj/AI-Customer-Support/actions/runs/52756635232) — **5/5 passed**
  - `163286649445` | `Backend (Lint, Migrations, Tests)` | `success`
  - `163286649345` | `PostgreSQL Migrations & RLS Integration Tests` | `success`
  - `163286649320` | `Frontend (Typecheck & Build)` | `success`
  - `163286648944` | `Validate Docker Compose` | `success`
  - `163286649565` | `Browser E2E (Playwright)` | `success`
- **Architecture:** Modular Monolith + single-agent LangGraph workflow (preserved).

---

## 1. PostgreSQL-Native Catalog Generator (`PASS`)
- Replaced the SQLite/regex/template-based generator in [generate_rls_catalog.py](file:///c:/AI/AI-Customer-Support/scripts/generate_rls_catalog.py) with a **100% PostgreSQL-native catalog extractor** (`schema_version = "phase7.2.5-pg16-v1"`).
- **Refuses non-PostgreSQL URLs fail-closed** (`RuntimeError`).
- Extracts directly from PostgreSQL system catalogs:
  - `pg_extension` (required extensions + versions),
  - `pg_class` + `pg_namespace` (dynamically discovers all RLS-enabled tables — zero migration regex scraping),
  - `pg_attribute` + `format_type(atttypid, atttypmod)` (exact PostgreSQL types, modifiers, nullability),
  - `pg_constraint` (primary keys in order, foreign keys w/ `ON DELETE` & `ON UPDATE`, unique constraints),
  - `pg_index` + `pg_get_expr(indpred, indrelid)` + `pg_get_indexdef(indexrelid)` (uniqueness, exact key order, predicates),
  - `pg_policies` (exact rendered `qual` and `with_check` — **zero hardcoded templates**).
- Verified in CI run `52756635232`: extracted from a clean migrated `support_platform_catalog_ref` database, verified identically via `--verify` against the independently migrated `support_platform_test` database, and uploaded as artifact `expected-rls-catalog-pg16`.

## 2. Semantically Safe Policy Expression Comparison (`PASS`)
- Removed the unsafe `Normalize-PgExpr` parenthesis-stripping helper from [verify_pg_backup_restore.ps1](file:///c:/AI/AI-Customer-Support/scripts/verify_pg_backup_restore.ps1).
- Replaced with `Normalize-PgWhitespace` (collapses only horizontal/vertical whitespace runs while preserving **every** parenthesis, cast, and Boolean grouping).
- Unit test verifies `normalize_ws_only("A OR (B AND C)") != normalize_ws_only("(A OR B) AND C")`.
- Script refuses any manifest where `generated_from != "postgresql_system_catalogs"` and verifies PostgreSQL major version equality (`expectedPgMajor == actualPgMajor`).

## 3. Complete Post-Restore Verification & 24 Real Adversarial Tampering Drills (`PASS`)
All checks executed directly in GitHub Actions CI run [`52756635232`](https://github.com/aradkj/AI-Customer-Support/actions/runs/52756635232) via real `pwsh` against `pgvector/pgvector:pg16` + matching `postgresql-client-16`:
- **Positive drill** (`-StrictRowCounts`, archive retained, isolated DB dropped): **PASS**
- **5 Safety negative checks** (invalid `VerifyDbName`, collision, existing DB preserved, missing `PGDATABASE`, corrupt archive): **PASS**
- **14 RLS policy tampering drills (all REJECTED — PASS):**
  1. `using_true`
  2. `using_double_true`
  3. `using_true_or`
  4. `using_or_true`
  5. `check_true_or`
  6. `bool_grouping`
  7. `altered_pred`
  8. `wrong_guc`
  9. `wrong_role`
  10. `wrong_cmd`
  11. `missing_pol`
  12. `extra_policy`
  13. `restrictive_swap`
  14. `missing_check`
- **10 Schema tampering drills (all REJECTED — PASS):**
  1. `missing_col` (`tickets.organization_id`)
  2. `wrong_col_type` (`organizations.name` → `varchar(100)`)
  3. `col_nullable` (`organizations.name` `DROP NOT NULL`)
  4. `missing_pk` (`ticket_counters_pkey`)
  5. `missing_fk` (`tickets_organization_id_fkey`)
  6. `fk_action` (`ON DELETE RESTRICT`)
  7. `missing_uq` (`uq_organizations_slug`)
  8. `missing_idx` (`ix_tickets_org_status_priority`)
  9. `idx_col_order` (`(status, organization_id, priority)`)
  10. `idx_predicate` (`WHERE status <> 'closed'`)

---

## PASS / PARTIAL / BLOCKED Matrix

| Area | Status | Evidence |
| --- | --- | --- |
| PostgreSQL-native catalog extractor | **PASS** | Real PG 16 extraction + cross-DB `--verify` + artifact upload in CI run `52756635232` |
| Committed `docs/OPERATIONS/expected_rls_catalog.json` | **PARTIAL** | Still Phase 7.2.4 snapshot because this Windows host lacks local PG 16 / `gh` CLI; replace from CI artifact `expected-rls-catalog-pg16` on a PG 16/`gh`-enabled host |
| Semantically safe paren-preserving comparison | **PASS** | Unit test + real PG 16 `bool_grouping` tamper drill rejected |
| Full schema + policy post-restore verification | **PASS** | Real `pwsh` PG 16 CI: positive + 5 safety + 14 RLS + 10 schema drills |
| Phase 7.2.4 Redis & InMemory regressions | **PASS** | Real `redis:7-alpine` & SQLite/PG suites passed in CI run `52756635232` |
| Live LLM evaluation execution/quality separation | **PASS** (deterministic) | Deterministic fake-provider tests |
| Live Ollama / cloud LLM semantic evaluation | **BLOCKED** | No live LLM provider configured |
| Full Docker Compose multi-service runtime stack | **BLOCKED** | Static `config -q` passes; no local Docker daemon |
| Staging / production DR drill (incl. object storage & KMS) | **BLOCKED** | No staging/production environment provisioned |

## Local Verification
- Ruff format & check: **PASS** (3 modified test files clean).
- Targeted local pytest (`test_phase72*`, `test_phase722*`, `test_phase723*`, `test_phase724*`, `test_phase7_sse*`): **`21 passed, 4 skipped`** (live Redis + live PG catalog tests executed in CI).
