# Spark 分布式问题台账

| 编号 | 发现时间 | 现象 | 影响范围 | 原因 | 处理 | 状态 |
| --- | --- | --- | --- | --- | --- | --- |
| `DIST-DQ-001` | 2026-12-12 | B06、B07、B09 读 `person`/`entity_person` 时报 `INVALID_BUCKET_FILE`。 | 声明了 `CLUSTERED BY` 的 `person`、`person_alias`、`entity_person`。 | DDL 声明了 16 桶，但 `export_parquet.py` 只写了一个 part 文件，Spark 读表时校验桶文件数失败。 | 去掉 DDL 的 `CLUSTERED BY`；分桶改为优化实验中动态建桶副本对照，见 `optimization/FIXES.md` 与 `docs/04_存储设计/分布式.md` §2.2。 | 2026-12-12 已修复。 |
| `DIST-DQ-002` | 2026-12-07 | B03 的月度与季度结果互相覆盖。 | `bench/results/.../distributed/B03.json` 只保留最后一次运行。 | `runner` 按 `query_id` 命名结果文件，不区分 `params`。 | README 与 `docs/04_存储设计/分布式.md` §4.2 已注明；月度、季度各自以 `--golden` 运行并校验，控制台输出可追溯。 | 已记录；公共 runner 未改动。 |
| `DIST-DQ-003` | 2026-12-13 | `experiment_report.json` 的 `plan_excerpt` 带 14 处本机绝对路径 `C:/dev/...`。 | 仓库文档泄露本机目录结构；`optimization/experiment_report.json`。 | Spark `FileScan` 执行计划会打印物理文件路径。 | 新增 `optimization/plan_sanitize.py`（处理 `file:` URI、盘符与 UNC 路径）和 `sanitize_report.py`；实验脚本改用同一模块；重新生成后残留 0 处。 | 2026-12-13 已修复。 |
| `DIST-DQ-004` | 2026-12-12 | 分桶实验报 `Failed to connect to Dehors.mshome.net:52327` / `Connection timed out`。 | 优化实验 3（分桶 join）。 | `local[*]` 模式下 driver 用主机名注册，解析到 WSL 虚拟网卡地址，本机连不上自己的虚拟网卡。 | `hadoop_env.spark_builder` 显式设置 `spark.driver.host`/`spark.driver.bindAddress` 为 `127.0.0.1`。 | 2026-12-12 已修复。 |
| `DIST-DQ-005` | 2026-12-16 | 正式查询 `B02.sql`、`B03.sql`、`B04.sql` 用 `YEAR(review_date)` 过滤，分区裁剪没有下推；优化实验里的 −84.2% 只是 B02 单年变体的结果。 | B02、B03、B04 的全量/抽样性能。 | 函数调用无法把过滤条件下推到分区列 `review_year`。 | 改为 `review_year` 直接比较；抽样 golden 全部 match，全量核心集重跑，结果见 `optimization/final_benchmark.md`。 | 2026-12-16 已修复。 |
| `DIST-DQ-006` | 2026-12-16 | `quality_report.json` 缺 `dataset_scope`；初版只有 31 项（`--skip-expensive` 跳过 `review`、`entity_person`、`person_alias` 主键与 `review` 外键）。 | 质量报告字段与检查完整性。 | 生成参数为 `--skip-expensive`，且报告写入时未带 scope。 | 脚本增加 `dataset_scope`（由 `DISTRIBUTED_WAREHOUSE` 目录名判断）；完整重跑得到 35 项通过 + 6 项信息项。 | 2026-12-16 已修复。 |
| `DIST-DQ-007` | 2026-12-13 | `load/HADOOP_WINDOWS.md` 的 `winutils.exe` 编译命令引用 `load/winutils_stub.cs`。 | Windows 新环境按文档编译失败。 | 源码实际位于 `load/hadoop-bin/winutils_stub.cs`，文档写错位置。 | 修正编译命令和「本目录」描述，并注明编译产物不入库。 | 2026-12-13 已修复。 |

## 数据限制（非缺陷）

- `entity.year` 缺失 61.78%（67,589 行），`entity.tconst` 缺失 61.77%（67,574 行），`entity_person.ordering` 缺失 39.75%（231,995 行）。与 `docs/01_数据字典与口径.md` 第 5 节一致，不做插补。
- 上述缺失使 B01 只覆盖 41,813 个有年份实体，B07 的主演判定只在有合法 `ordering` 的边上生效；报告与 `docs/04_存储设计/分布式.md` §6 已注明。

## 复核命令

```powershell
python warehouse/distributed/optimization/sanitize_report.py   # DIST-DQ-003：残留绝对路径 0 处
python warehouse/distributed/quality/check_quality.py          # DIST-DQ-006：35 项通过 + 6 信息项
```
