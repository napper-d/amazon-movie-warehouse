$ErrorActionPreference = "Stop"

$projectRoot = Split-Path -Parent $PSScriptRoot
$sourceSql = Join-Path $projectRoot "sql\02_task1_checks.sql"
$workingSql = "D:\your-path\PostgreSQL_HW1\02_task1_checks.sql"

Copy-Item -LiteralPath $sourceSql -Destination $workingSql -Force

$env:PGPASSWORD = $env:HW1_DB_PASSWORD

& "D:\your-path\PostgreSQL_HW1\pgsql\bin\psql.exe" `
    -h localhost `
    -p 5432 `
    -U hw1_user `
    -d hw1 `
    -v ON_ERROR_STOP=1 `
    -f $workingSql
