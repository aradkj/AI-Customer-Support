<#
.SYNOPSIS
    Secure PostgreSQL custom-format backup & isolated restore verification drill.
.DESCRIPTION
    Requires pg_dump, pg_restore, and psql on PATH.
    Uses standard libpq environment variables (PGHOST, PGPORT, PGUSER, PGDATABASE,
    PGPASSWORD or PGPASSFILE) — NEVER passes passwords on the command line or logs them.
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
$timestamp = (Get-Date).ToUniversalTime().ToString("yyyyMMddTHHmmssZ")
$dumpFile = Join-Path $BackupDir "support-platform-$timestamp.dump"
$createdVerifyDb = $false

Write-Host "1. Creating custom-format backup -> $dumpFile"
pg_dump --format=custom --no-owner --no-privileges --file="$dumpFile"
if ($LASTEXITCODE -ne 0) { throw "pg_dump failed with exit code $LASTEXITCODE" }
if (-not (Test-Path $dumpFile) -or (Get-Item $dumpFile).Length -le 0) {
    throw "Backup file missing or empty: $dumpFile"
}

Write-Host "2. Verifying backup archive TOC via pg_restore --list"
pg_restore --list "$dumpFile" | Out-Null
if ($LASTEXITCODE -ne 0) { throw "pg_restore --list failed with exit code $LASTEXITCODE" }

try {
    Write-Host "3. Creating isolated verification database: $VerifyDbName"
    $exists = (psql --dbname="postgres" -tAc "SELECT 1 FROM pg_database WHERE datname = '$VerifyDbName'").Trim()
    if ($exists -eq "1") {
        throw "Verification database '$VerifyDbName' already exists; refusing to overwrite."
    }
    psql --dbname="postgres" -v ON_ERROR_STOP=1 -c "CREATE DATABASE ""$VerifyDbName"";"
    if ($LASTEXITCODE -ne 0) { throw "Failed to create verification database." }
    $createdVerifyDb = $true

    Write-Host "4. Restoring archive into isolated verification database"
    pg_restore --clean --if-exists --no-owner --no-privileges --dbname="$VerifyDbName" "$dumpFile"
    if ($LASTEXITCODE -ne 0) { throw "pg_restore failed with exit code $LASTEXITCODE" }

    Write-Host "5. Asserting Alembic revision, FORCE RLS, and core table presence"
    $assertSql = @"
DO `$`$
DECLARE
    v_tbl text;
    v_rls boolean;
    v_force boolean;
    v_rev text;
BEGIN
    SELECT version_num INTO v_rev FROM public.alembic_version LIMIT 1;
    IF v_rev IS NULL OR length(v_rev) = 0 THEN
        RAISE EXCEPTION 'Missing alembic_version row after restore';
    END IF;
    FOREACH v_tbl IN ARRAY ARRAY[
        'public.organizations',
        'public.tickets',
        'public.integration_instances',
        'public.webhook_deliveries',
        'public.audit_events'
    ] LOOP
        SELECT relrowsecurity, relforcerowsecurity INTO v_rls, v_force
        FROM pg_class WHERE oid = to_regclass(v_tbl);
        IF v_rls IS DISTINCT FROM true OR v_force IS DISTINCT FROM true THEN
            RAISE EXCEPTION 'Table % missing ENABLE+FORCE RLS after restore', v_tbl;
        END IF;
    END LOOP;
    RAISE NOTICE 'OK: Restored DB revision=% and FORCE RLS verified.', v_rev;
END `$`$;
"@
    psql --dbname="$VerifyDbName" -v ON_ERROR_STOP=1 -c "$assertSql"
    if ($LASTEXITCODE -ne 0) { throw "Post-restore verification assertions failed." }
    Write-Host "OK: PostgreSQL backup & isolated restore verification passed. Archive retained: $dumpFile"
}
finally {
    if ($createdVerifyDb) {
        Write-Host "6. Dropping isolated verification database created by this run: $VerifyDbName"
        psql --dbname="postgres" -c "DROP DATABASE IF EXISTS ""$VerifyDbName"";" | Out-Null
    }
}
