$ErrorActionPreference = "Stop"

$env:PGPASSWORD = $env:HW1_DB_PASSWORD

& "D:\your-path\PostgreSQL_HW1\pgsql\bin\psql.exe" `
    -h localhost `
    -p 5432 `
    -U hw1_user `
    -d hw1
