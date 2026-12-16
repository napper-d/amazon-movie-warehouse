$ErrorActionPreference='Stop'
$root=Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
Set-Location -LiteralPath $root
Write-Host '1 Resume production Task1 (staging); 2 Check PostgreSQL counts; 3 Open legacy Spoon transformation; 0 Exit'
$choice=Read-Host 'Select'
switch($choice){
 '1' { & (Join-Path $root 'task1_review_extract/run-resumable.ps1') }
 '3' { $pdi=$env:PDI_HOME; if(-not $pdi){$pdi=Read-Host 'PDI data-integration directory'}; & (Join-Path $pdi 'Spoon.bat') ('/file:'+(Join-Path $root 'task1_review_extract/transformation/t1_parse_reviews_sample.ktr')) }
 '2' { $psql=$env:PSQL_EXE;if(-not $psql){$psql=Read-Host 'psql.exe path'}; $db=Read-Host 'Database name';$user=Read-Host 'Database user'; & $psql -h localhost -U $user -d $db -W -v ON_ERROR_STOP=1 -f (Join-Path $root 'task1_pentaho/sql/02_task1_checks.sql') }
}
