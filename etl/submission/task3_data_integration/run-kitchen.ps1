param(
    [ValidateSet('fixture','postgres','sandbox')][string]$Mode = 'fixture',
    [int]$MaxBatches = 1,
    [int]$InputLimit = 100,
    [ValidateRange(1,8)][int]$Workers = 8,
    [string]$WorkDir = '',
    [string]$JobFile = '',
    [string]$PdiHome = 'D:\download\pdi-ce-11.0.0.0-SNAPSHOT\data-integration'
)
$ErrorActionPreference = 'Stop'
if ($MaxBatches -lt 0) { throw 'MaxBatches must be >= 0.' }
$taskRoot = $PSScriptRoot
if (-not $WorkDir) {
    if ($Mode -eq 'sandbox') { $WorkDir = Join-Path $taskRoot 'output\pilot1000_v6' }
    elseif ($Mode -eq 'postgres' -and $InputLimit -eq 0) { $WorkDir = Join-Path $taskRoot 'output\full_v6' }
    else { $WorkDir = Join-Path $taskRoot "output\kitchen_${Mode}_v6" }
}
$env:PENTAHO_JAVA_HOME = 'C:\Program Files\Eclipse Adoptium\jdk-17.0.20.101-hotspot'
$env:KETTLE_HOME = Join-Path $taskRoot 'output\pdi_home'
$env:PENTAHO_METASTORE_FOLDER = Join-Path $env:KETTLE_HOME 'metastore'
$env:PYTHONUTF8 = '1'
New-Item -ItemType Directory -Force -Path $env:KETTLE_HOME,$env:PENTAHO_METASTORE_FOLDER,$WorkDir | Out-Null
$pythonExe = Join-Path (Split-Path -Parent $taskRoot) 'task2_page_collection\scrapy\.venv\Scripts\python.exe'
if (-not $JobFile) {
    $JobFile = Join-Path $taskRoot 'etl\task3_staging.kjb'
    if ($Mode -eq 'sandbox') { $JobFile = Join-Path $taskRoot 'etl\task3_pilot1000.kjb' }
    elseif ($Mode -eq 'postgres' -and $InputLimit -eq 0) { $JobFile = Join-Path $taskRoot 'etl\task3_full_v6.kjb' }
}
$logPath = Join-Path $WorkDir ('kitchen_' + (Get-Date -Format 'yyyyMMdd_HHmmss') + '.log')
# Use the same bundled launcher as Kitchen.bat, with native argument passing.
# Spoon.bat's SHIFT loop splits unquoted '=' parameters on Windows.
$spoonSource = Get-Content -LiteralPath (Join-Path $PdiHome 'Spoon.bat') -Raw
$javaOpens = [regex]::Matches($spoonSource, '--add-opens=[^"\s]+') | ForEach-Object { $_.Value } | Select-Object -Unique
$javaArgs = @($javaOpens) + @('-Xms128m','-Xmx768m',"-DKETTLE_HOME=$env:KETTLE_HOME","-DPENTAHO_METASTORE_FOLDER=$env:PENTAHO_METASTORE_FOLDER",'-Djava.locale.providers=COMPAT,SPI','-Djava.library.path=libswt\win64;native-lib\win64;..\native-lib\win64','-jar','launcher\launcher.jar','-lib','..\libswt\win64;native-lib\win64;..\native-lib\win64','-main','org.pentaho.di.kitchen.Kitchen',"/file:$jobFile",'/level:Basic','/maxloglines:5000','/maxlogtimeout:10',"/param:MODE=$Mode","/param:WORK_DIR=$WorkDir","/param:MAX_BATCHES=$MaxBatches","/param:INPUT_LIMIT=$InputLimit","/param:WORKERS=$Workers","/param:PYTHON_EXE=$pythonExe","/param:TASK_ROOT=$taskRoot")
Push-Location -LiteralPath $PdiHome
try {
    & (Join-Path $env:PENTAHO_JAVA_HOME 'bin\java.exe') @javaArgs *> $logPath
    $taskExitCode = $LASTEXITCODE
} finally { Pop-Location }
Get-Content -LiteralPath $logPath -Tail 55
Write-Host "Log: $logPath"
exit $taskExitCode
