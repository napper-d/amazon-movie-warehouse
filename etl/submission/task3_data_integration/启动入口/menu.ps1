$ErrorActionPreference='Stop'
$root=Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
Set-Location -LiteralPath $root
Write-Host '1 Start / resume IMDb; 2 Merge with final person rules; 3 Clean reviews'
Write-Host '4 IMDb monitor; 5 Merge monitor; 6 Review monitor; 7 Movie demo; 8 Review demo'
Write-Host '9 Rebuild v8 classification + movie entities; 10 Rebuild v8 movie graph; 0 Exit'
$choice=Read-Host 'Select'
$task=Join-Path $root 'task3_data_integration'
function Select-ImdbTask([string]$ConfigName='imdb-task.json',[string]$Label='IMDb') {
 $configPath=Join-Path $PSScriptRoot $ConfigName
 $config=Get-Content -LiteralPath $configPath -Raw -Encoding UTF8 | ConvertFrom-Json
 $tasks=@($config.tasks)
 if ($tasks.Count -eq 0) { throw 'No IMDb tasks configured.' }
 for ($i=0; $i -lt $tasks.Count; $i++) {
  $mark=if ($tasks[$i].id -eq $config.active_task) {' [current]'} else {''}
  Write-Host ("{0}: {1}{2}" -f ($i+1),$tasks[$i].name,$mark)
 }
 $answer=Read-Host "$Label task (Enter = current; 0 = cancel)"
 if ($answer -eq '0') { return $null }
 if ([string]::IsNullOrWhiteSpace($answer)) {
  $selected=@($tasks | Where-Object { $_.id -eq $config.active_task })
  if ($selected.Count -ne 1) { throw 'Select a configured task number.' }
  $selected=$selected[0]
 } else {
  $number=0
  if (-not [int]::TryParse($answer,[ref]$number) -or $number -lt 1 -or $number -gt $tasks.Count) { throw 'Invalid task number.' }
  $selected=$tasks[$number-1]
 }
 foreach ($field in @('id','name','work_dir','source_work')) {
  if ([string]::IsNullOrWhiteSpace($selected.$field)) { throw "Missing task field: $field" }
 }
 $config.active_task=$selected.id
 $json=$config | ConvertTo-Json -Depth 8
 [IO.File]::WriteAllText($configPath,$json,[Text.UTF8Encoding]::new($false))
 $work=if ([IO.Path]::IsPathRooted($selected.work_dir)) {$selected.work_dir} else {Join-Path $task $selected.work_dir}
 $source=if ([IO.Path]::IsPathRooted($selected.source_work)) {$selected.source_work} else {Join-Path $task $selected.source_work}
 Write-Host ($Label+' task: '+$selected.name)
 return @{WorkDir=$work; SourceWork=$source; TaskId=$selected.id}
}
switch($choice){
 '1' { $selected=Select-ImdbTask; if ($null -ne $selected) { & (Join-Path $task 'resume-imdb.ps1') -WorkDir $selected.WorkDir -SourceWork $selected.SourceWork } }
 '2' { $selected=Select-ImdbTask -ConfigName 'merge-task.json' -Label 'Merge'; if ($null -ne $selected) { & (Join-Path $task 'run-merge-v2.ps1') -TaskId $selected.TaskId } }
 '3' { & (Join-Path $task 'run-review-kitchen.ps1') -Mode full }
 '4' { $selected=Select-ImdbTask; if ($null -ne $selected) { & (Join-Path $task 'watch-imdb-progress.ps1') -WorkDir $selected.WorkDir } }
 '5' { $selected=Select-ImdbTask -ConfigName 'merge-task.json' -Label 'Merge'; if ($null -ne $selected) { & (Join-Path $task 'watch-merge-progress.ps1') -WorkDir $selected.WorkDir } }
 '6' { & (Join-Path $task 'watch-review-progress.ps1') }
 '7' { Start-Process -FilePath (Join-Path $task 'samples/movie_merge/demo.html') }
 '8' { Start-Process -FilePath (Join-Path $task 'samples/review_clean/demo.html') }
 '9' { & (Join-Path $task 'run-v8-entities.ps1') }
 '10' { & (Join-Path $task 'run-v8-graph.ps1') }
}
