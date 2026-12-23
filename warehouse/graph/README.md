# R4 图数仓运行与验收

已装载 20261202 全量图后，按 [B05 跨语言片名接入与验收](TITLE_SEARCH.md) 增量导入 9,169 个作品实体的中文别名。可以直接打开本机 [B05 示例](http://127.0.0.1:18765/#B05)。下文的空库导入只建立原始作品与业务关系，完整版演示回归还需要这一步片名接入。

> 小组联调环境：本机 Neo4j 全量实例映射到 `bolt://127.0.0.1:17687`（容器 `neo4j-full`），
> 抽样实例使用 17688；与本文的“抽样 17688 / 全量 17687”独立验收口径一致。端点与表名约定见
> `docs/10_本地运行环境.md`。

在小组仓库根目录运行以下 PowerShell 命令。独立交付包按原目录结构解压，包含运行所需的共享脚本与目录。数据包与数据库软件另备。图查询始终使用 Bolt，参考 SQL 仅用于独立校验。

- [设计与测试用例](../../docs/04_存储设计/图.md)
- [报告第 5 章](../../docs/06_报告与PPT/R4_项目报告.md) 和 [答辩页](../../docs/06_报告与PPT/R4_Neo4j.pptx)
- [验收汇总](quality/acceptance.json)、[质量报告](quality/quality_report.json)、[优化实测和执行计划](optimization/profile.json)

## 1. 环境和数据

实测平台为 Windows 11、PowerShell 7、Java 21、Python 3.12、Neo4j Community 5.26.12。使用两个独立的 Neo4j 解压目录。以下示例假定抽样和全量的 Bolt 端口分别为 17688、17687，HTTP 端口分别为 17475、17474。仅监听本机，保留认证。每个实例的默认数据库名为 neo4j。

~~~powershell
py -3.12 -m venv .venv
$py = ".\.venv\Scripts\python.exe"
& $py -m pip install -r warehouse/graph/requirements.txt
$env:PYTHONUTF8 = "1"
$env:JAVA_HOME = "<JDK21_HOME>"
$sampleHome = '<neo4j-sample>'
$fullHome = '<neo4j-full>'
$env:MOVIE_DATA_DB = '<交付包路径>'
& $py scripts/verify_package.py
& $py scripts/make_sample.py
& $py warehouse/graph/load/export.py --sample
& $py warehouse/graph/load/export.py
~~~

按本机实际位置修改路径。另可在仓库根目录 .env 配置 MOVIE_DATA_DB、NEO4J_PASSWORD、NEO4J_USER、NEO4J_DATABASE、NEO4J_URI。环境变量优先。密码须与实例一致，勿提交 .env。共享库以只读 URI 打开。抽样脚本使用默认种子与 5,000 个作品。导出目录为 warehouse/graph/output/sample 和 full，生成 export.json 表示全部 CSV 已写完。重新导出会重写同范围的派生文件。

## 2. 离线装载和建索引

在两套实例的 conf/neo4j.conf 中分别设置以下项目，抽样库改用上文抽样端口。若已有同名配置请修改原行，避免重复。Java 路径和实例路径应与本机一致。

~~~ini
server.bolt.listen_address=127.0.0.1:17687
server.bolt.advertised_address=127.0.0.1:17687
server.http.listen_address=127.0.0.1:17474
server.memory.heap.initial_size=256m
server.memory.heap.max_size=1536m
server.memory.pagecache.size=512m
dbms.memory.transaction.total.max=1100m
~~~

仅对未启动过的空实例执行下列导入。脚本不会覆盖旧库。导入启动前先配置密码，可在当前终端用环境变量传入。两个实例如采用不同密码，切换连接时也要切换相应密码。

~~~powershell
./warehouse/graph/load/import.ps1 -NeoHome $sampleHome -Sample
./warehouse/graph/load/import.ps1 -NeoHome $fullHome
$env:NEO4J_PASSWORD = Read-Host 'Neo4j initial password' -MaskInput
& "$sampleHome/bin/neo4j-admin.bat" dbms set-initial-password $env:NEO4J_PASSWORD
& "$fullHome/bin/neo4j-admin.bat" dbms set-initial-password $env:NEO4J_PASSWORD
~~~

分别在另两个终端设置 JAVA_HOME，并各运行一个实例的 bin/neo4j.bat console。保持窗口开启，看到 Started 后继续。首次建索引可能需要数分钟。该步骤可重复。

~~~powershell
$env:NEO4J_URI = 'bolt://127.0.0.1:17688'
& $py warehouse/graph/ddl/apply.py
& $py warehouse/graph/adapter.py --once --query B01
& $py warehouse/graph/verify.py --sample --once
& $py warehouse/graph/quality/reference.py --sample
& $py warehouse/graph/quality/regression.py --sample
~~~

## 3. 全量验收

~~~powershell
$env:NEO4J_URI = 'bolt://127.0.0.1:17687'
& $py warehouse/graph/ddl/apply.py
& $py warehouse/graph/quality/check.py
& $py scripts/validate_counts.py --engine graph
& $py warehouse/graph/verify.py --once
& $py warehouse/graph/quality/reference.py
& $py warehouse/graph/quality/regression.py
& $py warehouse/graph/optimization/profile.py
& $py warehouse/graph/quality/receipt.py
~~~

逐条确认退出码为 0。性能实验请单独运行。verify.py 调用小组 runner，抽样 12 题与 golden 比较，全量 8 题关闭抽样 golden。两套结果分别写入 bench/results/20261202-sample 和 bench/results/20261202。quality/reference.py 使用同范围 SQLite 参考查询检查内容和顺序，默认全量 12 题，--sample 检查非默认参数。receipt.py 在两套验证后检查哈希与次数，更新精简验收记录。不得用 Python -O 运行依赖断言的验证脚本。

## 4. 展示和 R1 接口

~~~powershell
& $py warehouse/graph/demo/server.py
~~~

浏览器打开 http://127.0.0.1:18765/ 。演示页默认显示 B10。切到 S01 查看作品详情，切到 S02 查看指定类型内二人组合，G03 查看三人组合，输入 G_ACTION_ADVENTURE 可查看动作冒险类。B09、B10、B08、S02、G03 有前八组条形图。演示页单次查询耗时独立于正式基准。服务限本机，Ctrl+C 结束。

R1 可按现有协议常驻调用，标准输入和输出均为 UTF-8 JSON Lines。示例在 PowerShell 中运行。

~~~powershell
'{"query_id":"B10","params":{"strict":true,"top_n":5}}' | & $py warehouse/graph/adapter.py --serve
& $py warehouse/graph/adapter.py --once --query S01 --params '{"entity_id":null,"tconst":"tt0482571"}'
~~~

12 条共享查询的参数见 bench/catalog/queries.yaml。S01 会优先使用去掉首尾空格后的非空 tconst，即使 runner 自动填入了默认 entity_id。显式清空两者则返回空数组。S01 三个数组按契约序列化为紧凑 JSON 字符串。--db 仅供 runner 标记数据来源，不切换图实例。接口的 rows、row_count、engine_ms、engine_version 和错误结构由共享基类输出。demo/index.html 的 render(rows,q) 可供组长移植；演示服务只调用图库，不伪造其他库的耗时。公共工作台通过 `ui/server.py` 调用三库适配器。分别核对各库结果后再比较性能。见[图库质量规则](../../governance/quality_rules/graph.md)和[问题台账](../../governance/issues/graph.md)。

## 5. 整改后复验与联调

S01 使用 avg 聚合，无评论时保留作品详情，返回 review_count=0、avg_rating=null。展示页将空值显示为长横线。组内参考 SQL 在两个编号同时非空时优先使用作品 ID。为避免其他库对同一请求理解不同，R1 传入 IMDb 编号时应同时设置 entity_id=null。G03 是 R4 独立扩展，复用 S02 的 genre_id、strict 和 top_n 参数，并增加 person3_id、person3_name 两列。无需改动共享目录、runner 或 golden。两条示例需连接全量实例。

~~~powershell
& $py warehouse/graph/adapter.py --once --query S01 --params '{"tconst":"tt0036474"}'
& $py warehouse/graph/adapter.py --once --query G03 --params '{"genre_id":"G_ACTION_ADVENTURE","strict":false,"top_n":7}'
~~~

全量 S01 示例应返回 E0307554066、0 条评论、空均分。G03 示例按三人共同参演作品的评论总数排序。每组按人物 ID 升序，评论量相同再按共同作品数降序、三个 ID 升序。全量剧情题可能需要数秒。demo/test.cjs 为可选浏览器回归，在已提供 Playwright 模块和 Edge 的机器上启动全量演示页后运行 node warehouse/graph/demo/test.cjs。

验收顺序为第 2、3 节从上到下执行。verify.py --once 会把不含业务行的独立响应摘要留在 output/once/版本号/查询号.json，receipt.py 会逐题对照 runner 哈希。因此两套实例都要带 --once，且不能只跑 --only 子集。质量检查还会访问 MOVIE_DATA_DB，只读比对缺失字段、孤立商品及预计算关系。regression.py 以明确预期 ID 验证 S01，以独立的 quality/G03.sql 验证三人组合。汇总见 [acceptance.json](quality/acceptance.json)，回归明细见 [抽样](quality/sample_regression.json) 与 [全量](quality/full_regression.json)。

[组内联调清单](HANDOFF.md) 列出实际调用、验收边界和待协调的课程口径。Git 及对外交付包不附带真实密码、CSV、SQLite、临时输出或原始基准日志。
