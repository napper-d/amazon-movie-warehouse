> 当前统一入口：本目录下 `启动入口/启动.cmd`。文中旧CMD入口已由菜单替代。

# IMDb补全ETL运行说明

> 入口位置更新（2026-11-04）：文中根目录CMD现统一位于项目的“启动入口”文件夹；双击其中同名文件。脚本与检查点位置保持不变。


用户自行恢复入口：在资源管理器双击项目根目录 `安全恢复全量补全.cmd`。它先只读核对现存进程、冻结清单、索引及数据库数量，拒绝重复运行或状态不一致，再调用原Kitchen入口续跑。使用独立运行窗口，并自动打开监控；运行窗口本身在作业期间请求防自动睡眠，结束后解除。请保持运行窗口打开，监控窗口可以关闭。由用户从资源管理器启动的进程不依赖Codex的启动器。初始化期间日志写到原WORK_DIR，运行窗口可能数分钟没有新增输出，可看监控中的最近提交时间。

2026-11-01恢复前只读测试通过：最后完成450批、45000条，剩余208059条，应从451批继续。开发过程中仅执行 `resume-imdb.ps1 -CheckOnly`，没有启动Kitchen，没有删除锁、数据库或WAL文件。后续点击恢复时仍会重新检查实时状态，不固定使用这里记载的批号。

双击监控入口：项目根目录 `启动补全监控与防睡眠.cmd`。在资源管理器中双击，可打开中文进度窗口，每5秒刷新；自动启用或复用当前补全作业的防自动睡眠辅助进程。不会启动第二份ETL；关闭监控不停止Kitchen或正在生效的防睡眠保护，作业结束后辅助进程自动解除保护。速度和预计时间需先积累提交样本。入口使用Windows PowerShell且保留错误信息；PowerShell脚本已保存为带BOM的UTF-8，CMD采用ASCII内容及CRLF，以兼容直接双击。

2026-11-01运行更新：已从Spoon在402批边界安全停止后切换为Kitchen续跑，验证时推进至413批。独立只读进度窗口由 `watch-imdb-progress.ps1` 提供，关闭该窗口不停止作业。切换证据见 `Spoon切换Kitchen续跑记录20261101.md`。

2026-10-31配置更新：主作业、子作业、转换和命令行启动器的默认配置已改为 `MODE=full`、`INPUT_LIMIT=0`、`MAX_BATCHES=0`、`WORK_DIR=.../output/imdb_etl_full`。即处理冻结时全部已提交的抽取结果。仅修改默认配置，未启动全量。下方pilot参数与示例用于显式切回固定1000条测试；在Spoon中使用pilot时，也须将WORK_DIR改为独立的pilot目录。

补全已增加独立的Pentaho PDI工作流入口。它读取已有抽取结果，实际执行v5.1候选检索、匹配和字段补充，经PDI质量检查后，将结果、候选、字段断言、补充视图与检查点写入同一个本地SQLite事务。这是补全暂存阶段，尚未包含最终电影/人物实体集成和目标层装载。

## 打开和运行

在Spoon中打开 `etl/imdb_enrichment.kjb`，不要直接运行单批子作业。

切回原有固定1000条测试时使用以下参数：

| 参数 | pilot测试值 | 含义 |
| --- | --- | --- |
| MODE | pilot | 原固定1000条，继续使用同一来源和同一匹配规则 |
| WORK_DIR | task3_data_integration/output/imdb_etl_pilot的绝对路径 | 你的独立测试目录，本次开发验证使用其他目录 |
| MAX_BATCHES | 0 | 本次执行全部剩余批次；改为1则本次只做一批 |
| INPUT_LIMIT | 0 | pilot模式固定1000条；full模式0表示冻结当前已提交前缀 |
| SOURCE_WORK | task3_data_integration/output/full_v6的绝对路径 | full模式读取的抽取工作目录 |
| TASK_ROOT | task3_data_integration的绝对路径 | 已预设 |
| PYTHON_EXE | task2_page_collection/scrapy/.venv/Scripts/python.exe的绝对路径 | 已预设 |

在项目根目录，也可以运行：

```powershell
# 先一批100条；此命令不由说明文档自动执行
& .\task3_data_integration\run-imdb-kitchen.ps1 -Mode pilot -MaxBatches 1

# 同一工作目录，继续剩余批次
& .\task3_data_integration\run-imdb-kitchen.ps1 -Mode pilot -MaxBatches 0
```

