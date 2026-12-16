param(
    [string]$ServerIP = '47.111.159.50',
    [string]$SshUser = 'root',
    [ValidateRange(1,65535)][int]$SshPort = 22,
    [string]$RemoteRoot = '/srv/collector',
    [string]$NodeId = 'aliyun01',
    [string]$AssignmentId = 'server1000_20261026',
    [string]$IdentityFile,
    [string]$LocalRoot,
    [string]$ArchiveRoot,
    [ValidateRange(0,100000)][int]$MaxBundles = 0,
    [ValidateRange(0,10000)][double]$MinFreeGB = 2,
    [switch]$DownloadOnly,
    [switch]$PlanOnly,
    [switch]$KeepRemote,
    [switch]$FullVerify,
    [switch]$NoPipeline
)
$ErrorActionPreference = 'Stop'
$taskPython = Join-Path $PSScriptRoot '..\task2_page_collection\scrapy\.venv\Scripts\python.exe'
$taskArguments = @((Join-Path $PSScriptRoot 'tools\pull_results.py'),
    '--server',$ServerIP,'--user',$SshUser,'--port',$SshPort,'--remote-root',$RemoteRoot,
    '--node-id',$NodeId,'--assignment-id',$AssignmentId,'--max-bundles',$MaxBundles,
    '--min-free-gb',$MinFreeGB.ToString([System.Globalization.CultureInfo]::InvariantCulture))
if ($IdentityFile) { $taskArguments += @('--identity-file',$IdentityFile) }
if ($LocalRoot) { $taskArguments += @('--local-root',$LocalRoot) }
if ($ArchiveRoot) { $taskArguments += @('--archive-root',$ArchiveRoot) }
if ($DownloadOnly) { $taskArguments += '--download-only' }
if ($PlanOnly) { $taskArguments += '--plan-only' }
if ($KeepRemote) { $taskArguments += '--keep-remote' }
if ($FullVerify) { $taskArguments += '--full-verify' }
if ($NoPipeline) { $taskArguments += '--no-pipeline' }
& $taskPython @taskArguments
if ($LASTEXITCODE -ne 0) { throw 'Result download/import failed. Check the output and pull.latest.json/import.latest.json reports.' }
