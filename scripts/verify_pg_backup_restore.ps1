<#
.SYNOPSIS
    Secure PostgreSQL custom-format backup & isolated restore verification drill (Phase 7.2.2).
.DESCRIPTION
    Requires pg_dump, pg_restore, and psql on PATH.
    Uses standard libpq environment variables (PGHOST, PGPORT, PGUSER, PGDATABASE,
    PGPASSWORD or PGPASSFILE) — NEVER passes passwords on the command line or logs them.
    Verifies exact Alembic revision equality AND ENABLE + FORCE RLS + policy presence across
    ALL 25 tenant-owned tables created in migrations 0002-0008.
#>
param(
    [string]$VerifyDbName = "support_platform_restore_verify",
    [string]$BackupDir = "./backups"
)

$ErrorActionPreference = "Stop"

# Strict safe identifier validation (prevents SQL injection & protects production DB names).
if ($VerifyDbName -notmatch '^support_platform_restore_verify([a-z0-9_]{0,24})$') {
    throw "VerifyDbName must match '^support_platform_restore_verify([a-z0-9_]{0,24})$'."
}
if (-not $env:PGDATABASE) {
    throw "Set PGDATABASE (and PGHOST, PGPORT, PGUSER, PGPASSFILE/PGPASSWORD) in environment."
}
if ($env:PGDATABASE -eq $VerifyDbName) {
    throw "Refusing to use source PGDATABASE as VerifyDbName."
}

New-Item -ItemType Directory -Force -Path $BackupDir | Out-Null
$timestamp = (Get-Date).ToUniversalTime().ToString("yyyyMMddTHHmmssfffZ")
$dumpFile = Join-Path $BackupDir "support-platform-$timestamp-$PID.dump"
$createdVerifyDb = $false

Write-Host "1. Capturing source Alembic revision"
$srcRev = (psql --dbname="$env:PGDATABASE" -v ON_ERROR_STOP=1 -tAc "SELECT version_num FROM public.alembic_version LIMIT 1").Trim()
if ($LASTEXITCODE -ne 0 -or -not $srcRev) {
    throw "Failed to read source alembic_version revision."
}

Write-Host "2. Creating custom-format backup -> $dumpFile"
pg_dump --format=custom --no-owner --no-privileges --file="$dumpFile"
if ($LASTEXITCODE -ne 0) { throw "pg_dump failed with exit code $LASTEXITCODE" }
if (-not (Test-Path $dumpFile) -or (Get-Item $dumpFile).Length -le 0) {
    throw "Backup file missing or empty: $dumpFile"
}

Write-Host "3. Verifying backup archive TOC via pg_restore --list"
pg_restore --list "$dumpFile" | Out-Null
if ($LASTEXITCODE -ne 0) { throw "pg_restore --list failed with exit code $LASTEXITCODE" }

try {
    Write-Host "4. Creating isolated verification database: $VerifyDbName"
    $exists = (psql --dbname="postgres" -tAc "SELECT 1 FROM pg_database WHERE datname = '$VerifyDbName'").Trim()
    if ($exists -eq "1") {
        throw "Verification database '$VerifyDbName' already exists; refusing to overwrite."
    }
    psql --dbname="postgres" -v ON_ERROR_STOP=1 -c "CREATE DATABASE ""$VerifyDbName"";"
    if ($LASTEXITCODE -ne 0) { throw "Failed to create verification database." }
    $createdVerifyDb = $true

    Write-Host "5. Restoring archive into isolated verification database"
    pg_restore --clean --if-exists --no-owner --no-privileges --dbname="$VerifyDbName" "$dumpFile"
    if ($LASTEXITCODE -ne 0) { throw "pg_restore failed with exit code $LASTEXITCODE" }

    Write-Host "6. Asserting exact Alembic revision equality"
    $dstRev = (psql --dbname="$VerifyDbName" -v ON_ERROR_STOP=1 -tAc "SELECT version_num FROM public.alembic_version LIMIT 1").Trim()
    if ($LASTEXITCODE -ne 0 -or $dstRev -ne $srcRev) {
        throw "Restored Alembic revision mismatch: source='$srcRev' restored='$dstRev'"
    }

    Write-Host "7. Asserting ENABLE+FORCE RLS and policy presence on ALL 25 tenant-owned tables"
    $assertSql = @"
DO `$`$
DECLARE
    v_tbl text;
    v_rls boolean;
    v_force boolean;
    v_pol_count integer;
BEGIN
    FOREACH v_tbl IN ARRAY ARRAY[
        'public.organizations',
        'public.organization_memberships',
        'public.organization_invitations',
        'public.audit_events',
        'public.documents',
        'public.document_versions',
        'public.document_processing_jobs',
        'public.knowledge_collections',
        'public.collection_documents',
        'public.document_chunks',
        'public.chunk_embeddings',
        'public.organization_ai_configs',
        'public.ai_usage_events',
        'public.embedding_reindex_jobs',
        'public.conversations',
        'public.conversation_messages',
        'public.agent_executions',
        'public.tickets',
        'public.ticket_messages',
        'public.ticket_assignment_history',
        'public.ticket_escalations',
        'public.ticket_counters',
        'public.integration_instances',
        'public.webhook_deliveries',
        'public.webhook_replay_nonces'
    ] LOOP
        SELECT relrowsecurity, relforcerowsecurity INTO v_rls, v_force
        FROM pg_class WHERE oid = to_regclass(v_tbl);
        IF v_rls IS DISTINCT FROM true OR v_force IS DISTINCT FROM true THEN
            RAISE EXCEPTION 'Table % missing ENABLE+FORCE RLS after restore', v_tbl;
        END IF;
        SELECT COUNT(*) INTO v_pol_count
        FROM pg_policies
        WHERE schemaname = 'public' AND tablename = split_part(v_tbl, '.', 2);
        IF v_pol_count < 1 THEN
            RAISE EXCEPTION 'Table % has zero RLS policies after restore', v_tbl;
        END IF;
    END LOOP;
    RAISE NOTICE 'OK: Restored DB matches revision=% with FORCE RLS & policies on all 25 tables.', '$srcRev';
END `$`$;
"@
    psql --dbname="$VerifyDbName" -v ON_ERROR_STOP=1 -c "$assertSql"
    if ($LASTEXITCODE -ne 0) { throw "Post-restore verification assertions failed." }
    Write-Host "OK: PostgreSQL backup & isolated restore verification passed. Archive retained: $dumpFile"
}
finally {
    if ($createdVerifyDb) {
        Write-Host "8. Dropping isolated verification database created by this run: $VerifyDbName"
        psql --dbname="postgres" -c "DROP DATABASE IF EXISTS ""$VerifyDbName"";" | Out-Null
        if ($LASTEXITCODE -ne 0) {
            Write-Warning "Failed to drop verification database '$VerifyDbName'."
        }
    }
}
