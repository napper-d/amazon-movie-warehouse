$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$env:PYTHONIOENCODING = 'utf-8'
$taskPython = Join-Path $PSScriptRoot '..\task2_page_collection\scrapy\.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $taskPython)) { throw 'Project Python not found.' }
& $taskPython (Join-Path $PSScriptRoot 'tools\server_restart.py')
exit $LASTEXITCODE
