<#
.SYNOPSIS
    Reproducible PostgreSQL custom-format backup & isolated restore verification drill.
.DESCRIPTION
    Requires pg_dump, pg_restore, and psql on PATH.
    Reads DATABASE_URL from environment; never prints passwords or full connection URLs.
#>
param(
    [string]$SourceDbUrl = $env:DATABASE_URL,
    [string]$VerifyDbName = "support_platform_restore_verify",
    [string]$BackupDir = "./backups"
)

$ErrorActionPreference = "Stop"

if (-not $SourceDbUrl) {
    throw "DATABASE_URL must be set (do not pass credentials on the command line)."
}

New-Item -ItemType Directory -Force -Path $BackupDir | Out-Null
$timestamp = (Get-Date).ToUniversalTime().ToString("yyyyMMddTHHmmssZ")
$dumpFile = Join-Path $BackupDir "support-platform-$timestamp.dump"

Write-Host "1. Creating custom-format backup -> $dumpFile"
pg_dump --format=custom --no-owner --no-privileges --dbname="$SourceDbUrl" --file="$dumpFile"
if ($LASTEXITCODE -ne 0) { throw "pg_dump failed with exit code $LASTEXITCODE" }

$uri = [System.Uri]$SourceDbUrl.Replace("postgresql+psycopg://", "postgresql://")
$adminUrl = "$($uri.Scheme)://$($uri.UserInfo)@$($uri.Host):$($uri.Port)/postgres"
$verifyUrl = "$($uri.Scheme)://$($uri.UserInfo)@$($uri.Host):$($uri.Port)/$VerifyDbName"

try {
    Write-Host "2. Creating isolated verification database: $VerifyDbName"
    psql "$adminUrl" -v ON_ERROR_STOP=1 -c "DROP DATABASE IF EXISTS $VerifyDbName;"
    psql "$adminUrl" -v ON_ERROR_STOP=1 -c "CREATE DATABASE $VerifyDbName;"

    Write-Host "3. Restoring custom-format backup into verification database"
    pg_restore --clean --if-exists --no-owner --no-privileges --dbname="$verifyUrl" "$dumpFile"
    if ($LASTEXITCODE -ne 0) { throw "pg_restore failed with exit code $LASTEXITCODE" }

    Write-Host "4. Verifying Alembic revision & FORCE RLS policies"
    psql "$verifyUrl" -v ON_ERROR_STOP=1 -c "SELECT version_num FROM alembic_version;"
    psql "$verifyUrl" -v ON_ERROR_STOP=1 -c "SELECT relname, relrowsecurity, relforcerowsecurity FROM pg_class WHERE relname IN ('organizations','tickets','integration_instances','webhook_deliveries','audit_events') ORDER BY relname;"
    psql "$verifyUrl" -v ON_ERROR_STOP=1 -c "SELECT 'organizations' AS tbl, COUNT(*) FROM organizations UNION ALL SELECT 'tickets', COUNT(*) FROM tickets UNION ALL SELECT 'webhook_deliveries', COUNT(*) FROM webhook_deliveries;"
    Write-Host "OK: PostgreSQL backup & isolated restore verification completed."
}
finally {
    Write-Host "5. Cleaning up isolated verification database: $VerifyDbName"
    psql "$adminUrl" -c "DROP DATABASE IF EXISTS $VerifyDbName;" | Out-Null
}
