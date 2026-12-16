param([switch]$CheckOnly, [string]$WorkDir = '', [string]$SourceWork = '')
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$Host.UI.RawUI.WindowTitle = 'Pentaho Kitchen - full enrichment resume'
if (-not $WorkDir) { $WorkDir = Join-Path $PSScriptRoot 'output\imdb_etl_full' }
if (-not $SourceWork) { $SourceWork = Join-Path $PSScriptRoot 'output\full_v6' }
$work = [IO.Path]::GetFullPath($WorkDir)
$python = Join-Path $PSScriptRoot '..\task2_page_collection\scrapy\.venv\Scripts\python.exe'
$mutex = [System.Threading.Mutex]::new($false,'Local\IMDbFullEnrichmentUserLauncher')
$ownsMutex = $false
$awake = $false
$code = 1
try {
    try { $ownsMutex = $mutex.WaitOne(0) } catch [System.Threading.AbandonedMutexException] { $ownsMutex = $true }
    if (-not $ownsMutex) { throw '已有一个恢复启动窗口正在运行，请勿重复启动。' }
    Write-Host '正在只读核对进程、冻结清单、索引和数据库检查点...' -ForegroundColor Cyan
    & $python (Join-Path $PSScriptRoot 'tools\check_imdb_resume.py') --work $work --source-work $SourceWork
    if ($LASTEXITCODE -ne 0) { throw '恢复前检查未通过，未启动Kitchen。请保留上方错误信息。' }
    if ($CheckOnly) { $code = 0; return }
    Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class ImdbResumePower {
    [DllImport("kernel32.dll", SetLastError=true)]
    public static extern uint SetThreadExecutionState(uint flags);
}
'@
    if ([ImdbResumePower]::SetThreadExecutionState(2147483649) -eq 0) { throw '无法启用防自动睡眠，未启动作业。' }
    $awake = $true
    Write-Host '检查通过。即将从数据库检查点继续，已提交批次不会重新装载。' -ForegroundColor Green
    Write-Host '请保持本运行窗口打开。由你双击启动后，关闭Codex不影响本窗口。'
    Write-Host '进度在独立窗口显示；本窗口结束时会打印执行日志位置。'
    Write-Host '正在加载Pentaho，初始化期间可能需要等待几分钟。'
    $monitor = Join-Path $PSScriptRoot 'watch-imdb-progress.ps1'
    try {
        Start-Process -FilePath "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" -ArgumentList @('-NoLogo','-NoProfile','-ExecutionPolicy','Bypass','-File',('"'+$monitor+'"'),'-WorkDir',('"'+$work+'"')) -WindowStyle Normal | Out-Null
    } catch { Write-Host ('监控窗口未打开，可另行双击监控入口：'+$_.Exception.Message) -ForegroundColor Yellow }
    & "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot 'run-imdb-kitchen.ps1') -Mode full -InputLimit 0 -MaxBatches 0 -WorkDir $work -SourceWork $SourceWork
    $code = $LASTEXITCODE
    if ($code -ne 0) { Write-Host '作业未正常完成。保留原目录，下次运行会重新核对检查点。' -ForegroundColor Yellow }
} catch {
    Write-Host $_.Exception.Message -ForegroundColor Red
    $code = 1
} finally {
    if ($awake) { [ImdbResumePower]::SetThreadExecutionState(2147483648) | Out-Null }
    if ($ownsMutex) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
}
exit $code
