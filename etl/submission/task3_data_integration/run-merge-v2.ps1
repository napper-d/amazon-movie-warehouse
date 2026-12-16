param([string]$PdiHome='D:\download\pdi-ce-11.0.0.0-SNAPSHOT\data-integration',
      [string]$TaskId='', [string]$TaskConfig=(Join-Path $PSScriptRoot '启动入口/merge-task.json'),
      [switch]$CheckOnly)
$ErrorActionPreference='Stop'
$catalog=Get-Content -LiteralPath $TaskConfig -Raw -Encoding UTF8 | ConvertFrom-Json
if(-not $TaskId){$TaskId=$catalog.active_task}
$selected=@($catalog.tasks | Where-Object {$_.id -eq $TaskId})
if($selected.Count -ne 1){throw 'Select one configured merge task.'}
$selected=$selected[0]
if($selected.mode -eq 'incremental'){
    $checkArgs=@();if($CheckOnly){$checkArgs=@('-CheckOnly')}
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot 'run-merge-kitchen.ps1') -TaskConfig $TaskConfig -TaskId $TaskId -PdiHome $PdiHome @checkArgs
    if($LASTEXITCODE -ne 0){throw 'Incremental merge failed; keep the same task configuration to resume.'}
    return
}
if($selected.mode -ne 'full'){throw 'Merge mode must be full or incremental.'}
$work=$selected.work_dir;$source=$selected.source_work
if(-not [IO.Path]::IsPathRooted($work)){$work=Join-Path $PSScriptRoot $work}
if(-not [IO.Path]::IsPathRooted($source)){$source=Join-Path $PSScriptRoot $source}
$personWork=$selected.person_work_dir
if(-not $personWork){$personWork=Join-Path $PSScriptRoot 'output/entity_merge_person_v2_full'}
elseif(-not [IO.Path]::IsPathRooted($personWork)){$personWork=Join-Path $PSScriptRoot $personWork}
$python=Join-Path $PSScriptRoot '.venv-recordlinkage-demo/Scripts/python.exe'
$env:PYTHONUTF8='1'
$state=& $python (Join-Path $PSScriptRoot 'tools/merge_incremental.py') full-state (Join-Path $work 'integration.sqlite') (Join-Path $personWork 'integration.sqlite')
if($LASTEXITCODE -ne 0){throw 'Full result consistency check failed.'}
if(($state | ConvertFrom-Json).complete){Write-Host 'Selected full merge and final person projection are already complete. No job started.';return}
if($CheckOnly){
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot 'run-merge-kitchen.ps1') -Mode full -PdiHome $PdiHome -WorkDir $work -SourceWork $source -CheckOnly
    if($LASTEXITCODE -ne 0){throw 'Full merge prerequisite failed.'}
    return
}
# A fresh full task uses the original baseline and final-person PDI workflows.
& powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot 'run-merge-kitchen.ps1') -Mode full -PdiHome $PdiHome -WorkDir $work -SourceWork $source
if($LASTEXITCODE -ne 0){throw 'Baseline merge failed; rerun this same entry to resume.'}
& powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot 'run-person-rule-update.ps1') -Mode full -PdiHome $PdiHome -SourceDatabase (Join-Path $work 'integration.sqlite') -WorkDir $personWork
if($LASTEXITCODE -ne 0){throw 'Person update failed; committed update batches retained.'}
