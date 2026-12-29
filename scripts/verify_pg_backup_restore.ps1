<#
.SYNOPSIS
    Secure PostgreSQL custom-format backup & isolated restore verification drill (Phase 7.2.4).
.DESCRIPTION
    Requires pg_dump, pg_restore, and psql on PATH (matching PostgreSQL server major version).
    Uses standard libpq environment variables (PGHOST, PGPORT, PGUSER, PGDATABASE,
    PGPASSWORD or PGPASSFILE) — NEVER passes passwords on the command line or logs them.

    Verifies against the canonical migration-derived manifest docs/OPERATIONS/expected_rls_catalog.json:
    - Exact Alembic revision equality (with pre-/post-pg_dump drift guard).
    - Required extensions (vector).
    - All 25 tenant-owned tables exist with ENABLE + FORCE ROW LEVEL SECURITY.
    - Required columns, primary keys, and required indexes exist on every tenant-owned table.
    - EXACT policy contract per table from pg_policies:
      * policy count matches expected (rejects missing AND extra/unexpected policies)
      * policyname, permissive mode, command, and roles match exactly
      * normalized USING and WITH CHECK expressions match exact migration-derived semantics
        (rejects USING (true), USING ((true)), USING (true OR ...), WITH CHECK (true OR ...),
         altered tenant predicates, missing WITH CHECK, wrong role/command, restrictive swaps)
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

function Invoke-PsqlScalar {
    param(
        [Parameter(Mandatory = $true)][string]$DbName,
        [Parameter(Mandatory = $true)][string]$Sql
    )
    $out = psql --dbname="$DbName" -v ON_ERROR_STOP=1 -tAc "$Sql"
    if ($LASTEXITCODE -ne 0) {
        throw "psql failed with exit code $LASTEXITCODE on database '$DbName'."
    }
    return (($out -join "`n")).Trim()
}

function Normalize-PgExpr {
    param([string]$Expr)
    if (-not $Expr) { return "" }
    $s = $Expr.ToLowerInvariant()
    # Strip PostgreSQL type casts that vary across formatting/dump versions.
    $s = $s -replace '::character varying', ''
    $s = $s -replace '::varchar', ''
    $s = $s -replace '::text', ''
    # Remove all whitespace and parentheses to compare canonical predicate structure.
    $s = $s -replace '\s+', ''
    $s = $s -replace '[\(\)]', ''
    return $s
}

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
$tableSpecs = @($manifest.table_specs)
$requiredExtensions = @($manifest.required_extensions)
$rowCountTables = @($manifest.row_count_tables)

if ($tableSpecs.Count -lt 1) {
    throw "Catalog manifest contains zero table_specs."
}

New-Item -ItemType Directory -Force -Path $BackupDir | Out-Null
$timestamp = (Get-Date).ToUniversalTime().ToString("yyyyMMddTHHmmssfffZ")
$dumpFile = if ($BackupFileToRestore) { $BackupFileToRestore } else { Join-Path $BackupDir "support-platform-$timestamp-$PID.dump" }
$createdVerifyDb = $false
$cleanupFailed = $false

Write-Host "1. Capturing source Alembic revision"
$srcRev = Invoke-PsqlScalar -DbName $env:PGDATABASE -Sql "SELECT version_num FROM public.alembic_version LIMIT 1"
if (-not $srcRev) {
    throw "Failed to read source alembic_version revision."
}

