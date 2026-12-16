param(
    [string]$RuntimeConfig = '',
    [ValidateRange(1,300)][int]$WaitSeconds = 300,
    [ValidateRange(60,1800)][int]$Budget = 900,
    [ValidateRange(1,10000)][double]$ReserveGB = 10
)
$ErrorActionPreference = 'Stop'
$python = Join-Path $PSScriptRoot 'scrapy\.venv\Scripts\python.exe'
$oldPath = $env:PYTHONPATH
$oldEncoding = $env:PYTHONIOENCODING
$oldConsoleEncoding = [Console]::OutputEncoding
$result = 1
try {
    $env:PYTHONPATH = Join-Path $PSScriptRoot 'scrapy\amazon_pages'
    $env:PYTHONIOENCODING = 'utf-8'
    [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
    $arguments = @('-u','-m','amazon_pages.utils.source_review',
        '--wait-seconds',"$WaitSeconds",'--budget',"$Budget",'--reserve-gb',
        $ReserveGB.ToString([Globalization.CultureInfo]::InvariantCulture))
    if ($RuntimeConfig) { $arguments += @('--runtime', $RuntimeConfig) }
    & $python @arguments
    $result = $LASTEXITCODE
} finally {
    $env:PYTHONPATH = $oldPath
    $env:PYTHONIOENCODING = $oldEncoding
    [Console]::OutputEncoding = $oldConsoleEncoding
}
exit $result
