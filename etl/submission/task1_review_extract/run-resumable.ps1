param(
    [ValidateRange(0,100000000)][int]$InputLimit=0,
    [string]$Schema='staging',
    [string]$Source='',
    [string]$PdiHome='D:\download\pdi-ce-11.0.0.0-SNAPSHOT\data-integration'
)
$ErrorActionPreference='Stop'
$root=Split-Path -Parent $PSScriptRoot
if(-not $Source){$Source=Join-Path $root 'movies.txt.gz'}
$python=Join-Path $root 'task2_page_collection\scrapy\.venv\Scripts\python.exe'
Write-Host 'Keep this job window open. Uses staging.review_raw and resumes committed records.'
Write-Host 'A complete source binding returns without starting the parser. No table is truncated.'
& $python (Join-Path $PSScriptRoot 'tools\run_resumable_extract.py') --source $Source --schema $Schema --limit $InputLimit --pdi $PdiHome --work (Join-Path $PSScriptRoot ('output\'+$Schema))
if($LASTEXITCODE -ne 0){throw 'Extraction stopped. Committed batches retained; rerun with the same source/schema.'}
