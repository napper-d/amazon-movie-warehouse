param(
    [ValidateSet('Install','Start','Check','Status','Stop','Config','Watch')][string]$Action = 'Start',
    [string]$RuntimeConfig = '',
    [ValidateRange(0.016667,24)][double]$Hours = 10,
    [ValidateRange(1,253059)][int]$MaxProducts = 10000,
    [ValidateRange(1,10000)][double]$ReserveGB = 10,
    [switch]$NoFollow,
    [ValidateRange(1,60)][int]$WatchInterval = 30,
    [ValidateSet('config','serial','pipeline')][string]$ExecutionMode = 'config',
    [switch]$SelectExecutionMode
)
$ErrorActionPreference = 'Stop'
$python = Join-Path $PSScriptRoot 'scrapy\.venv\Scripts\python.exe'
$oldPath = $env:PYTHONPATH
$oldEncoding = $env:PYTHONIOENCODING
$oldConsoleEncoding = [Console]::OutputEncoding
try {
    $env:PYTHONPATH = Join-Path $PSScriptRoot 'scrapy\amazon_pages'
    $env:PYTHONIOENCODING = 'utf-8'
    [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
    if ($SelectExecutionMode -and $Action -eq 'Start') {
        Write-Host '请选择本次采集模式：'
        Write-Host '  1. 串行 serial（默认）'
        Write-Host '  2. 流水线 pipeline（上一页入库与下一页加载重叠）'
        Write-Host '  0. 退出，不启动'
        Write-Host '已有采集运行时仅连接日志，本次选择不会覆盖它。'
        while ($true) {
            $choice = Read-Host '输入 1 / 2 / 0，直接回车选择串行'
            if ($null -eq $choice) { throw 'No interactive input available' }
            $choice = $choice.Trim()
            if ($choice -eq '0') { exit 0 }
            if ($choice -in @('','1')) { $ExecutionMode = 'serial'; break }
            if ($choice -eq '2') { $ExecutionMode = 'pipeline'; break }
            Write-Host '请输入 1、2 或 0。'
        }
    }
    $arguments = @('-u','-m','amazon_pages.utils.windows_runtime',$Action.ToLowerInvariant(),
        '--hours',$Hours.ToString([Globalization.CultureInfo]::InvariantCulture),
        '--max-products',"$MaxProducts",'--reserve-gb',$ReserveGB.ToString([Globalization.CultureInfo]::InvariantCulture))
    if ($RuntimeConfig) { $arguments += @('--runtime', $RuntimeConfig) }
    if ($ExecutionMode -ne 'config') { $arguments += @('--execution-mode', $ExecutionMode) }
    if ($Action -in @('Start','Check')) {
        Write-Host '[准备] 核验配置、恢复已确认属于本项目的数据库托管，再检查采集条件。'
        Write-Host '[说明] 数据库和采集在无窗口后台任务中运行；本终端只用于启动与显示日志。'
    }
    if ($Action -eq 'Watch') { $arguments += @('--watch-interval', "$WatchInterval") }
    & $python @arguments
    $result = $LASTEXITCODE
    if ($result -eq 0 -and $Action -eq 'Start' -and -not $NoFollow) {
        $watchArguments = @('-u','-m','amazon_pages.utils.windows_runtime','watch','--watch-interval',"$WatchInterval")
        if ($RuntimeConfig) { $watchArguments += @('--runtime', $RuntimeConfig) }
        & $python @watchArguments
        $result = $LASTEXITCODE
    }
    if ($result -ne 0 -and $Action -in @('Start','Check')) {
        Write-Host '[本次未提交新采集] 请查看上面的 failed 原因。来源验证暂停不会被数据库恢复自动清除。'
        Write-Host '[查看] 可执行 -Action Watch 查看中文状态，或 -Action Status 查看完整JSON。'
    }
} finally {
    $env:PYTHONPATH = $oldPath
    $env:PYTHONIOENCODING = $oldEncoding
    [Console]::OutputEncoding = $oldConsoleEncoding
}
exit $result
