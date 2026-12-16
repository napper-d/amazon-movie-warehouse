[CmdletBinding()]
param(
    [ValidateRange(0.016667, 24)][double]$Hours = 6,
    [string]$Until = "",
    [ValidateRange(1, 253059)][int]$MaxProducts = 10000,
    [ValidateRange(1, 10000)][double]$ReserveGB = 10,
    [switch]$CheckConfig,
    [switch]$Preflight,
    [switch]$NoKeepAwake
)

$ErrorActionPreference = "Stop"
$task2Dir = $PSScriptRoot
$pythonExe = Join-Path $task2Dir "scrapy\.venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $pythonExe)) { throw "Project Python environment is missing." }
$runtimeDir = Join-Path $task2Dir "output\runtime_tmp"
$logDir = Join-Path $task2Dir "output\overnight"
New-Item -ItemType Directory -Force -Path $runtimeDir, $logDir | Out-Null
$oldTemp = $env:TEMP
$oldTmp = $env:TMP
$oldPythonPath = $env:PYTHONPATH
$oldEncoding = $env:PYTHONIOENCODING
$keepAwakeActive = $false
$exitCode = 1
try {
    $env:TEMP = $runtimeDir
    $env:TMP = $runtimeDir
    $env:PYTHONPATH = Join-Path $task2Dir "scrapy\amazon_pages"
    $env:PYTHONIOENCODING = "utf-8"
    $pythonArgs = @("-u", "-m", "amazon_pages.utils.overnight", "--hours", $Hours.ToString([Globalization.CultureInfo]::InvariantCulture),
        "--max-products", "$MaxProducts", "--reserve-gb", $ReserveGB.ToString([Globalization.CultureInfo]::InvariantCulture))
    if ($Until) { $pythonArgs += @("--until", $Until) }
    if ($CheckConfig) { $pythonArgs += "--check-config" }
    if ($Preflight) { $pythonArgs += "--preflight" }
    if (-not ($CheckConfig -or $Preflight -or $NoKeepAwake)) {
        if (-not ("Hw1NightPower" -as [type])) {
            Add-Type -TypeDefinition @'
using System.Runtime.InteropServices;
public static class Hw1NightPower {
    [DllImport("kernel32.dll")]
    public static extern uint SetThreadExecutionState(uint flags);
}
'@
        }
        if ([Hw1NightPower]::SetThreadExecutionState([uint32]2147483649) -eq 0) {
            throw "Unable to request temporary system sleep prevention."
        }
        $keepAwakeActive = $true
    }
    $consolePath = Join-Path $logDir ("console_" + (Get-Date -Format "yyyyMMdd_HHmmss") + "_" + [Guid]::NewGuid().ToString("N").Substring(0,8) + ".log")
    Write-Host "Console log: $consolePath"
    Write-Host "Keep this terminal open. Stop through the STOP file described in the guide."
    & $pythonExe @pythonArgs 2>&1 | Tee-Object -FilePath $consolePath
    $exitCode = $LASTEXITCODE
}
finally {
    if ($keepAwakeActive) { [void][Hw1NightPower]::SetThreadExecutionState([uint32]2147483648) }
    $env:TEMP = $oldTemp
    $env:TMP = $oldTmp
    $env:PYTHONPATH = $oldPythonPath
    $env:PYTHONIOENCODING = $oldEncoding
}
Write-Host "Collector exit code: $exitCode. Inspect output/overnight/latest.json and the batch report."
exit $exitCode
