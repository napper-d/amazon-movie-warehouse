param(
    [string]$ServerIP = '47.111.159.50',
    [string]$SshUser = 'root',
    [ValidateRange(1,65535)][int]$SshPort = 22,
    [string]$IdentityFile = "$env:USERPROFILE\.ssh\id_ed25519",
    [switch]$CheckOnly
)
$ErrorActionPreference = 'Stop'
$taskPython = Join-Path $PSScriptRoot '..\task2_page_collection\scrapy\.venv\Scripts\python.exe'
$taskArguments = @((Join-Path $PSScriptRoot 'tools\ssh_key_setup.py'),
    '--server',$ServerIP,'--user',$SshUser,'--port',$SshPort,'--identity-file',$IdentityFile)
if ($CheckOnly) { $taskArguments += '--check-only' }
& $taskPython @taskArguments
if ($LASTEXITCODE -ne 0) { throw 'SSH key setup/check did not complete. Read the message above.' }
