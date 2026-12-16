$ErrorActionPreference = "Stop"

$base = "D:\your-path\PostgreSQL_HW1"
$bin = Join-Path $base "pgsql\bin"
$data = Join-Path $base "data"

& "$bin\pg_ctl.exe" status -D $data
& "$bin\pg_isready.exe" -h localhost -p 5432