入口引用的组件：

- `etl/imdb_enrichment.kjb`：冻结/校验输入、准备索引、加载未完成批次、顺序调用子作业、释放运行锁、失败分支。
- `etl/t_imdb_batch_plan.ktr`：原生PDI读取批次计划并交给作业，采用逐行执行子作业，不使用递归循环。
- `etl/imdb_enrichment_batch.kjb`：实际匹配 → 原生PDI质量检查 → 原子提交。
- `etl/t_imdb_batch_quality.ktr`：检查输入、结果、逐产品候选及补充视图数量守恒，失败抛错，成功输出提交许可。
- `tools/imdb_etl.py`：输入适配、匹配调用、严格提交校验、SQLite事务、进度及恢复。
- `tools/imdb_lookup.py`：可复用的IMDb关系索引及按批查询适配器。

Python复用原v5.1的标题检索、人物检索、校验和决策，PDI负责批次编排、步骤依赖、质量检查和失败分支。本轮没有加入此前讨论的重音、3D或发行商品牌规范化改进。

## 输出与进度

`WORK_DIR/enrichment.sqlite` 是补全暂存库，也是权威检查点：

| 表 | 内容 |
| --- | --- |
| etl_run | 固定输入/源/规则/依赖版本及最后完成批号 |
| batch | 每批输入数、匹配数、断言数、匹配耗时、提交时间 |
| result | 每产品状态、IMDb ID、匹配方法、支持证据、质量警告和Amazon来源 |
| candidate | 每产品所有候选及支持/冲突证据 |
| assertion | 补充字段成员、IMDb文件/主键/行号/列、人物关系父来源、规则和批次 |
| effective | 保留Amazon已有值、为缺失字段选择IMDb断言的补充预览 |

`result`、`candidate`、`assertion`和`effective`保留可用SQLite JSON函数查询的完整payload。没有把这些预览当成已经完成的最终实体模型。

辅助文件：

- `latest.json`：已提交总数、剩余数、最后批号、状态统计；为展示文件，不是恢复依据。
- `batches/000001.results.json`、`.enriched.json`：按批导出，供检查。pilot模式另外导出`.candidates.json`和`.assertions.json`；full模式的完整候选和断言保存在SQLite中，避免再复制一份大体积JSON。
- `manifest.json`：冻结顺序、输入位置和哈希、源版本、索引范围和运行标识。
- `pending/`、`current.json`、`quality_input.csv`、`quality_checked.csv`：当前批工作文件；不能视为已提交结果。
- `kitchen_*.log`：命令行运行日志；Spoon运行则在Spoon中查看执行日志。

运行时可用只读状态命令查询SQLite中的权威进度：

```powershell
& .\task2_page_collection\scrapy\.venv\Scripts\python.exe .\task3_data_integration\tools\imdb_etl.py status --work .\task3_data_integration\output\imdb_etl_pilot --mode pilot
```

SQL检查语句见 `sql/03_imdb_enrichment_checks.sql`。连接数据库时选择当前WORK_DIR中的SQLite文件，而非PostgreSQL数据库。

## 恢复和重复运行

每批最多100条，批间顺序执行。结果、候选、字段断言、补充视图、批次记录与进度在同一SQLite事务内提交；事务失败全部回滚。唯一键覆盖产品序号、ASIN、断言ID及字段成员，重复执行不重复插入。

中断后重新运行主入口，保留原WORK_DIR和输入参数。恢复读取SQLite最后提交批号，重做未提交批次；不会重新匹配已提交批次。若事务已经提交、但随后报告导出中断，会从数据库恢复展示文件并继续下一批，不重放提交。

同一目录只允许一个协调作业。死进程留下的锁可在下次启动时自动回收。若在Spoon中强制停止作业但Spoon进程仍存活，锁可能仍被判为有效；此时先关闭该Spoon实例再重开运行。不要同时启动同一目录的另一份作业。此版本没有后台守护或自动重启服务。

同一输入全部完成后重跑，计划为空，做数量核对后退出；不会重新计算。要测试一次从头处理，使用另一个WORK_DIR，保留原结果。修改MODE、INPUT_LIMIT、源目录、规则或依赖版本不能复用旧检查点，应使用新目录。

