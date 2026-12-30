# Backup, Restore & Disaster Recovery Runbook

## Scope
Covers PostgreSQL 16 (+ `pgvector`), uploaded document storage (`DOCUMENT_STORAGE_PATH`), and **encryption keys** (`WEBHOOK_ENCRYPTION_KEY` + `WEBHOOK_ENCRYPTION_PREVIOUS_KEYS`).

> [!IMPORTANT]
> A database backup **without** the corresponding `WEBHOOK_ENCRYPTION_KEY` / key ring is NOT a complete recovery strategy: encrypted `integration_instances.signing_secret_encrypted` envelopes cannot be decrypted after restore.

> [!IMPORTANT]
> Match `pg_dump` / `pg_restore` major version to the PostgreSQL server major version. On CI (`pgvector/pgvector:pg16`), using PostgreSQL 17 client tools emits `SET transaction_timeout = 0;` which PostgreSQL 16 rejects on restore. Always use `postgresql-client-16` for PostgreSQL 16 servers.

## Recommended Targets (Initial SLO Proposals)
- **RPO:** <= 15 minutes (continuous WAL archiving / managed PITR) or <= 24 hours (daily logical `pg_dump`).
- **RTO:** <= 60 minutes for full service restoration.
- **Retention:** 30 days daily snapshots, 12 months monthly snapshots (encrypted at rest, separate account/region).

## Canonical PostgreSQL-Native RLS & Schema Catalog
Canonical catalog manifests are extracted **exclusively from real migrated PostgreSQL system catalogs** (`pg_extension`, `pg_class`, `pg_namespace`, `pg_attribute`, `pg_type`, `pg_constraint`, `pg_index`, `pg_indexes`, `pg_policies`) using [generate_rls_catalog.py](file:///c:/AI/AI-Customer-Support/scripts/generate_rls_catalog.py):

```bash
# Regenerate after any Alembic migration change (requires real PostgreSQL 16 + pgvector):
python scripts/generate_rls_catalog.py \
  --database-url "$DATABASE_URL" \
  --output docs/OPERATIONS/expected_rls_catalog.json

# Verify a live PostgreSQL database matches the manifest (exits non-zero with unified diff):
python scripts/generate_rls_catalog.py \
  --database-url "$DATABASE_URL" \
  --verify docs/OPERATIONS/expected_rls_catalog.json
```

> [!NOTE]
> CI run [`52756635232`](https://github.com/aradkj/AI-Customer-Support/actions/runs/52756635232) extracts `/tmp/expected_rls_catalog_pg16.json` from a clean migrated `support_platform_catalog_ref` database, verifies it identically against the independently migrated `support_platform_test` database, and uploads it as artifact `expected-rls-catalog-pg16`. To update the committed [expected_rls_catalog.json](file:///c:/AI/AI-Customer-Support/docs/OPERATIONS/expected_rls_catalog.json) on a host with PostgreSQL 16 or `gh` CLI, download that artifact and review the diff before committing.

## Automated Drill (`scripts/verify_pg_backup_restore.ps1`)
Uses standard libpq environment variables (`PGHOST`, `PGPORT`, `PGUSER`, `PGDATABASE`, `PGPASSWORD`/`PGPASSFILE`) — never passes passwords on the command line or logs them.

```powershell
pwsh -NoProfile -File ./scripts/verify_pg_backup_restore.ps1 `
  -VerifyDbName support_platform_restore_verify_drill `
  -CatalogManifest ./docs/OPERATIONS/expected_rls_catalog.json `
  -BackupDir ./backups `
  -StrictRowCounts
```

### What the Drill Verifies
1. Captures source `alembic_version` before `pg_dump` and verifies zero drift after `pg_dump`.
2. Captures representative row counts across 8 tables. Exact equality (`-StrictRowCounts`) requires quiet source writes.
3. Creates a custom-format archive (`pg_dump --format=custom --no-owner --no-privileges`) and validates TOC via `pg_restore --list`.
4. Rejects non-PostgreSQL manifests (`generated_from != "postgresql_system_catalogs"`), invalid `VerifyDbName`, source/target DB collision, or pre-existing verification DBs.
5. Restores into an isolated verification DB and asserts:
   - PostgreSQL major version match and exact `alembic_version` equality;
   - required extensions (`vector`);
   - all 25 RLS-enabled tables exist with `relrowsecurity = true` and `relforcerowsecurity = true`;
   - complete column inventory (`name`, `format_type()` PostgreSQL data type & modifier, `not_null`);
   - primary keys (exact ordered columns);
   - foreign keys (`columns`, `ref_schema`, `ref_table`, `ref_columns`, `ON DELETE`, `ON UPDATE`);
   - unique constraints (`name`, ordered columns);
   - indexes (`name`, `is_unique`, `is_primary`, `predicate`, exact whitespace-normalized `indexdef`);
   - complete RLS policy inventory (`policy_count`, `policyname`, `permissive`, `cmd`, `roles`, exact whitespace-normalized `qual` and `with_check` — **never strips parentheses!**);
   - representative row-count comparison.
6. Drops **only** the verification DB created by this invocation in `finally`; reports cleanup failures visibly; retains the backup archive.

## Verification Status (Phase 7.2.5)
- **PostgreSQL 16 `pg_dump` / `pg_restore` + `pwsh` drill:** **PASS** — executed directly in GitHub Actions CI run [`52756635232`](https://github.com/aradkj/AI-Customer-Support/actions/runs/52756635232) (positive drill + 5 safety checks + **14 RLS policy tampering drills** + **10 schema tampering drills**).
- **SQLite logical backup/restore + `PRAGMA integrity_check` drill:** **PASS** (`test_phase7_sqlite_backup_and_restore_drill`).
- **Staging/Production full DR drill (incl. object storage & KMS secret restore):** **BLOCKED** (no staging/production environment provisioned).
