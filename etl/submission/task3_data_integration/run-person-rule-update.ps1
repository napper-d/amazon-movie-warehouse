param(
    [ValidateSet('full','pilot')][string]$Mode='full',
    [string]$SourceDatabase='',
    [string]$WorkDir='',
    [string]$PdiHome='D:\download\pdi-ce-11.0.0.0-SNAPSHOT\data-integration',
    [switch]$CheckOnly
)
$ErrorActionPreference='Stop'
$taskRoot=$PSScriptRoot
if(-not $SourceDatabase){
    if($Mode -eq 'pilot'){throw 'Pilot requires an explicit isolated SourceDatabase.'}
    $SourceDatabase=Join-Path $taskRoot 'output\entity_merge_full\integration.sqlite'
}
if(-not $WorkDir){$WorkDir=Join-Path $taskRoot "output\entity_merge_person_v2_$Mode"}
$SourceDatabase=[IO.Path]::GetFullPath($SourceDatabase);$WorkDir=[IO.Path]::GetFullPath($WorkDir)
$pythonExe=Join-Path $taskRoot '.venv-recordlinkage-demo\Scripts\python.exe'
$javaHome='C:\Program Files\Eclipse Adoptium\jdk-17.0.20.101-hotspot'
$javaExe=Join-Path $javaHome 'bin\java.exe'
foreach($p in @($SourceDatabase,$pythonExe,$javaExe,(Join-Path $PdiHome 'launcher\launcher.jar'))){if(-not(Test-Path -LiteralPath $p)){throw "Missing: $p"}}
$env:PYTHONUTF8='1'
$baselineDir=Split-Path -Parent $SourceDatabase
$lock=Join-Path $baselineDir 'active.lock'
if(Test-Path -LiteralPath $lock){
    $owner=Get-Content -Raw -Encoding UTF8 -LiteralPath $lock | ConvertFrom-Json
    $process=Get-CimInstance Win32_Process -Filter ("ProcessId="+[int]$owner.owner_pid)
    if($process){
        $created=(Get-Process -Id ([int]$owner.owner_pid)).StartTime.ToUniversalTime().ToFileTimeUtc().ToString()
        if((-not $owner.owner_created) -or $created -eq [string]$owner.owner_created){throw 'Baseline coordinator still exists. Wait for it to exit.'}
    }
}
$pilotArgs=@();if($Mode -eq 'pilot'){$pilotArgs=@('--pilot')}
& $pythonExe (Join-Path $taskRoot 'tools\person_rule_update_etl.py') check --source $SourceDatabase --work $WorkDir @pilotArgs
if($LASTEXITCODE -ne 0){throw 'Preflight failed.'}
if($CheckOnly){Write-Host 'Read-only preflight passed. No update started.';exit 0}
$digest=[BitConverter]::ToString([Security.Cryptography.SHA256]::Create().ComputeHash([Text.Encoding]::UTF8.GetBytes($baselineDir.ToLowerInvariant()))).Replace('-','')
$mutex=New-Object Threading.Mutex($false,('Local\EntityMerge_'+$digest));$held=$false;$child=$null
try{
    try{$held=$mutex.WaitOne(0)}catch [Threading.AbandonedMutexException]{$held=$true}
    if(-not $held){throw 'Another merge launcher owns the baseline.'}
    New-Item -ItemType Directory -Force -Path $WorkDir | Out-Null
    Add-Type -TypeDefinition 'using System; using System.Runtime.InteropServices; public static class PersonUpdateAwake { [DllImport("kernel32.dll")] public static extern uint SetThreadExecutionState(uint flags); }'
    [PersonUpdateAwake]::SetThreadExecutionState(2147483649) | Out-Null
    $env:PENTAHO_JAVA_HOME=$javaHome
    $env:KETTLE_HOME=Join-Path $taskRoot 'output\person_update_pdi_home'
    $env:PENTAHO_METASTORE_FOLDER=Join-Path $env:KETTLE_HOME 'metastore'
    New-Item -ItemType Directory -Force -Path $env:KETTLE_HOME,$env:PENTAHO_METASTORE_FOLDER | Out-Null
    $loggingPath=Join-Path $WorkDir 'log4j2.xml'
    [xml]$logging=Get-Content -Raw -LiteralPath (Join-Path $PdiHome 'classes\log4j2.xml')
    foreach($a in $logging.SelectNodes('//*[@fileName]')){
        $a.SetAttribute('fileName',(Join-Path $WorkDir ([IO.Path]::GetFileName($a.GetAttribute('fileName')))))
        if($a.HasAttribute('filePattern')){$a.SetAttribute('filePattern',(Join-Path $WorkDir ([IO.Path]::GetFileName($a.GetAttribute('filePattern')))))}
    }
    $logging.Save($loggingPath)
    $opens=[regex]::Matches((Get-Content -Raw -LiteralPath (Join-Path $PdiHome 'Spoon.bat')),'--add-opens=[^"\s]+') | ForEach-Object {$_.Value} | Select-Object -Unique
    $stamp=Get-Date -Format 'yyyyMMdd_HHmmss'
    $log=Join-Path $WorkDir "kitchen_person_update_$stamp.log";$errLog=Join-Path $WorkDir "kitchen_person_update_$stamp.stderr.log"
    $javaArgs=@($opens)+@('-Xms128m','-Xmx512m',"-Dlog4j2.configurationFile=$loggingPath","-DKETTLE_HOME=$env:KETTLE_HOME","-DPENTAHO_METASTORE_FOLDER=$env:PENTAHO_METASTORE_FOLDER",'-Djava.locale.providers=COMPAT,SPI','-Djava.library.path=libswt\win64;native-lib\win64;..\native-lib\win64','-jar','launcher\launcher.jar','-lib','..\libswt\win64;native-lib\win64;..\native-lib\win64','-main','org.pentaho.di.kitchen.Kitchen',"/file:$(Join-Path $taskRoot 'etl\person_rule_update.kjb')",'/level:Basic','/maxloglines:3000','/maxlogtimeout:10',"/param:MODE=$Mode","/param:WORK_DIR=$WorkDir","/param:SOURCE_DATABASE=$SourceDatabase","/param:PYTHON_EXE=$pythonExe","/param:TASK_ROOT=$taskRoot",'/param:BATCH_SIZE=1000')
    Write-Host "Person update Kitchen log: $log"
    Write-Host 'Keep this job window open. Automatic sleep is inhibited while it runs.'
    $quoted=$javaArgs | ForEach-Object {'"'+($_ -replace '"','\"')+'"'}
    $child=Start-Process -FilePath $javaExe -ArgumentList $quoted -WorkingDirectory $PdiHome -WindowStyle Hidden -RedirectStandardOutput $log -RedirectStandardError $errLog -PassThru
    # Hold a real process handle before waiting (Windows PowerShell can otherwise
    # return a null ExitCode for a process that has already been reaped).
    $childHandle=$child.Handle
    while(-not $child.WaitForExit(5000)){
        try{Get-Content -LiteralPath $log -Tail 1 | Write-Host}catch{Write-Host 'Job running; log temporarily busy.'}
    }
    $child.WaitForExit()
    $jobExit=$child.ExitCode
    Get-Content -LiteralPath $log -Tail 15
    if($null -eq $jobExit -or $jobExit -ne 0){throw "Kitchen failed ($jobExit). Reopen the same entry to resume. Logs: $log / $errLog"}
    Get-Content -Raw -Encoding UTF8 -LiteralPath (Join-Path $WorkDir 'summary.json') | Write-Host
    Write-Host "Updated person database: $(Join-Path $WorkDir 'integration.sqlite')"
}finally{
    if('PersonUpdateAwake' -as [type]){[PersonUpdateAwake]::SetThreadExecutionState(2147483648) | Out-Null}
    if($held){$mutex.ReleaseMutex()};$mutex.Dispose()
}
