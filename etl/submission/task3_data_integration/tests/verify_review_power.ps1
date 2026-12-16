$ErrorActionPreference='Stop'
. (Join-Path (Split-Path $PSScriptRoot) 'review-power.ps1')
$lease=New-Object ReviewPowerLease
try {
    if(-not $lease.SystemRequired -or -not $lease.ExecutionRequired){throw 'Power requests were not accepted.'}
    $result=@{system_required=$lease.SystemRequired;execution_required=$lease.ExecutionRequired;ac_status=[ReviewPowerLease]::ACStatus()}
    Start-Sleep -Seconds 2
} finally {$lease.Dispose()}
$result.released=(-not $lease.SystemRequired -and -not $lease.ExecutionRequired)
$result | ConvertTo-Json | Set-Content -Encoding UTF8 -LiteralPath (Join-Path (Split-Path $PSScriptRoot) 'output\review_power_test_20261103.json')
$result | ConvertTo-Json
