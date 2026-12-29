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

## Canonical RLS & Schema Catalog
Expected extensions, tenant-owned tables (25 tables from migrations `0002`–`0008`), required tenant-scoping policy token (`current_setting('app.current_org_id'`), and representative row-count tables live in a single canonical manifest:
- [expected_rls_catalog.json](file:///c:/AI/AI-Customer-Support/docs/OPERATIONS/expected_rls_catalog.json)

## Automated Drill (`scripts/verify_pg_backup_restore.ps1`)
Uses standard libpq environment variables (`PGHOST`, `PGPORT`, `PGUSER`, `PGDATABASE`, `PGPASSWORD`/`PGPASSFILE`) — never passes passwords on the command line or logs them.

```powershell
pwsh -NoProfile -File ./scripts/verify_pg_backup_restore.ps1 `
  -VerifyDbName support_platform_restore_verify_drill `
  -BackupDir ./backups `
  -StrictRowCounts
```

### What the Drill Verifies
1. Captures source `alembic_version` before `pg_dump` and verifies zero drift after `pg_dump`.
2. Captures representative row counts across 8 tables (`organizations`, `organization_memberships`, `tickets`, `conversations`, `documents`, `integration_instances`, `webhook_deliveries`, `audit_events`). Exact equality (`-StrictRowCounts`) requires quiet source writes.
3. Creates a custom-format archive (`pg_dump --format=custom --no-owner --no-privileges`) and validates TOC via `pg_restore --list`.
4. Refuses invalid `VerifyDbName`, source/target DB collision, or pre-existing verification DBs.
5. Restores into an isolated verification DB and asserts:
   - exact `alembic_version` equality;
   - required extensions (`vector`);
   - all 25 tenant-owned tables exist with `relrowsecurity = true` and `relforcerowsecurity = true`;
   - tenant-scoping RLS policy referencing `current_setting('app.current_org_id', ...)` on every table;
   - **zero** unsafe permissive `USING (true)` / `WITH CHECK (true)` policies;
   - representative row-count comparison.
6. Drops **only** the verification DB created by this invocation in `finally`; retains the backup archive.

## Verification Status (Phase 7.2.3)
- **PostgreSQL 16 `pg_dump` / `pg_restore` + `pwsh` drill:** **PASS** — executed directly in GitHub Actions CI run [`52545113951`](https://github.com/aradkj/AI-Customer-Support/actions/runs/52545113951) (positive drill with `-StrictRowCounts` + 6 negative checks including invalid DB name, collision, existing DB preservation, missing `PGDATABASE`, corrupt archive, and tampered `USING (true)` policy detection).
- **SQLite logical backup/restore + `PRAGMA integrity_check` drill:** **PASS** (`test_phase7_sqlite_backup_and_restore_drill`).
- **Staging/Production full DR drill (incl. object storage & KMS secret restore):** **BLOCKED** (no staging/production environment provisioned).
