param(
    [ValidateSet('Menu','Check')][string]$Action = 'Menu',
    [string]$SettingsFile
)
$ErrorActionPreference = 'Stop'
$taskPython = Join-Path $PSScriptRoot '..\task2_page_collection\scrapy\.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $taskPython)) { throw 'Original project Python environment not found.' }
$taskOldEncoding = $env:PYTHONIOENCODING
$taskOldUtf8 = $env:PYTHONUTF8
$taskOldConsoleEncoding = [Console]::OutputEncoding
$taskResult = 1
try {
    $env:PYTHONIOENCODING = 'utf-8'
    $env:PYTHONUTF8 = '1'
    [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
    $taskArguments = @('-u',(Join-Path $PSScriptRoot 'tools\pull_menu.py'))
    if ($SettingsFile) { $taskArguments += @('--settings-file',$SettingsFile) }
    if ($Action -eq 'Check') { $taskArguments += '--check-config' }
    & $taskPython @taskArguments
    $taskResult = $LASTEXITCODE
} finally {
    $env:PYTHONIOENCODING = $taskOldEncoding
    $env:PYTHONUTF8 = $taskOldUtf8
    [Console]::OutputEncoding = $taskOldConsoleEncoding
}
exit $taskResult
