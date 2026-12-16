param([string]$IdentityFile, [int]$Timeout = 45, [string[]]$ServerIP)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$env:PYTHONIOENCODING = 'utf-8'
$taskPython = Join-Path $PSScriptRoot '..\task2_page_collection\scrapy\.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $taskPython)) { throw 'Project Python not found.' }
$taskArguments = @((Join-Path $PSScriptRoot 'tools\server_status.py'), '--timeout', $Timeout)
if ($IdentityFile) { $taskArguments += @('--identity-file', $IdentityFile) }
foreach ($serverAddress in $ServerIP) { $taskArguments += @('--server', $serverAddress) }
& $taskPython @taskArguments
exit $LASTEXITCODE
