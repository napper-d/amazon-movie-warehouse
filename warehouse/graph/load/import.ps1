param([Parameter(Mandatory)][string]$NeoHome, [switch]$Sample)
$ErrorActionPreference = 'Stop'
$scope = if ($Sample) { 'sample' } else { 'full' }
$csv = (Resolve-Path "$PSScriptRoot/../output/$scope").Path
if (!(Test-Path "$csv/export.json")) { throw "Export incomplete: $scope" }
$admin = (Resolve-Path "$NeoHome/bin/neo4j-admin.bat").Path
$opts = @('database','import','full','neo4j','--id-type=string','--multiline-fields=true',
    '--legacy-style-quoting=false','--bad-tolerance=0','--threads=4',
    '--max-off-heap-memory=512m',"--report-file=$csv/import.report")
foreach ($label in 'Entity','Product','Person','Genre','Reviewer','Alias') {
    $opts += "--nodes=$label=$csv/$label.csv"
}
foreach ($rel in 'BELONGS_TO','HAS_GENRE','PRODUCT_GENRE','HAS_ALIAS','REVIEWED','WORKED_WITH','CO_ACTED_WITH') {
    $opts += "--relationships=$rel=$csv/$rel.csv"
}
$opts += "--relationships=$csv/credits.csv"
& $admin @opts
if ($LASTEXITCODE -ne 0) { throw "Import failed. Use a fresh, offline Neo4j installation." }
