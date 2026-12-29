# Backup, Restore & Disaster Recovery Runbook

## Scope
Covers PostgreSQL 16 (+ `pgvector`), uploaded document storage (`DOCUMENT_STORAGE_PATH`), and **encryption keys** (`WEBHOOK_ENCRYPTION_KEY` + `WEBHOOK_ENCRYPTION_PREVIOUS_KEYS`).

> [!IMPORTANT]
> A database backup **without** the corresponding `WEBHOOK_ENCRYPTION_KEY` / key ring is NOT a complete recovery strategy: encrypted `integration_instances.signing_secret_encrypted` envelopes cannot be decrypted after restore.

## Recommended Targets (Initial SLO Proposals)
- **RPO:** <= 15 minutes (continuous WAL archiving / managed PITR) or <= 24 hours (daily logical `pg_dump`).
- **RTO:** <= 60 minutes for full service restoration.
- **Retention:** 30 days daily snapshots, 12 months monthly snapshots (encrypted at rest, separate account/region).

## PostgreSQL Backup Procedure
```bash
pg_dump --format=custom --no-owner --no-privileges \
  --dbname="$DATABASE_URL" \
  --file="support-platform-$(date -u +%Y%m%dT%H%M%SZ).dump"
```
Also back up:
1. `DOCUMENT_STORAGE_PATH` (immutable versioned object/volume backup).
2. Secret-manager export / KMS backup of `SECRET_KEY`, `WEBHOOK_ENCRYPTION_KEY`, `WEBHOOK_ENCRYPTION_KEY_ID`, and `WEBHOOK_ENCRYPTION_PREVIOUS_KEYS`.

## PostgreSQL Restore Procedure
1. Provision a clean PostgreSQL 16 + `pgvector` database.
2. Restore schema & data as bootstrap identity:
   ```bash
   pg_restore --clean --if-exists --no-owner --no-privileges \
     --dbname="$DATABASE_URL" support-platform-<timestamp>.dump
   ```
3. Run `alembic upgrade head` (verifies migration compatibility).
4. Run `docs/OPERATIONS/webhook-worker-roles.sql` to reconcile least-privilege roles (`app_runtime`, `webhook_discovery_owner`, `webhook_worker`) and execute fail-closed catalog verification.
5. Restore KMS secrets (`SECRET_KEY`, `WEBHOOK_ENCRYPTION_KEY` + key ring) and `DOCUMENT_STORAGE_PATH`.
6. Start API and standalone worker (`python -m app.modules.integrations.worker`).
7. Verify `/api/v1/health`, `/api/v1/ready`, `/api/v1/metrics`, and one tenant-scoped webhook delivery.

## Verification Status
- **SQLite logical backup/restore + `PRAGMA integrity_check` drill:** Verified automatically in `test_phase7_sqlite_backup_and_restore_drill`.
- **PostgreSQL `pg_dump`/`pg_restore` drill:** **BLOCKED** in this Windows workstation (no local `pg_dump`/`pg_restore`/Docker); run the commands above against a staging PostgreSQL 16 + `pgvector` instance before production cutover.
