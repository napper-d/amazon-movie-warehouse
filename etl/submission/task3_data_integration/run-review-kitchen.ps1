param(
    [ValidateSet('pilot','full')][string]$Mode='full',
    [string]$WorkDir='', [string]$SourceWork='',
    [int]$BatchRows=10000,[int]$BatchMiB=16,[int]$MaxRecordMiB=16,
    [double]$MinFreeGB=8,[int]$MaxBatches=0,
    [int]$CacheMiB=1024,[int]$WalPages=8192,
    [string]$PdiHome='D:\download\pdi-ce-11.0.0.0-SNAPSHOT\data-integration',
    [switch]$CheckOnly,[switch]$DetailedLog
)
$ErrorActionPreference='Stop'
if($BatchRows -lt 1 -or $BatchRows -gt 50000 -or $BatchMiB -lt 1 -or $BatchMiB -gt 64 -or $MaxRecordMiB -lt 1 -or $MaxRecordMiB -gt 64 -or $MinFreeGB -lt 0 -or $MaxBatches -lt 0){throw 'Invalid batch/storage limits.'}
if($CacheMiB -lt 16 -or $CacheMiB -gt 8192 -or $WalPages -lt 256 -or $WalPages -gt 65536){throw 'Invalid cache/WAL limits.'}
$taskRoot=$PSScriptRoot
if(-not $WorkDir){$WorkDir=Join-Path $taskRoot "output\review_clean_v2_$Mode"}
if(-not $SourceWork){if($Mode -eq 'pilot'){$SourceWork=Join-Path $taskRoot 'output\entity_merge_verification\kitchen_collections_v2'}else{$SourceWork=Join-Path $taskRoot 'output\entity_merge_full'}}
$WorkDir=[IO.Path]::GetFullPath($WorkDir);$SourceWork=[IO.Path]::GetFullPath($SourceWork)
$pythonExe=Join-Path (Split-Path $taskRoot) 'task2_page_collection\scrapy\.venv\Scripts\python.exe'
$helper=Join-Path $taskRoot 'tools\review_clean_etl.py'
$env:PYTHONUTF8='1'
$env:REVIEW_BATCH_ROWS=$BatchRows.ToString();$env:REVIEW_BATCH_MIB=$BatchMiB.ToString()
$env:REVIEW_MAX_RECORD_MIB=$MaxRecordMiB.ToString();$env:REVIEW_MIN_FREE_GB=$MinFreeGB.ToString([Globalization.CultureInfo]::InvariantCulture)
$env:REVIEW_CACHE_MIB=$CacheMiB.ToString();$env:REVIEW_WAL_PAGES=$WalPages.ToString()
$common=@('--work',$WorkDir,'--mode',$Mode)
$env:REVIEW_CONNECTION_WORK=$WorkDir
if(Test-Path -LiteralPath (Join-Path $WorkDir 'maintenance.flag')){throw 'Review checkpoint maintenance in progress. Do not start another job.'}
& $pythonExe $helper check @common
if($LASTEXITCODE -ne 0){throw 'Prerequisite failed. No review ETL was started.'}
$lockPath=Join-Path $WorkDir 'active.lock'
function Assert-NoReviewProcess {
    if(Test-Path -LiteralPath $lockPath){
        $lock=Get-Content -Raw -Encoding UTF8 -LiteralPath $lockPath | ConvertFrom-Json
        if($lock.workflow -ne 'review-clean-etl-v2'){throw 'Unknown lock. Inspect before proceeding.'}
        $desktop=Get-CimInstance Win32_Process -Filter ("ProcessId="+[int]$lock.owner_pid)
        if($desktop){
            $owner=Get-Process -Id ([int]$lock.owner_pid)
            $created=$owner.StartTime.ToUniversalTime().ToFileTimeUtc().ToString()
            if((-not $lock.owner_created) -or $created -eq [string]$lock.owner_created){throw 'A review coordinator is alive; do not start another copy.'}
        }
    }
    # A dead launcher does not prove that its Kitchen/Python child has exited.
    $normalized=$WorkDir.Replace('/','\').ToLowerInvariant()
    foreach($proc in (Get-CimInstance Win32_Process -Filter "Name='java.exe' OR Name='python.exe' OR Name='pythonw.exe'")){
        $line=[string]$proc.CommandLine
        if($line -match 'review_clean_etl\.py|review_clean\.kjb'){
            if($line.Replace('/','\').ToLowerInvariant().Contains($normalized)){throw "Review process $($proc.ProcessId) still exists (created $($proc.CreationDate)); inspect it before recovery."}
        }
    }
}
Assert-NoReviewProcess
if($CheckOnly){Write-Host 'Read-only checks passed. No Kitchen job started.';exit 0}
New-Item -ItemType Directory -Force -Path $WorkDir | Out-Null
$guard=$null
$powerRequest=$null
try {
    # OS file handle excludes coordinators across Windows sessions; never unlink this file.
    $guard=[IO.File]::Open((Join-Path $WorkDir 'coordinator.guard'),[IO.FileMode]::OpenOrCreate,[IO.FileAccess]::ReadWrite,[IO.FileShare]::None)
    if(Test-Path -LiteralPath (Join-Path $WorkDir 'maintenance.flag')){throw 'Checkpoint maintenance in progress.'}
    Assert-NoReviewProcess
    if(Test-Path -LiteralPath $lockPath){Remove-Item -LiteralPath $lockPath}
    $env:REVIEW_SESSION_TOKEN=[Guid]::NewGuid().ToString('N')
    $env:REVIEW_OWNER_PID=$PID.ToString()
    $env:REVIEW_OWNER_CREATED=(Get-Process -Id $PID).StartTime.ToUniversalTime().ToFileTimeUtc().ToString()
    $env:PENTAHO_JAVA_HOME='C:\Program Files\Eclipse Adoptium\jdk-17.0.20.101-hotspot'
    $env:KETTLE_HOME=Join-Path $taskRoot 'output\review_pdi_home'
    $env:PENTAHO_METASTORE_FOLDER=Join-Path $env:KETTLE_HOME 'metastore'
    New-Item -ItemType Directory -Force -Path $env:KETTLE_HOME,$env:PENTAHO_METASTORE_FOLDER | Out-Null
    . (Join-Path $taskRoot 'review-power.ps1')
    $powerRequest=New-Object ReviewPowerLease
    $powerState=@{state='active';pid=$PID;created=$env:REVIEW_OWNER_CREATED;system_required=$powerRequest.SystemRequired;execution_required=$powerRequest.ExecutionRequired;ac_status=[ReviewPowerLease]::ACStatus();checked_at=[DateTime]::UtcNow.ToString('o')}
    $powerState | ConvertTo-Json | Set-Content -Encoding UTF8 -LiteralPath (Join-Path $WorkDir 'power_request.json')
    Write-Host "Power requests accepted: System=$($powerRequest.SystemRequired) Execution=$($powerRequest.ExecutionRequired) AC=$($powerState.ac_status)"
    if($powerState.ac_status -ne 1){Write-Warning 'Connect AC power: Modern Standby may expire power requests on battery.'}
    $loggingPath=Join-Path $WorkDir 'log4j2.xml'
    $fileLevel='WARN';$kitchenLevel='Minimal'
    if($DetailedLog){$fileLevel='INFO';$kitchenLevel='Basic'}
    $pdiLog=[Security.SecurityElement]::Escape((Join-Path $WorkDir 'pdi.log'))
    $pdiPattern=[Security.SecurityElement]::Escape((Join-Path $WorkDir 'pdi.%i.log.gz'))
    $logging=@"
<?xml version="1.0" encoding="UTF-8"?>
<Configuration status="ERROR"><Appenders>
<Console name="console"><ThresholdFilter level="ERROR"/><PatternLayout charset="UTF-8" pattern="%d %-5p %m%n"/></Console>
<RollingFile name="file" fileName="$pdiLog" filePattern="$pdiPattern">
<PatternLayout charset="UTF-8" pattern="%d{yyyy-MM-dd HH:mm:ss.SSS} %-5p %m%n"/>
<Policies><SizeBasedTriggeringPolicy size="16 MB"/></Policies><DefaultRolloverStrategy max="4"/>
</RollingFile></Appenders><Loggers>
<Logger name="org.pentaho.di.job.Job" level="$fileLevel" additivity="false"><AppenderRef ref="file"/></Logger>
<Logger name="org.pentaho.di.trans.Trans" level="$fileLevel" additivity="false"><AppenderRef ref="file"/></Logger>
<Root level="ERROR"><AppenderRef ref="console"/><AppenderRef ref="file"/></Root>
</Loggers></Configuration>
"@
    [IO.File]::WriteAllText($loggingPath,$logging,(New-Object Text.UTF8Encoding($false)))
    $spoon=Get-Content -Raw -LiteralPath (Join-Path $PdiHome 'Spoon.bat')
    $opens=[regex]::Matches($spoon,'--add-opens=[^"\s]+') | ForEach-Object {$_.Value} | Select-Object -Unique
    $executed=0
    Write-Host 'Keep this job window OPEN. Monitoring windows can be closed.'
    while($true){
        if(Test-Path -LiteralPath (Join-Path $WorkDir 'stop_after_batch.flag')){Write-Host 'Operator stop flag exists. Remove it only after the job has stopped, then reopen this entry.';break}
        $before=0
        if(Test-Path -LiteralPath (Join-Path $WorkDir 'reviews.sqlite')){
            $state=& $pythonExe $helper status @common
            if($LASTEXITCODE -ne 0){throw 'Could not read the authoritative checkpoint.'}
            $s=$state | ConvertFrom-Json
            if($s.complete){Write-Host 'Review cleaning and mapping are complete.';break}
            $before=[int]$s.batch_no
        }
        $window=200
        if($MaxBatches -gt 0){$window=[Math]::Min(200,$MaxBatches-$executed);if($window -le 0){break}}
        $log=Join-Path $WorkDir ('kitchen_'+(Get-Date -Format 'yyyyMMdd_HHmmss_fff')+'.log')
        $javaArgs=@($opens)+@('-Xms128m','-Xmx512m','-Dfile.encoding=UTF-8',"-Dlog4j2.configurationFile=$loggingPath","-DKETTLE_HOME=$env:KETTLE_HOME","-DPENTAHO_METASTORE_FOLDER=$env:PENTAHO_METASTORE_FOLDER",'-Djava.locale.providers=COMPAT,SPI','-Djava.library.path=libswt\win64;native-lib\win64;..\native-lib\win64','-jar','launcher\launcher.jar','-lib','..\libswt\win64;native-lib\win64;..\native-lib\win64','-main','org.pentaho.di.kitchen.Kitchen',"/file:$(Join-Path $taskRoot 'etl\review_clean.kjb')","/level:$kitchenLevel",'/maxloglines:5000','/maxlogtimeout:10',"/param:MODE=$Mode","/param:WORK_DIR=$WorkDir","/param:SOURCE_WORK=$SourceWork",'/param:PHASE=clean',"/param:MAX_BATCHES=$window",'/param:INPUT_LIMIT=0',"/param:PYTHON_EXE=$pythonExe","/param:TASK_ROOT=$taskRoot")
        Write-Host "Kitchen log: $log"
        Push-Location -LiteralPath $PdiHome
        try{$ErrorActionPreference='Continue';& (Join-Path $env:PENTAHO_JAVA_HOME 'bin\java.exe') @javaArgs *> $log;$jobExit=$LASTEXITCODE}finally{$ErrorActionPreference='Stop';Pop-Location}
        Get-Content -LiteralPath $log -Tail 8
        if($jobExit -ne 0){
            $errorLog=Join-Path $WorkDir 'pdi.log'
            if(Test-Path -LiteralPath $errorLog){Get-Content -Encoding UTF8 -LiteralPath $errorLog -Tail 40}
            throw "Kitchen stopped ($jobExit). Any committed results remain in reviews.sqlite. Logs: $log ; $errorLog"
        }
        $state=& $pythonExe $helper status @common
        if($LASTEXITCODE -ne 0){throw 'Could not read the authoritative checkpoint.'}
        $s=$state | ConvertFrom-Json
        $executed+=[int]$s.batch_no-$before
        Write-Host "Stage=$($s.stage) Cleaned=$($s.processed)/$($s.total) Mapped=$($s.mapped) Logical=$($s.logical_count)"
        if($s.complete){break}
        if([int]$s.batch_no -eq $before){throw 'No progress; inspect the checkpoint and log.'}
    }
} finally {
    if($powerRequest){
        $powerRequest.Dispose()
        $powerState.system_required=$powerRequest.SystemRequired;$powerState.execution_required=$powerRequest.ExecutionRequired
        $powerState.state='released';$powerState.checked_at=[DateTime]::UtcNow.ToString('o')
        $powerState | ConvertTo-Json | Set-Content -Encoding UTF8 -LiteralPath (Join-Path $WorkDir 'power_request.json')
    }
    if($guard){
        if(Test-Path -LiteralPath $lockPath){
            $owned=Get-Content -Raw -Encoding UTF8 -LiteralPath $lockPath | ConvertFrom-Json
            if($owned.token -eq $env:REVIEW_SESSION_TOKEN){Remove-Item -LiteralPath $lockPath}
        }
        $guard.Dispose()
    }
}
