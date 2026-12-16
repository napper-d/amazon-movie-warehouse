param(
    [ValidateSet('pilot','full')][string]$Mode = 'pilot',
    [int]$MaxBatches = 0,
    [int]$InputLimit = 0,
    [string]$WorkDir = '',
    [string]$SourceWork = '',
    [string]$PdiHome = 'D:\download\pdi-ce-11.0.0.0-SNAPSHOT\data-integration'
)
$ErrorActionPreference = 'Stop'
if ($MaxBatches -lt 0 -or $InputLimit -lt 0) { throw 'Limits must be nonnegative.' }
$taskRoot = $PSScriptRoot
if (-not $WorkDir) { $WorkDir = Join-Path $taskRoot 'output\retrieval_opt1000_20261101' }
if (-not $SourceWork) { $SourceWork = Join-Path $taskRoot 'output\full_v6' }
$WorkDir = [IO.Path]::GetFullPath($WorkDir)
$SourceWork = [IO.Path]::GetFullPath($SourceWork)
$env:PENTAHO_JAVA_HOME = 'C:\Program Files\Eclipse Adoptium\jdk-17.0.20.101-hotspot'
$env:KETTLE_HOME = Join-Path $taskRoot 'output\pdi_home'
$env:PENTAHO_METASTORE_FOLDER = Join-Path $env:KETTLE_HOME 'metastore'
$env:PYTHONUTF8 = '1'
New-Item -ItemType Directory -Force -Path $env:KETTLE_HOME,$env:PENTAHO_METASTORE_FOLDER,$WorkDir | Out-Null
$pythonExe = Join-Path (Split-Path -Parent $taskRoot) 'task2_page_collection\scrapy\.venv\Scripts\python.exe'
$jobFile = Join-Path $taskRoot 'etl\cache_test\retrieval_optimization.kjb'
$logPath = Join-Path $WorkDir ('kitchen_' + (Get-Date -Format 'yyyyMMdd_HHmmss') + '.log')
# Keep the bundled logger configuration, with its files inside the work folder.
# The installed PDI directory may be read-only to this execution environment.
$loggingPath = Join-Path $WorkDir 'log4j2.xml'
[xml]$loggingConfig = Get-Content -LiteralPath (Join-Path $PdiHome 'classes\log4j2.xml') -Raw
foreach ($appender in $loggingConfig.SelectNodes('//*[@fileName]')) {
    $appender.SetAttribute('fileName', (Join-Path $WorkDir ([IO.Path]::GetFileName($appender.GetAttribute('fileName')))))
    if ($appender.HasAttribute('filePattern')) {
        $appender.SetAttribute('filePattern', (Join-Path $WorkDir ([IO.Path]::GetFileName($appender.GetAttribute('filePattern')))))
    }
}
$loggingConfig.Save($loggingPath)
$spoonSource = Get-Content -LiteralPath (Join-Path $PdiHome 'Spoon.bat') -Raw
$javaOpens = [regex]::Matches($spoonSource, '--add-opens=[^"\s]+') | ForEach-Object { $_.Value } | Select-Object -Unique
$javaArgs = @($javaOpens) + @('-Xms128m','-Xmx768m',"-Dlog4j2.configurationFile=$loggingPath","-DKETTLE_HOME=$env:KETTLE_HOME","-DPENTAHO_METASTORE_FOLDER=$env:PENTAHO_METASTORE_FOLDER",'-Djava.locale.providers=COMPAT,SPI','-Djava.library.path=libswt\win64;native-lib\win64;..\native-lib\win64','-jar','launcher\launcher.jar','-lib','..\libswt\win64;native-lib\win64;..\native-lib\win64','-main','org.pentaho.di.kitchen.Kitchen',"/file:$jobFile",'/level:Basic','/maxloglines:5000','/maxlogtimeout:10',"/param:MODE=$Mode","/param:WORK_DIR=$WorkDir","/param:MAX_BATCHES=$MaxBatches","/param:INPUT_LIMIT=$InputLimit","/param:SOURCE_WORK=$SourceWork","/param:PYTHON_EXE=$pythonExe","/param:TASK_ROOT=$taskRoot")
Push-Location -LiteralPath $PdiHome
try {
    & (Join-Path $env:PENTAHO_JAVA_HOME 'bin\java.exe') @javaArgs *> $logPath
    $taskExitCode = $LASTEXITCODE
} finally { Pop-Location }
Get-Content -LiteralPath $logPath -Tail 45
Write-Host "Log: $logPath"
exit $taskExitCode
