<#
.SYNOPSIS
    Secure PostgreSQL custom-format backup & isolated restore verification drill (Phase 7.2.3).
.DESCRIPTION
    Requires pg_dump, pg_restore, and psql on PATH.
    Uses standard libpq environment variables (PGHOST, PGPORT, PGUSER, PGDATABASE,
    PGPASSWORD or PGPASSFILE) — NEVER passes passwords on the command line or logs them.

    Verifies:
    - Exact Alembic revision equality (including drift guard before & after pg_dump).
    - Required extensions (from canonical docs/OPERATIONS/expected_rls_catalog.json).
    - All 25 tenant-owned tables exist with ENABLE + FORCE ROW LEVEL SECURITY.
    - Every tenant-owned table has at least one policy whose normalized USING (or WITH CHECK)
      expression enforces organization scoping via current_setting('app.current_org_id', ...),
      AND rejects unrelated permissive USING (true) policies.
    - Representative row-count comparison between source and restored DB (strict when -StrictRowCounts).
    - Source database is NEVER dropped; existing verification DBs are NEVER overwritten;
      only a database created by the current invocation is dropped in finally.
#>
param(
    [string]$VerifyDbName = "support_platform_restore_verify",
    [string]$BackupDir = "./backups",
    [string]$CatalogManifest = "",
    [string]$BackupFileToRestore = "",
    [switch]$StrictRowCounts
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

if (-not $CatalogManifest) {
    $repoRoot = Split-Path -Parent $PSScriptRoot
    $CatalogManifest = Join-Path (Join-Path (Join-Path $repoRoot "docs") "OPERATIONS") "expected_rls_catalog.json"
}
if (-not (Test-Path $CatalogManifest)) {
    throw "Catalog manifest not found: $CatalogManifest"
}
$manifest = Get-Content -Raw -Path $CatalogManifest | ConvertFrom-Json
$tenantTables = @($manifest.tenant_tables)
$requiredExtensions = @($manifest.required_extensions)
$rowCountTables = @($manifest.row_count_tables)
$requiredPolicyToken = [string]$manifest.required_policy_token

if ($tenantTables.Count -lt 1) {
    throw "Catalog manifest contains zero tenant_tables."
}

New-Item -ItemType Directory -Force -Path $BackupDir | Out-Null
$timestamp = (Get-Date).ToUniversalTime().ToString("yyyyMMddTHHmmssfffZ")
$dumpFile = if ($BackupFileToRestore) { $BackupFileToRestore } else { Join-Path $BackupDir "support-platform-$timestamp-$PID.dump" }
$createdVerifyDb = $false

Write-Host "1. Capturing source Alembic revision"
$srcRev = ([string](psql --dbname="$env:PGDATABASE" -v ON_ERROR_STOP=1 -tAc "SELECT version_num FROM public.alembic_version LIMIT 1")).Trim()
if ($LASTEXITCODE -ne 0 -or -not $srcRev) {
    throw "Failed to read source alembic_version revision."
}

$srcCounts = @{}
Write-Host "2. Capturing representative source row counts"
foreach ($rtbl in $rowCountTables) {
    $cnt = ([string](psql --dbname="$env:PGDATABASE" -v ON_ERROR_STOP=1 -tAc "SELECT COUNT(*) FROM public.""$rtbl""")).Trim()
    if ($LASTEXITCODE -ne 0) { throw "Failed to count source rows for public.$rtbl" }
    $srcCounts[$rtbl] = [int64]$cnt
}

if (-not $BackupFileToRestore) {
    Write-Host "3. Creating custom-format backup -> $dumpFile"
    pg_dump --format=custom --no-owner --no-privileges --file="$dumpFile"
    if ($LASTEXITCODE -ne 0) { throw "pg_dump failed with exit code $LASTEXITCODE" }
    if (-not (Test-Path $dumpFile) -or (Get-Item $dumpFile).Length -le 0) {
        throw "Backup file missing or empty: $dumpFile"
    }

    Write-Host "3b. Checking source Alembic revision drift after pg_dump"
    $srcRevAfter = ([string](psql --dbname="$env:PGDATABASE" -v ON_ERROR_STOP=1 -tAc "SELECT version_num FROM public.alembic_version LIMIT 1")).Trim()
    if ($LASTEXITCODE -ne 0 -or $srcRevAfter -ne $srcRev) {
        throw "Source Alembic revision drifted during backup: before='$srcRev' after='$srcRevAfter'"
    }
}
else {
    Write-Host "3. Using provided backup archive -> $dumpFile"
    if (-not (Test-Path $dumpFile) -or (Get-Item $dumpFile).Length -le 0) {
        throw "Provided backup file missing or empty: $dumpFile"
    }
}

Write-Host "4. Verifying backup archive TOC via pg_restore --list"
pg_restore --list "$dumpFile" | Out-Null
if ($LASTEXITCODE -ne 0) { throw "pg_restore --list failed with exit code $LASTEXITCODE" }

try {
    Write-Host "5. Creating isolated verification database: $VerifyDbName"
    $exists = ([string](psql --dbname="postgres" -v ON_ERROR_STOP=1 -tAc "SELECT 1 FROM pg_database WHERE datname = '$VerifyDbName'")).Trim()
    if ($LASTEXITCODE -ne 0) { throw "Failed to query pg_database." }
    if ($exists -eq "1") {
        throw "Verification database '$VerifyDbName' already exists; refusing to overwrite."
    }
    psql --dbname="postgres" -v ON_ERROR_STOP=1 -c "CREATE DATABASE ""$VerifyDbName"";"
    if ($LASTEXITCODE -ne 0) { throw "Failed to create verification database." }
    $createdVerifyDb = $true

    Write-Host "6. Restoring archive into isolated verification database"
    pg_restore --clean --if-exists --no-owner --no-privileges --dbname="$VerifyDbName" "$dumpFile"
    if ($LASTEXITCODE -ne 0) { throw "pg_restore failed with exit code $LASTEXITCODE" }

    Write-Host "7. Asserting exact Alembic revision equality"
    $dstRev = ([string](psql --dbname="$VerifyDbName" -v ON_ERROR_STOP=1 -tAc "SELECT version_num FROM public.alembic_version LIMIT 1")).Trim()
    if ($LASTEXITCODE -ne 0 -or $dstRev -ne $srcRev) {
        throw "Restored Alembic revision mismatch: source='$srcRev' restored='$dstRev'"
    }

    Write-Host "8. Asserting required extensions, ENABLE+FORCE RLS, and tenant-scoping policies across $($tenantTables.Count) tables"
    $tableArraySql = ($tenantTables | ForEach-Object { "'public.$_'" }) -join ",`n        "
    $extArraySql = ($requiredExtensions | ForEach-Object { "'$_'" }) -join ", "
    $escapedToken = $requiredPolicyToken.Replace("'", "''")
    $assertSql = @"
DO `$`$
DECLARE
    v_ext text;
    v_tbl text;
    v_bare text;
    v_rls boolean;
    v_force boolean;
    v_pol_count integer;
    v_scoped_count integer;
    v_open_count integer;
BEGIN
    FOREACH v_ext IN ARRAY ARRAY[$extArraySql] LOOP
        IF NOT EXISTS (SELECT 1 FROM pg_extension WHERE extname = v_ext) THEN
            RAISE EXCEPTION 'Required extension % missing after restore', v_ext;
        END IF;
    END LOOP;

    FOREACH v_tbl IN ARRAY ARRAY[
        $tableArraySql
    ] LOOP
        v_bare := split_part(v_tbl, '.', 2);
        SELECT relrowsecurity, relforcerowsecurity INTO v_rls, v_force
        FROM pg_class WHERE oid = to_regclass(v_tbl);
        IF NOT FOUND THEN
            RAISE EXCEPTION 'Tenant table % missing after restore', v_tbl;
        END IF;
        IF v_rls IS DISTINCT FROM true OR v_force IS DISTINCT FROM true THEN
            RAISE EXCEPTION 'Table % missing ENABLE+FORCE RLS after restore', v_tbl;
        END IF;

        SELECT COUNT(*) INTO v_pol_count
        FROM pg_policies
        WHERE schemaname = 'public' AND tablename = v_bare;
        IF v_pol_count < 1 THEN
            RAISE EXCEPTION 'Table % has zero RLS policies after restore', v_tbl;
        END IF;

        SELECT COUNT(*) INTO v_scoped_count
        FROM pg_policies
        WHERE schemaname = 'public'
          AND tablename = v_bare
          AND (
              lower(regexp_replace(COALESCE(qual, ''), '\s+', '', 'g')) LIKE '%' || lower(regexp_replace('$escapedToken', '\s+', '', 'g')) || '%'
              OR lower(regexp_replace(COALESCE(with_check, ''), '\s+', '', 'g')) LIKE '%' || lower(regexp_replace('$escapedToken', '\s+', '', 'g')) || '%'
          );
        IF v_scoped_count < 1 THEN
            RAISE EXCEPTION 'Table % lacks tenant-scoping RLS policy referencing app.current_org_id', v_tbl;
        END IF;

        SELECT COUNT(*) INTO v_open_count
        FROM pg_policies
        WHERE schemaname = 'public'
          AND tablename = v_bare
          AND permissive = 'PERMISSIVE'
          AND (
              lower(regexp_replace(COALESCE(qual, ''), '\s+', '', 'g')) IN ('true', '(true)')
              OR lower(regexp_replace(COALESCE(with_check, ''), '\s+', '', 'g')) IN ('true', '(true)')
          );
        IF v_open_count > 0 THEN
            RAISE EXCEPTION 'Table % contains unsafe permissive USING(true)/WITH CHECK(true) policy', v_tbl;
        END IF;
    END LOOP;
    RAISE NOTICE 'OK: Restored DB matches revision=% with extensions, FORCE RLS & tenant-scoped policies on % tables.', '$srcRev', $($tenantTables.Count);
END `$`$;
"@
    psql --dbname="$VerifyDbName" -v ON_ERROR_STOP=1 -c "$assertSql"
    if ($LASTEXITCODE -ne 0) { throw "Post-restore catalog verification assertions failed." }

    Write-Host "9. Comparing representative row counts (note: exact equality requires quiet source writes)"
    foreach ($rtbl in $rowCountTables) {
        $dstCnt = [int64]([string](psql --dbname="$VerifyDbName" -v ON_ERROR_STOP=1 -tAc "SELECT COUNT(*) FROM public.""$rtbl""")).Trim()
        if ($LASTEXITCODE -ne 0) { throw "Failed to count restored rows for public.$rtbl" }
        Write-Host ("   public.{0}: source={1} restored={2}" -f $rtbl, $srcCounts[$rtbl], $dstCnt)
        if ($StrictRowCounts -and $dstCnt -ne $srcCounts[$rtbl]) {
            throw "Row count mismatch for public.$rtbl : source=$($srcCounts[$rtbl]) restored=$dstCnt"
        }
    }

    Write-Host "OK: PostgreSQL backup & isolated restore verification passed. Archive retained: $dumpFile"
}
finally {
    if ($createdVerifyDb) {
        Write-Host "10. Dropping isolated verification database created by this run: $VerifyDbName"
        psql --dbname="postgres" -c "DROP DATABASE IF EXISTS ""$VerifyDbName"";" | Out-Null
        if ($LASTEXITCODE -ne 0) {
            Write-Warning "Failed to drop verification database '$VerifyDbName'."
        }
    }
}
