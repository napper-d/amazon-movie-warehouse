$ErrorActionPreference='Stop'
$taskRoot=Split-Path $PSScriptRoot
$work=Join-Path $taskRoot 'output\review_logging_error_test_20261103'
New-Item -ItemType Directory -Force -Path $work | Out-Null
[xml]$config=Get-Content -Raw -LiteralPath (Join-Path $taskRoot 'output\review_logging_verification_20261103\log4j2.xml')
$rolling=$config.Configuration.Appenders.RollingFile
$rolling.SetAttribute('fileName',(Join-Path $work 'pdi.log'))
$rolling.SetAttribute('filePattern',(Join-Path $work 'pdi.%i.log.gz'))
$configPath=Join-Path $work 'log4j2.xml';$config.Save($configPath)
[IO.File]::WriteAllText((Join-Path $work 'quality_input.csv'),"input_rows,result_rows,candidate_rows,view_rows,assertions,batch_token`r`n2,1,0,0,0,negative-gate`r`n",(New-Object Text.UTF8Encoding($false)))
$pdi='D:\download\pdi-ce-11.0.0.0-SNAPSHOT\data-integration'
$java='C:\Program Files\Eclipse Adoptium\jdk-17.0.20.101-hotspot\bin\java.exe'
$spoon=Get-Content -Raw -LiteralPath (Join-Path $pdi 'Spoon.bat')
$opens=[regex]::Matches($spoon,'--add-opens=[^"\s]+') | ForEach-Object {$_.Value} | Select-Object -Unique
$javaArgs=@($opens)+@('-Xmx512m','-Dfile.encoding=UTF-8',"-Dlog4j2.configurationFile=$configPath",'-jar','launcher\launcher.jar','-lib','..\libswt\win64','-main','org.pentaho.di.pan.Pan',"/file:$(Join-Path $taskRoot 'etl\t_review_batch_quality.ktr')",'/level:Minimal',"/param:WORK_DIR=$work")
Push-Location -LiteralPath $pdi
try{$ErrorActionPreference='Continue';& $java @javaArgs *> (Join-Path $work 'console.log');$code=$LASTEXITCODE}finally{$ErrorActionPreference='Stop';Pop-Location}
$text=Get-Content -Raw -Encoding UTF8 -LiteralPath (Join-Path $work 'pdi.log')
if($code -eq 0 -or $text -notmatch 'Review batch count conservation failed'){throw 'Negative quality gate was not retained in the error log.'}
@{negative_gate_exit=$code;error_retained=$true;log=(Join-Path $work 'pdi.log')} | ConvertTo-Json | Set-Content -Encoding UTF8 -LiteralPath (Join-Path $work 'verification.json')
Write-Host 'Minimal logging retains the native PDI failure and diagnostic message.'
