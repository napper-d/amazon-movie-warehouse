# R4 · Neo4j 跨语言片名检索

B05 保留原始 `keyword`、`limit` 参数和六列结果。对 `20261202` 全量图库增量装载 `extended/full` 的片名别名。默认查询仍为 Harry、20 行。个人本地使用扩展表时，遵循 [IMDb 数据使用条件](https://help.imdb.com/article/imdb/general-information/can-i-use-imdb-data-in-my-software/G5JTRESSHJBBHTGX)。不要把批量检索表、导出的映射对或连接配置提交到代码仓库。

本次[全量逐键查询](quality/b05_sweep.json)已覆盖 14,057 个检索键，累计返回 14,299 行、9,169 个不同作品实体。查询结果全部符合本次映射与共享 SQLite 的业务统计。该复核不评估原始译名本身是否正确。

## 接入已有图库

在仓库根目录执行。要求 Python 已安装 `warehouse/graph/requirements.txt` 中的依赖，Neo4j 5.26 全量实例已启动且包含 109,402 个作品实体。按本机实际情况配置 `.env` 或环境变量中的 Neo4j 连接参数。下例使用 R4 本机端口，其他环境替换为自己的全量端口。

~~~powershell
$env:PYTHONUTF8 = '1'
$env:NEO4J_URI = 'bolt://127.0.0.1:17687'
$py = '.\.venv\Scripts\python.exe'
$kit = '..\title_search_9169'
$lookup = '..\title_search_extended_local\full\title_lookup.csv'
$importDir = '..\runtime\neo4j-community-5.26.12\import'

& $py "$kit/check.py" --lookup $lookup
& $py warehouse/graph/load/title_aliases.py --lookup $lookup --import-dir $importDir
& $py warehouse/graph/load/title_aliases.py --lookup $lookup --import-dir $importDir
& $py warehouse/graph/quality/check_b05.py --kit $kit --lookup $lookup
& $py warehouse/graph/quality/sweep_b05.py --lookup $lookup
~~~

`$kit` 是三库接入工具解压后含 `check.py` 的目录。`$lookup` 指向同一快照的成品表。`$importDir` 是本地 Neo4j 服务允许的 CSV 目录。服务与客户端分离时，在服务端放置同一份 `import/title_lookup.csv`，省略 `--import-dir`。运行后检查各命令退出码。无需停止图服务、清空旧库或重跑原全量导入。

- 第一次运行验证成品摘要、原图库范围、共享解析函数可达性以及每个作品编号。创建片名唯一约束，执行 `LOAD CSV` 和 `MERGE`。提交前从事务内回读全部字段，核对失败时回滚别名数据写入。
- 第二次导入复测同版幂等性。原图已存在不同的片名别名集合时，装载程序会停止。已有同名 CSV 且内容不同也会停止。请选择独立的对应环境。只复查可执行 `& $py warehouse/graph/load/title_aliases.py --lookup $lookup --check-only`。
- 查询验收使用真实 `adapter.py --serve`，逐项核对 29 个通用 B05 用例、3 个扩展用例。另查默认参数、零条限制、同一作品两路命中、源表对照和索引状态。性能测试预热 1 次后再执行 5 次，另取 `PROFILE`。每个测量值包含参数解析、Bolt 调用及取回结果，不含创建连接、路径展示、界面或文件读写。
- 全量核对程序 `sweep_b05.py` 需要将 `MOVIE_DATA_DB` 指向原始共享 SQLite。它逐个调用图适配器查询每个规范化中文键，再与 CSV 中的作品 ID 和只读 SQLite 独立统计的六列结果核对，输出 `sweep.json`。本版所有键都含汉字，展示标题不含汉字，脚本会先检查这两个前提，避免漏算额外的原名命中。
- 文件输出在 `warehouse/graph/output/title_search/`。`load.json` 和 `reload.json` 记录新增量。`pairs.csv` 用于三库工具本地核验。`results.json` 为 32 个实测结果，`acceptance.json` 汇总指标，`profile.json` 记录各算子，`lineage.json` 提供《致命魔术》两条商品路径。仓库保留本次[验收摘要](quality/b05_9169.json)，此前其他环境的质量报告仍反映各自的装载时间。

## 演示和联调

~~~powershell
& $py warehouse/graph/adapter.py --once --query B05 --params '{"keyword":"哈利波特","limit":100}'
& $py warehouse/graph/adapter.py --once --query B05 --params '{"keyword":"罗马假日","limit":20}'
& $py warehouse/graph/demo/server.py
~~~

打开 [B05 演示页](http://127.0.0.1:18765/#B05)。初始示例为《致命魔术》。单行结果有对应别名时，演示服务另行读取实际别名路径和各商品评论数。查“兄弟”可展示三条同名候选。查“哈利波特”时将返回条数改为 100，观察与英文 Harry Potter 相同的 48 个系列相关实体。按单部完整片名查可缩小范围。

在已安装 Edge 和 Node.js 的 Playwright 模块的终端中运行 `node warehouse/graph/demo/test.cjs`，服务需连接已装载扩展表的全量图库。可设置环境变量 `R4_B05_SCREENSHOT` 为截图输出路径。

R1 继续发送原始关键词，无需向适配器传入内部参数。图适配器使用与三库工具同版的 `title_search.py` 和 `series_keyword.csv`。独立放在图目录，便于单库部署，验收脚本会检查两个文件与工具版的 SHA-256。公共解析模块统一后可复用同一实现。

详见 [B05 数据血缘与查询口径](../../governance/lineage/B05-graph.md)。当前查询目录中 B14 已由关系库、分布式和图库共同实现；[PR #13](https://github.com/napper-d/amazon-movie-warehouse/pull/13) 的图库兼容工作已被 PR #16/#17 的全面覆盖实现取代，B14 的三库契约与验收以 `docs/02_查询目录.md` 和 `scripts/check_workbench.py` 为准。

## B14 兼容性复验

合入该查询目录及其 SQLite 参考 SQL 后，在全量环境执行 `python warehouse/graph/quality/check_b14.py`。图库复用 B05 的片名解析，按 B14 契约返回作品、商品清单及评论指标。脚本核对中英文、同名多实体、无匹配和嵌套商品字段等 9 组结果。公共界面传入原始关键词，各库分别执行。仅图库装有扩展表时，中文查询会出现行数差异，不能用这些输入比较三库耗时。

本次[工作台联调记录](quality/pr13_integration.json)是合并 PR #13 前的集成验证，列出当时使用的提交版本、25 项页面查询和 1 项仅接口查询的默认行数，以及两组中文输入的实际差异，现作为历史留档保留。三库全量对比在项目根目录运行 `python scripts/check_workbench.py`，真实数据版本均为 `20261202`，默认覆盖后端 26 项查询。

Information courtesy of IMDb (https://www.imdb.com). Used with permission.
