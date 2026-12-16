$ErrorActionPreference='Stop'
$root=Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
Set-Location -LiteralPath $root
Write-Host '1 Server status; 2 Pull server results; 3 Pull/import all assignments; 4 Windows collector; 0 Exit'
$choice=Read-Host 'Select'
switch($choice){
 '1' { & (Join-Path $root 'collector_docker/check-servers.ps1') }
 '2' { & (Join-Path $root 'collector_docker/start-pull.ps1') }
 '3' { & (Join-Path $root 'task2_page_collection/scrapy/.venv/Scripts/python.exe') -u (Join-Path $root 'collector_docker/tools/pull_all_results.py') }
 '4' { & (Join-Path $root 'task2_page_collection/start-windows.ps1') -SelectExecutionMode }
}