补全读取的是已抽取结构化记录，不打开或移动Amazon快照，不补采，也不写crawl或stage3表。本地SQLite用于本阶段持久化，下一阶段再接入最终实体集成与目标数据库装载。

## 全量输入模式

需同时设置 `MODE=full`、新的 `WORK_DIR`（例如 `output/imdb_etl_full`）以及需要的 `INPUT_LIMIT`。例如先冻结当前抽取结果前1000条，再顺序处理：

```powershell
& .\task3_data_integration\run-imdb-kitchen.ps1 -Mode full -InputLimit 1000 -MaxBatches 1
```

该命令示例没有在本轮真实全量IMDb数据上执行。即使InputLimit为1000，full模式首次运行也会准备全局索引。

full模式从SOURCE_WORK的已提交批次导出中，按原seq冻结当前可用前缀，检查顺序、唯一性和文件哈希；缺失导出时直接报错，不跳过。后续恢复只校验当前输入批次，不重复扫描全部历史导出。

首次full模式会在原IMDb数据目录生成 `enrichment_full_lookup.sqlite`，对现有源文件校验SHA-256，建立姓名、作品演职员及人物作品关系索引。索引按源文件和每50000行保存事务检查点；中断恢复需重新解压到已记录行，但不重建已提交索引行。完成后各批仅查询索引，不重扫压缩大表。初次建库需要额外磁盘和较长时间，真实数据上的构建耗时、空间及全量吞吐尚未测量。

pilot模式复用已有固定样本的候选原始行和人物关系构建专用索引 `enrichment_pilot_lookup.sqlite`，随后重新检索、评分和决策，而不是直接导入旧匹配结果。索引显式绑定原1000条，不能用于full模式；full索引不依赖这些样本缓存。

新抽取批次不自动插入旧冻结清单。若SOURCE_WORK后续增加数据，需另建运行目录；本轮全量入口不建设持续轮询服务。

## 验证范围

### 中间文件与磁盘空间（2026-11-02修正）

`pending/batch_*.results.json`、`candidates.json`、`assertions.json`及`enriched_view.json`是质量门禁与提交之间的临时传输文件，不是额外的权威归档。此前版本未在提交后清理，全量累计约25.29 GB重复JSON。现改为数据库事务提交、状态核对及批次导出均成功后，仅删除该批次列在`current.json`中的临时输出；提交前失败会保留文件。提交后但导出前中断仍可能留下少量临时文件，以数据库检查点恢复，不重放已提交批次。

必须保留`enrichment.sqlite`、冻结`manifest.json`以及原输入和来源。`batches`为供下游使用且可从数据库重建的结果导出，本次未清理。不得为腾空间删除运行数据库的WAL/SHM。2026-11-02历史中间文件清理清单见运行目录`pending_cleanup_20261102.json`；本次处理不涉及原始Amazon快照、IMDb数据或索引。

进一步空间整理：`full_v6/batches/*.products.json`仍是补全冻结输入，保留并使用Windows NTFS透明压缩，路径及内容哈希不变。抽取成功后，不再保留该批次的历史`*.input.csv`/`*.output.csv`传输副本；当前输入/输出仍保留在工作目录根部用于诊断。2531批历史CSV清理清单见`output/full_v6/csv_cleanup_20261102.json`。`pdi_parse_cache1000_20261101/baseline`和`cached`是未采用的缓存实验逐批输出，已清理，验证摘要保留。生产补全库启用NTFS透明压缩以节约实际占用；本轮为优先完成Git小文件清理，停止了额外数据库压缩遍历，已压缩的区段仍由NTFS透明管理，两个检索索引保留。不删除事实和血缘数据，也不执行需要额外空间的VACUUM。

Git使用根目录及IMDb目录的忽略规则排除数据、索引、缓存和生成的提交包；忽略规则只阻止后续误纳入，不能回收历史对象。2026-11-02已在完整历史bundle备份验证后执行标准垃圾回收，保留分支、reflog和Codex检查点，不改写提交。备份位于`output/git_history_before_cleanup_20261102.bundle`。

开发验证目录为 `output/imdb_etl_verification`，与默认用户测试目录分开。实际Kitchen运行、固定1000条结果对比及恢复检查结果见 `IMDb补全ETL验证报告.md`。小规模通过不等于已证明全量长期稳定，完整集成层及最终目标层也尚未交付。

