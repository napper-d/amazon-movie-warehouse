param(
    [ValidateSet('pilot','full')][string]$Mode='full',
    [int]$MaxBatches=0,
    [string]$WorkDir='',
    [string]$SourceWork='',
    [string]$PdiHome='D:\download\pdi-ce-11.0.0.0-SNAPSHOT\data-integration',
    [switch]$CheckOnly,
    [string]$TaskConfig='',
    [string]$TaskId=''
)
$ErrorActionPreference='Stop'
if($MaxBatches -lt 0){throw 'MaxBatches must be nonnegative.'}
$taskRoot=$PSScriptRoot
$incremental=$false
if($TaskConfig){
    $TaskConfig=[IO.Path]::GetFullPath($TaskConfig)
    $catalog=Get-Content -LiteralPath $TaskConfig -Raw -Encoding UTF8 | ConvertFrom-Json
    if(-not $TaskId){$TaskId=$catalog.active_task}
    $selected=@($catalog.tasks | Where-Object {$_.id -eq $TaskId})
    if($selected.Count -ne 1 -or $selected[0].mode -ne 'incremental'){throw 'Expected one incremental merge configuration.'}
    $selected=$selected[0];$incremental=$true;$Mode='full'
    $WorkDir=$selected.work_dir;$SourceWork=$selected.source_work
    if(-not [IO.Path]::IsPathRooted($WorkDir)){$WorkDir=Join-Path $taskRoot $WorkDir}
    if(-not [IO.Path]::IsPathRooted($SourceWork)){$SourceWork=Join-Path $taskRoot $SourceWork}
    $env:MERGE_TASK_CONFIG=$TaskConfig;$env:MERGE_TASK_ID=$TaskId
}
if(-not $WorkDir){$WorkDir=Join-Path $taskRoot "output\entity_merge_$Mode"}
if(-not $SourceWork){if($Mode -eq 'pilot'){$SourceWork=Join-Path $taskRoot 'output\recordlinkage_enriched1000_20261101'}else{$SourceWork=Join-Path $taskRoot 'output\imdb_etl_full'}}
$WorkDir=[IO.Path]::GetFullPath($WorkDir);$SourceWork=[IO.Path]::GetFullPath($SourceWork)
$pythonExe=Join-Path $taskRoot '.venv-recordlinkage-demo\Scripts\python.exe'
$helper=Join-Path $taskRoot 'tools\entity_merge_etl.py'
if($incremental){$helper=Join-Path $taskRoot 'tools\merge_incremental.py'}
$env:PYTHONUTF8='1'
& $pythonExe $helper check --work $WorkDir --mode $Mode --source-work $SourceWork --phase input
if($LASTEXITCODE -ne 0){throw 'Input prerequisite failed; no integration job started.'}
$lockPath=Join-Path $WorkDir 'active.lock'
if(Test-Path -LiteralPath $lockPath){
    $lock=Get-Content -Raw -Encoding UTF8 -LiteralPath $lockPath | ConvertFrom-Json
    if($lock.workflow -ne 'entity-merge-etl-v1'){throw 'Unknown lock; inspect it manually.'}
    # Desktop process inventory is authoritative here. Access errors stop the launch.
    $process=Get-CimInstance Win32_Process -Filter ("ProcessId="+[int]$lock.owner_pid)
    if($process){
        $running=Get-Process -Id ([int]$lock.owner_pid)
        $created=$running.StartTime.ToUniversalTime().ToFileTimeUtc().ToString()
        if((-not $lock.owner_created) -or $created -eq [string]$lock.owner_created){throw 'An integration coordinator is still alive. Do not start another copy.'}
    }
    if(-not $CheckOnly){Remove-Item -LiteralPath $lockPath}
}
if($CheckOnly){Write-Host 'Read-only preflight passed. No Kitchen job started.';exit 0}
$digest=[BitConverter]::ToString([Security.Cryptography.SHA256]::Create().ComputeHash([Text.Encoding]::UTF8.GetBytes($WorkDir.ToLowerInvariant()))).Replace('-','')
$mutex=New-Object Threading.Mutex($false,('Local\EntityMerge_'+$digest))
$held=$false
$worker=$null
try {
    try{$held=$mutex.WaitOne(0)}catch [Threading.AbandonedMutexException] {$held=$true}
    if(-not $held){throw 'Another launcher owns this output directory.'}
    $env:MERGE_SESSION_TOKEN=[Guid]::NewGuid().ToString('N')
    $env:MERGE_OWNER_PID=$PID.ToString()
    $env:MERGE_OWNER_CREATED=(Get-Process -Id $PID).StartTime.ToUniversalTime().ToFileTimeUtc().ToString()
    $env:PENTAHO_JAVA_HOME='C:\Program Files\Eclipse Adoptium\jdk-17.0.20.101-hotspot'
    $env:KETTLE_HOME=Join-Path $taskRoot 'output\merge_pdi_home'
    $env:PENTAHO_METASTORE_FOLDER=Join-Path $env:KETTLE_HOME 'metastore'
    New-Item -ItemType Directory -Force -Path $WorkDir,$env:KETTLE_HOME,$env:PENTAHO_METASTORE_FOLDER | Out-Null
    $env:MERGE_PIPE=[string]::Format('{0}{0}.{0}pipe{0}entity_merge_{1}',[char]92,$env:MERGE_SESSION_TOKEN)
    $env:MERGE_WORK_DIR=$WorkDir
    $env:MERGE_WORKER_READY=Join-Path $WorkDir ('worker_'+$env:MERGE_SESSION_TOKEN+'.ready.json')
    $env:MERGE_WORKER_STOP=Join-Path $WorkDir ('worker_'+$env:MERGE_SESSION_TOKEN+'.stop')
    $workerScript=Join-Path $taskRoot 'tools\entity_merge_worker.py'
    $workerArgs=@('"'+$workerScript+'"')
    if($incremental){$workerScript=Join-Path $taskRoot 'tools\merge_incremental.py';$workerArgs=@('"'+$workerScript+'"','worker')}
    $worker=Start-Process -FilePath $pythonExe -ArgumentList $workerArgs -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $WorkDir 'worker_stdout.log') -RedirectStandardError (Join-Path $WorkDir 'worker_stderr.log')
    $workerDeadline=(Get-Date).AddSeconds(120)
    while(-not (Test-Path -LiteralPath $env:MERGE_WORKER_READY)){
        if($worker.HasExited -or (Get-Date) -gt $workerDeadline){throw 'Merge worker startup failed; inspect worker_stderr.log.'}
        Start-Sleep -Milliseconds 250
    }
    & $pythonExe (Join-Path $taskRoot 'tools\entity_merge_client.py') --ping
    if($LASTEXITCODE -ne 0){throw 'Worker connection failed before Kitchen startup.'}
    Add-Type -TypeDefinition 'using System; using System.Runtime.InteropServices; public static class MergeAwake { [DllImport("kernel32.dll")] public static extern uint SetThreadExecutionState(uint flags); }'
    [MergeAwake]::SetThreadExecutionState(2147483649) | Out-Null
    $loggingPath=Join-Path $WorkDir 'log4j2.xml'
    [xml]$logging=Get-Content -Raw -LiteralPath (Join-Path $PdiHome 'classes\log4j2.xml')
    foreach($appender in $logging.SelectNodes('//*[@fileName]')){
        $appender.SetAttribute('fileName',(Join-Path $WorkDir ([IO.Path]::GetFileName($appender.GetAttribute('fileName')))))
        if($appender.HasAttribute('filePattern')){$appender.SetAttribute('filePattern',(Join-Path $WorkDir ([IO.Path]::GetFileName($appender.GetAttribute('filePattern')))))}
    }
    $logging.Save($loggingPath)
    $spoon=Get-Content -Raw -LiteralPath (Join-Path $PdiHome 'Spoon.bat')
    $opens=[regex]::Matches($spoon,'--add-opens=[^"\s]+') | ForEach-Object {$_.Value} | Select-Object -Unique
    foreach($phaseName in @('input','movie','person')){
        $log=Join-Path $WorkDir ('kitchen_'+$phaseName+'_'+(Get-Date -Format 'yyyyMMdd_HHmmss')+'.log')
        $javaArgs=@($opens)+@('-Xms128m','-Xmx768m',"-Dlog4j2.configurationFile=$loggingPath","-DKETTLE_HOME=$env:KETTLE_HOME","-DPENTAHO_METASTORE_FOLDER=$env:PENTAHO_METASTORE_FOLDER",'-Djava.locale.providers=COMPAT,SPI','-Djava.library.path=libswt\win64;native-lib\win64;..\native-lib\win64','-jar','launcher\launcher.jar','-lib','..\libswt\win64;native-lib\win64;..\native-lib\win64','-main','org.pentaho.di.kitchen.Kitchen',"/file:$(Join-Path $taskRoot 'etl\entity_merge.kjb')",'/level:Basic','/maxloglines:5000','/maxlogtimeout:10',"/param:MODE=$Mode","/param:WORK_DIR=$WorkDir","/param:SOURCE_WORK=$SourceWork","/param:PHASE=$phaseName","/param:MAX_BATCHES=$MaxBatches",'/param:INPUT_LIMIT=0',"/param:PYTHON_EXE=$pythonExe","/param:TASK_ROOT=$taskRoot")
        Write-Host "Phase: $phaseName  Log: $log"
        Push-Location -LiteralPath $PdiHome
        try{& (Join-Path $env:PENTAHO_JAVA_HOME 'bin\java.exe') @javaArgs *> $log;$jobExit=$LASTEXITCODE}finally{Pop-Location}
        Get-Content -LiteralPath $log -Tail 12
        if($jobExit -ne 0){throw "Kitchen failed ($jobExit). Committed batches remain in integration.sqlite. Log: $log"}
        $progress=Get-Content -Raw -Encoding UTF8 -LiteralPath (Join-Path $WorkDir 'latest.json') | ConvertFrom-Json
        $phaseState=$progress.phases | Where-Object {$_.name -eq $phaseName}
        if(-not $phaseState.finalized){Write-Host 'Batch limit reached. Reopen the same entry to resume.';exit 0}
    }
    Write-Host 'Integration completed. Authoritative checkpoint: integration.sqlite'
} finally {
    if($worker -and -not $worker.HasExited){
        New-Item -ItemType File -Force -Path $env:MERGE_WORKER_STOP | Out-Null
        if(-not $worker.WaitForExit(5000)){$worker.Kill();$worker.WaitForExit(5000) | Out-Null}
    }
    if('MergeAwake' -as [type]){[MergeAwake]::SetThreadExecutionState(2147483648) | Out-Null}
    if(Test-Path -LiteralPath $lockPath){
        $ownLock=Get-Content -Raw -Encoding UTF8 -LiteralPath $lockPath | ConvertFrom-Json
        if($ownLock.token -eq $env:MERGE_SESSION_TOKEN){Remove-Item -LiteralPath $lockPath}
    }
    if($held){$mutex.ReleaseMutex()};$mutex.Dispose()
}
