param(
    [string]$WorkDir = (Join-Path $PSScriptRoot 'output\imdb_etl_full'),
    [switch]$Once,
    [switch]$NoAwake
)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$Host.UI.RawUI.WindowTitle = 'IMDb progress and keep-awake'
$WorkDir = [IO.Path]::GetFullPath($WorkDir)
$samples = [System.Collections.Generic.List[object]]::new()
$guardAttempt = [datetime]::MinValue
$guardError = ''

function Get-RunOwner {
    $lockPath = Join-Path $WorkDir 'active.lock'
    if (-not (Test-Path -LiteralPath $lockPath)) { return $null }
    $owner = Get-Content -LiteralPath $lockPath -Raw -Encoding UTF8 | ConvertFrom-Json
    $process = Get-Process -Id ([int]$owner.pid) -ErrorAction SilentlyContinue
    if ($null -eq $process -or $process.ProcessName -notin @('java','javaw')) { return $null }
    $created = ([DateTimeOffset]$process.StartTime).ToUnixTimeMilliseconds()/1000.0
    if ([math]::Abs($created - [double]$owner.created) -gt 0.02) { return $null }
    return $owner
}

function Test-AwakeGuard($owner) {
    $statePath = Join-Path $WorkDir 'awake_status.json'
    if ($null -eq $owner -or -not (Test-Path -LiteralPath $statePath)) { return $false }
    $state = Get-Content -LiteralPath $statePath -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($state.state -ne 'active' -or [int]$state.spoon_pid -ne [int]$owner.pid) { return $false }
    $guard = Get-Process -Id ([int]$state.pid) -ErrorAction SilentlyContinue
    if ($null -eq $guard -or $guard.ProcessName -notin @('python','pythonw')) { return $false }
    $ageAtStart = (([datetimeoffset]$state.at).LocalDateTime - $guard.StartTime).TotalSeconds
    return ($ageAtStart -ge -1 -and $ageAtStart -le 60)
}

while ($true) {
    try {
        $report = Get-Content -LiteralPath (Join-Path $WorkDir 'latest.json') -Raw -Encoding UTF8 | ConvertFrom-Json
        $clockNow = Get-Date
        $owner = Get-RunOwner
        $awake = Test-AwakeGuard $owner
        if (-not $NoAwake -and $null -ne $owner -and -not $awake -and ($clockNow-$guardAttempt).TotalSeconds -ge 30) {
            $guardAttempt = $clockNow
            try {
                $pythonw = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\task2_page_collection\scrapy\.venv\Scripts\pythonw.exe'))
                $helper = Join-Path $PSScriptRoot 'tools\keep_awake.py'
                if (-not (Test-Path -LiteralPath $pythonw)) { throw '找不到项目的pythonw.exe' }
                Start-Process -FilePath $pythonw -ArgumentList @(('"'+$helper+'"'),'--work',('"'+$WorkDir+'"')) -WindowStyle Hidden | Out-Null
                $guardError = ''
            } catch { $guardError = $_.Exception.Message }
        }
        $samples.Add([PSCustomObject]@{ Time=$clockNow; Rows=[long]$report.committed_rows })
        while ($samples.Count -gt 1 -and ($clockNow-$samples[0].Time).TotalMinutes -gt 5) { $samples.RemoveAt(0) }
        $seconds = ($clockNow-$samples[0].Time).TotalSeconds
        $speed = if ($seconds -ge 20) { ([long]$report.committed_rows-$samples[0].Rows)/$seconds } else { 0 }
        $eta = if ($speed -gt 0) { [TimeSpan]::FromSeconds([long]$report.remaining/$speed).ToString('d\.hh\:mm\:ss') } else { '正在积累速度样本...' }
        $age = [math]::Max(0, ($clockNow-([datetimeoffset]$report.checked_at).LocalDateTime).TotalSeconds)
        $percent = 100.0*[long]$report.committed_rows/[long]$report.total
        $filled = [math]::Min(40,[math]::Max(0,[int][math]::Floor($percent*0.4)))
        $matched = [long]$report.statuses.matched_supporting_evidence+[long]$report.statuses.matched_title_unique
        $ownerText = if ($null -ne $owner) { '运行中，PID '+$owner.pid } elseif ([long]$report.remaining -eq 0) { '已完成' } else { '未确认有运行进程，请检查执行日志' }
        $awakeText = if ($awake) { '已启用，作业结束后自动解除' } elseif ($NoAwake) { '本次仅检查监控输出' } elseif ($null -eq $owner) { '未启用：没有正在运行的作业' } else { '正在启动或等待确认' }
        if (-not $Once) { Clear-Host }
        Write-Host 'IMDb 全量补全 · 进度监控与防自动睡眠' -ForegroundColor Cyan
        Write-Host ('更新时间：{0:yyyy-MM-dd HH:mm:ss}' -f $clockNow)
        Write-Host ('[{0}{1}] {2:N2}%' -f ('#'*$filled),('-'*(40-$filled)),$percent)
        Write-Host ('已完成：{0:N0} / {1:N0} 条；剩余：{2:N0} 条' -f $report.committed_rows,$report.total,$report.remaining)
        Write-Host ('已提交批次：{0}；匹配：{1:N0}；无法识别：{2:N0}' -f $report.last_batch,$matched,$report.statuses.unidentified)
        Write-Host ('补充字段断言：{0:N0}' -f $report.assertions)
        Write-Host ('最近速度：{0:N2} 条/秒；预计剩余（天.时:分:秒）：{1}' -f $speed,$eta)
        Write-Host ('距上次提交：{0:N0} 秒' -f $age)
        Write-Host ('后台作业：'+$ownerText)
        Write-Host ('防自动睡眠：'+$awakeText) -ForegroundColor Green
        if ($guardError) { Write-Host ('防睡眠启动错误：'+$guardError) -ForegroundColor Yellow }
        if ($age -gt 120 -and [long]$report.remaining -gt 0) { Write-Host '最近提交间隔较长，请检查Kitchen日志；不一定代表失败。' -ForegroundColor Yellow }
        Write-Host ''
        Write-Host '此窗口不会启动另一份补全作业。'
        Write-Host '关闭此窗口不影响Kitchen，也不解除运行中的防睡眠保护。'
        Write-Host '仅防止系统自动睡眠，屏幕仍可自动熄灭。'
        Write-Host $WorkDir
        if ([long]$report.remaining -eq 0) { Write-Host '处理已完成。' -ForegroundColor Green; break }
    } catch {
        Write-Host ('暂时无法读取进度：'+$_.Exception.Message) -ForegroundColor Yellow
        Write-Host ('工作目录：'+$WorkDir)
    }
    if ($Once) { break }
    Start-Sleep -Seconds 5
}
if (-not $Once) { Read-Host '按Enter关闭监控' | Out-Null }