$srcCounts = @{}
Write-Host "2. Capturing representative source row counts"
foreach ($rtbl in $rowCountTables) {
    $cnt = Invoke-PsqlScalar -DbName $env:PGDATABASE -Sql "SELECT COUNT(*) FROM public.""$rtbl"""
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
    $srcRevAfter = Invoke-PsqlScalar -DbName $env:PGDATABASE -Sql "SELECT version_num FROM public.alembic_version LIMIT 1"
    if ($srcRevAfter -ne $srcRev) {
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
    $exists = Invoke-PsqlScalar -DbName "postgres" -Sql "SELECT 1 FROM pg_database WHERE datname = '$VerifyDbName'"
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
    $dstRev = Invoke-PsqlScalar -DbName $VerifyDbName -Sql "SELECT version_num FROM public.alembic_version LIMIT 1"
    if ($dstRev -ne $srcRev) {
        throw "Restored Alembic revision mismatch: source='$srcRev' restored='$dstRev'"
    }

    Write-Host "8. Asserting required extensions"
    foreach ($ext in $requiredExtensions) {
        $hasExt = Invoke-PsqlScalar -DbName $VerifyDbName -Sql "SELECT COUNT(*) FROM pg_extension WHERE extname = '$ext'"
        if ([int]$hasExt -ne 1) {
            throw "Required extension '$ext' missing after restore."
        }
    }

    Write-Host "9. Verifying exact schema & RLS policy catalog across $($tableSpecs.Count) tenant-owned tables"
    foreach ($spec in $tableSpecs) {
        $schema = [string]$spec.schema
        $tbl = [string]$spec.table
        $fq = "$schema.$tbl"

        # 9a. Table exists + ENABLE + FORCE RLS
        $rlsRow = Invoke-PsqlScalar -DbName $VerifyDbName -Sql "SELECT CASE WHEN c.relrowsecurity THEN 't' ELSE 'f' END || '|' || CASE WHEN c.relforcerowsecurity THEN 't' ELSE 'f' END FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = '$schema' AND c.relname = '$tbl'"
        if (-not $rlsRow) {
            throw "Tenant table $fq missing after restore."
        }
        $rlsParts = $rlsRow.Split('|')
        if ($rlsParts[0] -ne 't' -or $rlsParts[1] -ne 't') {
            throw "Table $fq missing ENABLE+FORCE RLS after restore (got $rlsRow)."
        }

        # 9b. Required columns exist
        foreach ($col in @($spec.required_columns)) {
            $hasCol = Invoke-PsqlScalar -DbName $VerifyDbName -Sql "SELECT COUNT(*) FROM information_schema.columns WHERE table_schema = '$schema' AND table_name = '$tbl' AND column_name = '$col'"
            if ([int]$hasCol -ne 1) {
                throw "Required column $fq.$col missing after restore."
            }
        }

        # 9c. Primary key columns exist
        $expectedPk = (@($spec.primary_key_columns) | Sort-Object) -join ','
        if ($expectedPk) {
            $actualPkRaw = Invoke-PsqlScalar -DbName $VerifyDbName -Sql "SELECT COALESCE(string_agg(a.attname, ',' ORDER BY a.attname), '') FROM pg_index i JOIN pg_class c ON c.oid = i.indrelid JOIN pg_namespace n ON n.oid = c.relnamespace JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = ANY(i.indkey) WHERE n.nspname = '$schema' AND c.relname = '$tbl' AND i.indisprimary"
            if ($actualPkRaw -ne $expectedPk) {
                throw "Primary key mismatch on $fq : expected='$expectedPk' actual='$actualPkRaw'."
            }
        }

        # 9d. Required indexes exist
        foreach ($idx in @($spec.required_indexes)) {
            $hasIdx = Invoke-PsqlScalar -DbName $VerifyDbName -Sql "SELECT COUNT(*) FROM pg_indexes WHERE schemaname = '$schema' AND tablename = '$tbl' AND indexname = '$idx'"
            if ([int]$hasIdx -ne 1) {
                throw "Required index '$idx' on $fq missing after restore."
            }
        }

        # 9e. Exact RLS policy catalog (rejects missing, extra/unexpected, role/cmd/permissive drift, and bypass expressions)
        $expectedPolicies = @($spec.policies)
        $polJsonRaw = Invoke-PsqlScalar -DbName $VerifyDbName -Sql "SELECT COALESCE(json_agg(json_build_object('policyname', policyname, 'permissive', permissive, 'cmd', cmd, 'roles', roles, 'qual', qual, 'with_check', with_check) ORDER BY policyname), '[]'::json)::text FROM pg_policies WHERE schemaname = '$schema' AND tablename = '$tbl'"
        $actualPolicies = @($polJsonRaw | ConvertFrom-Json)

        if ($actualPolicies.Count -ne $expectedPolicies.Count) {
            $names = (@($actualPolicies | ForEach-Object { $_.policyname }) -join ', ')
            throw "Policy count mismatch on $fq : expected=$($expectedPolicies.Count) actual=$($actualPolicies.Count) ($names)."
        }

        foreach ($exp in $expectedPolicies) {
            $act = $actualPolicies | Where-Object { $_.policyname -eq $exp.policyname } | Select-Object -First 1
            if (-not $act) {
                throw "Missing expected RLS policy '$($exp.policyname)' on $fq."
            }
            if ([string]$act.permissive -ne [string]$exp.permissive) {
                throw "Policy '$($exp.policyname)' on $fq permissive mismatch: expected='$($exp.permissive)' actual='$($act.permissive)'."
            }
            if ([string]$act.cmd -ne [string]$exp.cmd) {
                throw "Policy '$($exp.policyname)' on $fq cmd mismatch: expected='$($exp.cmd)' actual='$($act.cmd)'."
            }
            $expRoles = (@($exp.roles) | ForEach-Object { [string]$_ } | Sort-Object) -join ','
            $actRoles = (@($act.roles) | ForEach-Object { [string]$_ } | Sort-Object) -join ','
            if ($actRoles -ne $expRoles) {
                throw "Policy '$($exp.policyname)' on $fq roles mismatch: expected='$expRoles' actual='$actRoles'."
            }

            if ($exp.using_required -and -not $act.qual) {
                throw "Policy '$($exp.policyname)' on $fq missing required USING expression."
            }
            if ($exp.with_check_required -and -not $act.with_check) {
                throw "Policy '$($exp.policyname)' on $fq missing required WITH CHECK expression."
            }

            $actUsing = Normalize-PgExpr ([string]$act.qual)
            $expUsing = Normalize-PgExpr ([string]$exp.normalized_using)
            $expUsingAlt = Normalize-PgExpr ([string]$exp.normalized_using_alt)
            if ($actUsing -ne $expUsing -and $actUsing -ne $expUsingAlt) {
                throw "Policy '$($exp.policyname)' on $fq USING expression drift: actual='$actUsing' expected='$expUsing'."
            }

            $actCheck = Normalize-PgExpr ([string]$act.with_check)
            $expCheck = Normalize-PgExpr ([string]$exp.normalized_with_check)
            $expCheckAlt = Normalize-PgExpr ([string]$exp.normalized_with_check_alt)
            if ($actCheck -ne $expCheck -and $actCheck -ne $expCheckAlt) {
                throw "Policy '$($exp.policyname)' on $fq WITH CHECK expression drift: actual='$actCheck' expected='$expCheck'."
            }
        }
    }

    Write-Host "10. Comparing representative row counts (exact equality requires quiet source writes)"
    foreach ($rtbl in $rowCountTables) {
        $dstCnt = [int64](Invoke-PsqlScalar -DbName $VerifyDbName -Sql "SELECT COUNT(*) FROM public.""$rtbl""")
        Write-Host ("   public.{0}: source={1} restored={2}" -f $rtbl, $srcCounts[$rtbl], $dstCnt)
        if ($StrictRowCounts -and $dstCnt -ne $srcCounts[$rtbl]) {
            throw "Row count mismatch for public.$rtbl : source=$($srcCounts[$rtbl]) restored=$dstCnt"
        }
    }

    Write-Host "OK: PostgreSQL backup & exact canonical RLS/schema verification passed ($($tableSpecs.Count) tables, revision=$srcRev). Archive retained: $dumpFile"
}
finally {
    if ($createdVerifyDb) {
        Write-Host "11. Dropping isolated verification database created by this run: $VerifyDbName"
        psql --dbname="postgres" -c "DROP DATABASE IF EXISTS ""$VerifyDbName"";" | Out-Null
        if ($LASTEXITCODE -ne 0) {
            $cleanupFailed = $true
            Write-Error "Failed to drop verification database '$VerifyDbName'." -ErrorAction Continue
        }
    }
}

if ($cleanupFailed) {
    throw "Verification cleanup failed for '$VerifyDbName'."
}
