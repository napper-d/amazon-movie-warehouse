param(
    [ValidateRange(1,253059)][int]$Count = 1000,
    [string]$ServerIP = '47.111.159.50',
    [string]$SshUser = 'root',
    [ValidateRange(1,65535)][int]$SshPort = 22,
    [string]$RemoteRoot = '/srv/collector',
    [string]$NodeId = 'aliyun01',
    [string]$AssignmentId,
    [string]$IdentityFile,
    [switch]$ExportOnly,
    [switch]$AllowRetries,
    [switch]$ReuseStoppedLocalSelection,
    [switch]$Release,
    [switch]$ConfirmServerStopped,
    [switch]$MigrateOnly
)
$ErrorActionPreference = 'Stop'
$taskPython = Join-Path $PSScriptRoot '..\task2_page_collection\scrapy\.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $taskPython)) { throw 'Original project Python environment not found.' }
$taskArguments = @((Join-Path $PSScriptRoot 'tools\send_assignment.py'),
    '--count', $Count, '--server', $ServerIP, '--user', $SshUser, '--port', $SshPort,
    '--remote-root', $RemoteRoot, '--node-id', $NodeId)
if ($AssignmentId) { $taskArguments += @('--assignment-id', $AssignmentId) }
if ($IdentityFile) { $taskArguments += @('--identity-file', $IdentityFile) }
if ($ExportOnly) { $taskArguments += '--export-only' }
if ($AllowRetries) { $taskArguments += '--allow-retries' }
if ($ReuseStoppedLocalSelection) { $taskArguments += '--reuse-stopped-local-selection' }
if ($Release) { $taskArguments += '--release' }
if ($ConfirmServerStopped) { $taskArguments += '--confirm-server-stopped' }
if ($MigrateOnly) { $taskArguments += '--migrate-only' }
& $taskPython @taskArguments
if ($LASTEXITCODE -ne 0) { throw "Assignment operation failed (exit $LASTEXITCODE). Read the error above; retry existing assignments by their original ID." }
