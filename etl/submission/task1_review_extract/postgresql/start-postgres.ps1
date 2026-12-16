$ErrorActionPreference = "Stop"

$base = "D:\your-path\PostgreSQL_HW1"
$bin = Join-Path $base "pgsql\bin"
$data = Join-Path $base "data"
$log = Join-Path $base "log\postgres.log"

New-Item -ItemType Directory -Path (Split-Path $log) -Force | Out-Null

& "$bin\pg_ctl.exe" status -D $data *> $null
if ($LASTEXITCODE -eq 0) {
    Write-Host "PostgreSQL is already running."
    & "$bin\pg_isready.exe" -h localhost -p 5432
    exit 0
}

& "$bin\pg_ctl.exe" -D $data -l $log -o "-p 5432" -w start
& "$bin\pg_isready.exe" -h localhost -p 5432
