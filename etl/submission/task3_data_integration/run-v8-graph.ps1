param([string]$OutputRoot='', [switch]$CheckOnly)
# v8 电影关系重建：类型维度、商品/实体类型、实体属性、IMDb 与页面演职员。
# 只读上游库，结果写入独立输出目录；重复运行会覆盖同名结果库。
$ErrorActionPreference='Stop'
$env:PYTHONUTF8='1'
$env:PYTHONIOENCODING='utf-8'
try{[Console]::OutputEncoding=[Text.Encoding]::UTF8}catch{}
$task=$PSScriptRoot
if(-not $OutputRoot){$OutputRoot=Join-Path $task 'output'}
$out=Join-Path $OutputRoot 'movie_graph_v8_20261201'
$py=Join-Path $task '../task2_page_collection/scrapy/.venv/Scripts/python.exe'
if(-not (Test-Path -LiteralPath $py)){throw "缺少Python环境: $py"}

$inputs=@(
    (Join-Path $OutputRoot 'product_classification_v8_20261130/products_v8.sqlite'),
    (Join-Path $OutputRoot 'movie_entities_v8_20261130/movie_entities.sqlite'),
    (Join-Path $OutputRoot 'imdb_etl_full/enrichment.sqlite'),
    (Join-Path $task 'imdb_enrichment/data/20261031/enrichment_full_lookup.sqlite'),
    (Join-Path $OutputRoot 'full_v6/batches'),
    (Join-Path $task 'data/genre/genre_dim_27.csv'),
    (Join-Path $task 'data/genre/genre_alias_amazon_top100.csv')
)
foreach($path in $inputs){
    if(-not (Test-Path -LiteralPath $path)){throw "缺少输入: $path"}
}

# 上次中断会留下 .building.sqlite，脚本拒绝覆盖它；先在这里给出可操作的提示。
$temp=Join-Path $out 'movie_graph.building.sqlite'
if(Test-Path -LiteralPath $temp){
    Write-Host "发现上次运行留下的临时文件: $temp"
    Write-Host '确认没有其他窗口正在运行本项后，删除该文件再启动。'
    exit 1
}

if($CheckOnly){
    Write-Host '环境检查通过：Python 与全部输入均可用。'
    Write-Host "输出目录: $out"
    return
}

$watch=[Diagnostics.Stopwatch]::StartNew()
Write-Host '重建电影关系库（类型 + 人物），预计 5 至 10 分钟'
Write-Host "输出目录: $out"
& $py -u (Join-Path $task 'tools/build_movie_graph.py') --output $out
if($LASTEXITCODE -ne 0){throw '关系库构建失败，结果库未生成；修正后重新运行本项。'}
Write-Host ('完成，用时 {0:N1} 分钟。' -f $watch.Elapsed.TotalMinutes)
Write-Host "结果库: $(Join-Path $out 'movie_graph.sqlite')"
Write-Host "摘要: $(Join-Path $out 'summary.json')"
Write-Host "覆盖率: $(Join-Path $out 'coverage.md')"