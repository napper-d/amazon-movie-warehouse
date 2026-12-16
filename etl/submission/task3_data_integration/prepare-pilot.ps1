param([switch]$Stop)
$ErrorActionPreference = 'Stop'
$env:PYTHONUTF8 = '1'
$taskPython = Join-Path (Split-Path -Parent $PSScriptRoot) 'task2_page_collection\scrapy\.venv\Scripts\python.exe'
$taskScript = Join-Path $PSScriptRoot 'tools\prepare_pilot.py'
if ($Stop) { & $taskPython $taskScript --stop }
else { & $taskPython $taskScript }
exit $LASTEXITCODE
