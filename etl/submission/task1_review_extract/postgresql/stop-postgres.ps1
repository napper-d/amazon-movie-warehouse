$ErrorActionPreference = "Stop"

$base = "D:\your-path\PostgreSQL_HW1"
$bin = Join-Path $base "pgsql\bin"
$data = Join-Path $base "data"

& "$bin\pg_ctl.exe" -D $data -m fast -w stop
