# Phase 7.2.5.1 Engineering Report — Canonical Manifest Synchronization, Bidirectional Schema Integrity & Exact Catalog Verification

## Metadata
- **Repository:** `https://github.com/aradkj/AI-Customer-Support.git` (`main`)
- **Starting HEAD:** `4a7196464c84c89710d59307e2db79d4bb6059e5` (descendant of `d479f9ded0729d5b4e0d505e328b661bf1430edc`)
- **Implementation Commit:** `b986cc1c9f26a93f7b1f2d52fc6d3083e1998fac`
- **Verified CI Run (`b986cc1`):** [`52759682462`](https://github.com/aradkj/AI-Customer-Support/actions/runs/52759682462) — **`completed / success` (5/5 jobs)**
  - `163296955247` | `Backend (Lint, Migrations, Tests)` | `success`
  - `163296955161` | `PostgreSQL Migrations & RLS Integration Tests` | ran positive drill + 5 safety checks + 14 RLS + 10 schema + 9 bidirectional tampering drills (**38 negative checks**); run conclusion `success`
  - `163296955259` | `Frontend (Typecheck & Build)` | `success`
  - `163296954875` | `Validate Docker Compose` | `success`
  - `163296955348` | `Browser E2E (Playwright)` | `success`
- **Architecture:** Modular Monolith + single-agent LangGraph workflow (preserved).

---

## 1. Bidirectional Verification Coverage (`PASS`)
Upgraded [verify_pg_backup_restore.ps1](file:///c:/AI/AI-Customer-Support/scripts/verify_pg_backup_restore.ps1) so **every single catalog category** compares Expected → Actual **and** Actual → Expected:

| Catalog Category | Bidirectional Checks Verified |
| --- | --- |
| `pg_major_version` & `alembic_version` | Exact match + pre-/post-`pg_dump` drift guard |
| `required_extensions` | Exact `extname` presence (patch `extversion` intentionally ignored for minor patch compatibility) |
| `tenant_tables` (RLS inventory) | Exact `pg_class` inventory where `relrowsecurity OR relforcerowsecurity`; rejects missing AND unexpected RLS tables; verifies exact `rls_enabled` / `rls_forced` flags |
| `columns` | Exact count, exact position order, exact `name`, exact `format_type()`, exact `not_null` |
| `primary_key` | Exact count (`1` or `0`), exact `name`, exact ordered `columns` |
| `foreign_keys` | Exact count, exact `name`, exact ordered `columns`, exact **`ref_schema`**, exact `ref_table`, exact ordered `ref_columns`, exact `ON DELETE` & `ON UPDATE` |
| `unique_constraints` | Exact count, exact `name`, exact ordered `columns` |
| `indexes` | Exact count, exact `name`, exact `is_unique`, exact `is_primary`, exact `predicate`, exact whitespace-normalized `indexdef` (catches key order, `INCLUDE` columns, predicates, unexpected indexes) |
| `policies` | Exact `policy_count`, exact `policyname`, `permissive`, `cmd`, `roles`, `using_required`, `with_check_required`, exact whitespace-normalized `qual` & `with_check` (**zero parenthesis stripping**) |
| `row_count_tables` | Representative 8-table count comparison (`-StrictRowCounts`) |

### Deliberately Excluded Catalog Categories
- Extension patch versions (`extversion`): recorded for auditability in the manifest; ignored during equality checks so minor PostgreSQL patch releases do not break verification.
- `CHECK` constraints and column `DEFAULT` / `IDENTITY` metadata: outside the current `phase7.2.5-pg16-v1` extractor scope.

## 2. Adversarial Tampering Drills — 38 Negative Checks (`PASS`)
All executed directly via real `pwsh` against `pgvector/pgvector:pg16` + matching `postgresql-client-16` in CI run [`52759682462`](https://github.com/aradkj/AI-Customer-Support/actions/runs/52759682462):
- **5 Safety checks:** invalid `VerifyDbName`, source/target DB collision, existing verification DB preserved, missing `PGDATABASE`, corrupt archive rejected.
- **14 RLS policy drills:** `using_true`, `using_double_true`, `using_true_or`, `using_or_true`, `check_true_or`, `bool_grouping`, `altered_pred`, `wrong_guc`, `wrong_role`, `wrong_cmd`, `missing_pol`, `extra_policy`, `restrictive_swap`, `missing_check`.
- **10 Schema drills:** `missing_col`, `wrong_col_type`, `col_nullable`, `missing_pk`, `missing_fk`, `fk_action`, `missing_uq`, `missing_idx`, `idx_col_order`, `idx_predicate`.
- **9 New bidirectional drills:** `extra_col`, `pk_rename`, `fk_ref_schema`, `extra_fk`, `extra_uq`, `uq_col_order`, `extra_idx`, `idx_include`, `extra_rls_table`.

Each tamper drill verifies tampering SQL setup succeeded, fails CI if setup fails, asserts the verifier rejects the tampered DB, and asserts zero leaked verification DBs.

## 3. Committed Canonical Manifest Status (`PARTIAL` — Environment Blocked)
- CI run `52756635232` generated and uploaded artifact `expected-rls-catalog-pg16` (ID `18242872559`, 7,373 bytes) from a clean migrated PostgreSQL 16 database, and run `52759682462` re-verified reproducibility across two independently migrated clean PostgreSQL 16 databases (`support_platform_catalog_ref` vs `support_platform_test`).
- **Why not overwritten here:** This Windows workstation has no local PostgreSQL 16, no Docker daemon, and no `GITHUB_TOKEN`/`gh` CLI (`HAS_GH_TOKEN=False`); GitHub requires authentication to download workflow artifacts. Per contract, we never fabricate or approximate a PostgreSQL-native manifest.
- **Committed-manifest gate in CI:** `.github/workflows/ci.yml` now emits an explicit `::warning title=Committed Manifest Sync Required::...` while `docs/OPERATIONS/expected_rls_catalog.json` remains `phase7.2.4-v1`, and automatically enforces a **hard CI failure on any drift** the moment the artifact (`generated_from: "postgresql_system_catalogs"`) is committed!

---

## PASS / PARTIAL / BLOCKED Matrix

| Area | Status | Evidence |
| --- | --- | --- |
| Strict bidirectional schema & RLS verifier | **PASS** | Real `pwsh` PG 16 CI run `52759682462` |
| 38 real PostgreSQL negative/tampering drills | **PASS** | 5 safety + 14 RLS + 10 schema + 9 bidirectional in CI run `52759682462` |
| Cross-DB PostgreSQL-native manifest reproducibility | **PASS** | `support_platform_catalog_ref` vs `support_platform_test` in CI run `52759682462` |
| Committed-manifest drift gate wired in CI | **PASS** | Hard-fails once `generated_from == "postgresql_system_catalogs"` is committed |
| Committed `docs/OPERATIONS/expected_rls_catalog.json` sync | **PARTIAL** | Still Phase 7.2.4 snapshot; awaiting artifact download/commit on a PG 16 or authenticated `gh` host |
| Phase 7.2.4 Redis / InMemory / E2E / Frontend / Compose regressions | **PASS** | All passed in CI run `52759682462` |
| Live Ollama / cloud LLM semantic evaluation | **BLOCKED** | No live LLM provider configured |
| Full Docker Compose multi-service runtime stack | **BLOCKED** | Static `config -q` passes; no local Docker daemon |
| Staging / production DR drill (incl. object storage & KMS) | **BLOCKED** | No staging/production environment provisioned |
