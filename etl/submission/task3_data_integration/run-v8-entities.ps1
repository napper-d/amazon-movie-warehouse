param([string]$OutputRoot='', [switch]$CheckOnly)
# v8 分类 + movie 实体重建。两步都只读上游库，结果写入独立输出目录；
# 重复运行会覆盖同名结果库，但不会修改 stage3、合并库导出包、补全库或评论库。
$ErrorActionPreference='Stop'
$env:PYTHONUTF8='1'
$env:PYTHONIOENCODING='utf-8'
try{[Console]::OutputEncoding=[Text.Encoding]::UTF8}catch{}
$task=$PSScriptRoot
if(-not $OutputRoot){$OutputRoot=Join-Path $task 'output'}
$classifyOut=Join-Path $OutputRoot 'product_classification_v8_20261130'
$entityOut=Join-Path $OutputRoot 'movie_entities_v8_20261130'
$classifyPy=Join-Path $task '../task2_page_collection/scrapy/.venv/Scripts/python.exe'
$entityPy=Join-Path $task '.venv-recordlinkage-demo/Scripts/python.exe'
foreach($path in @($classifyPy,$entityPy)){
    if(-not (Test-Path -LiteralPath $path)){throw "缺少Python环境: $path"}
}
$facts=Join-Path $task 'output/merge_extract_20261201/merge_extract.sqlite'
if(-not (Test-Path -LiteralPath $facts)){throw "缺少合并库导出包: $facts"}

# 上次中断会留下 .building.sqlite，脚本拒绝覆盖它；先在这里给出可操作的提示。
foreach($name in @((Join-Path $classifyOut 'products_v8.building.sqlite'),
                   (Join-Path $entityOut 'movie_entities.building.sqlite'))){
    if(Test-Path -LiteralPath $name){
        Write-Host "发现上次运行留下的临时文件: $name"
        Write-Host '确认没有其他窗口正在运行本项后，删除该文件再启动。'
        exit 1
    }
}

# 分类步骤从PostgreSQL读取stage3，服务未启动时直接提示，不进入长时间运行。
$client=New-Object Net.Sockets.TcpClient
try{$client.Connect('127.0.0.1',5432);$pg=$true}catch{$pg=$false}finally{$client.Dispose()}
if(-not $pg){
    Write-Host 'PostgreSQL 未在 127.0.0.1:5432 监听，分类步骤需要读取 stage3。'
    Write-Host '先启动服务，再重新选择本项：'
    Write-Host '  D:\your-path\PostgreSQL_HW1\pgsql\bin\pg_ctl.exe -D D:\your-path\PostgreSQL_HW1\data -l D:\your-path\PostgreSQL_HW1\log\server_start.log start'
    exit 1
}

if($CheckOnly){
    Write-Host '环境检查通过：Python 环境与 PostgreSQL 均可用。'
    Write-Host "分类输出: $classifyOut"
    Write-Host "实体输出: $entityOut"
    return
}

$watch=[Diagnostics.Stopwatch]::StartNew()
Write-Host '第一步：v8 商品分类（冷缓存约 5 分钟）'
Write-Host "输出目录: $classifyOut"
& $classifyPy -u (Join-Path $task 'tools/classify_v8.py') --output $classifyOut
if($LASTEXITCODE -ne 0){throw 'v8 分类失败，结果库未生成；修正后重新运行本项。'}
Write-Host ('第一步完成，用时 {0:N1} 分钟。' -f $watch.Elapsed.TotalMinutes)
Write-Host ''

$watch.Restart()
Write-Host '第二步：movie 实体构建（冷缓存约 9 分钟）'
Write-Host "输出目录: $entityOut"
& $entityPy -u (Join-Path $task 'tools/build_movie_entities.py') --output $entityOut
if($LASTEXITCODE -ne 0){throw '实体构建失败，结果库未生成；分类结果已保留，可单独重跑本项。'}
Write-Host ('第二步完成，用时 {0:N1} 分钟。' -f $watch.Elapsed.TotalMinutes)

Write-Host ''
Write-Host '全部完成。'
Write-Host "分类结果: $(Join-Path $classifyOut 'products_v8.sqlite')"
Write-Host "实体结果: $(Join-Path $entityOut 'movie_entities.sqlite')"
