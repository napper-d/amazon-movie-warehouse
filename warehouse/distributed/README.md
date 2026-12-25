# 分布式数仓（R3）

引擎：Spark 3.5.10 + Hive 兼容 DDL（`catalogImplementation=hive`，嵌入式 Derby metastore）。

本目录实现 `docs/07_任务与协作.md` 中 R3 的 H1–H8。

## 1. 目录

| 路径 | 内容 |
| --- | --- |
| `ddl/01_create_tables.sql` | 10 张业务表 DDL：分区、外部表、字段映射 |
| `ddl/02_title_lookup_9169.sql` | 9169 扩展版片名别名外部表 DDL |
| `load/export_parquet.py` | SQLite 交付包 → Parquet（H2） |
| `load/init_tables.py` | 建库建表 + 分区注册 + 统计信息（H3） |
| `load/load_title_lookup.py` | 导入 9169 扩展版 `title_lookup.csv`，校验并导出 `pairs.csv` |
| `load/hadoop-bin/` | Windows 原生库：`hadoop.dll` + `winutils.exe` 桩 |
| `load/HADOOP_WINDOWS.md` | Windows 环境搭建与踩坑记录 |
| `queries/B01–B09、B11.sql` | Spark SQL（核心集 8 条 + 分布式特色集 B03/B04） |
| `optimization/run_experiments.py` | 五组优化对比实验（H5） |
| `optimization/experiment_report.json` | 实验原始数据（执行计划已脱敏） |
| `optimization/sanitize_report.py` | 清洗报告中本机绝对路径 |
| `quality/check_quality.py` | 行数/主键/外键/空值/值域/分区检查（H6） |
| `quality/quality_report.json` | 质量报告，35 项检查 |
| `quality/counts.json` | 装载行数，供 `scripts/validate_counts.py` 读取 |
| `quality/check_title_search.py` | 9169 扩展版 B05 的 32 个用例验收 |
| `quality/check_title_search_b14.py` | 9169 扩展版 B14 的 5 个用例验收（9 列契约） |
| `adapter.py` | 适配器入口（JSON Lines 协议） |
| `hadoop_env.py` | Spark 会话与 Hadoop 环境的统一配置 |
| `title_search.py`、`series_keyword.csv` | 共享片名解析函数（复制自 9169 工具包 `common/`） |

## 2. 数据模型

### 分区

| 表 | 分区列 | 理由 |
| --- | --- | --- |
| `review` | `review_year`, `review_month` | 191.6 万行最大表；B02 按年裁剪、B03 按年月裁剪 |
| `product` | `v8_class` | 253,059 行；B02–B04 过滤 `movie` 时只读一个分区 |

### 分桶

| 表 | 分桶键 | 桶数 |
| --- | --- | ---: |
| `person` | `person_id` | 16 |
| `person_alias` | `person_id` | 16 |
| `entity_person` | `entity_id` | 16 |

`person` 与 `person_alias` 同键分桶，join 时可走桶级 join 免 shuffle。

### 为什么不用 Hive metastore

Windows 上 Hive metastore 依赖 Hadoop 文件系统 API，需要 `winutils.exe` 与 `hadoop.dll`。
本项目所有表都是**外部表 + 显式 LOCATION**，用 Spark 内置 Hive catalog + 嵌入式 Derby
即可获得持久化元数据，DDL 语法（`PARTITIONED BY` / `CLUSTERED BY ... INTO n BUCKETS`）完全一致。

## 3. 本地运行

### 3.1 前置条件

| 项 | 要求 |
| --- | --- |
| Python | 3.10+ |
| Java | 17 或 21（本项目在 Temurin 21 上验证） |
| Python 包 | `pyspark==3.5.10`、`pyarrow` |
| Hadoop 原生库 | `load/hadoop-bin/bin/hadoop.dll` + `winutils.exe` |

安装：

```powershell
python -m pip install pyspark==3.5.10 pyarrow -i https://mirrors.aliyun.com/pypi/simple/
```

`winutils.exe` 由 `load/winutils_stub.cs` 编译生成（见 `load/HADOOP_WINDOWS.md`），
`hadoop.dll` 需从 Hadoop winutils 发行包获取。

> **仓库路径必须是纯英文。** Windows 上 JVM 的 `sun.jnu.encoding` 默认为 GBK，
> 中文路径会导致 `hadoop.dll` 定位失败。建议放在纯英文路径，例如 `<仓库路径>`。

### 3.2 配置

```powershell
Copy-Item .env.example .env
# 编辑 .env，填写 MOVIE_DATA_DB
```

```dotenv
MOVIE_DATA_DB=D:/data/交付数据包_20261202/电影数据交付包.sqlite
```

### 3.3 全量装载

```powershell
$env:HADOOP_HOME = "<仓库路径>\warehouse\distributed\load\hadoop-bin"

# 1. SQLite -> Parquet（约 3 分钟，输出 1.3 GB）
python warehouse/distributed/load/export_parquet.py

# 2. 建表 + 分区注册 + 统计信息
python warehouse/distributed/load/init_tables.py

# 3. 行数校验
python scripts/validate_counts.py --engine distributed
```

预期最后一行：`校验通过：10 张业务表行数与 manifest 一致`。

### 3.4 抽样库装载（用于 golden 校验）

golden 是抽样库的标准答案，必须用抽样数据建一套独立的表：

```powershell
$env:HADOOP_HOME = "<仓库路径>\warehouse\distributed\load\hadoop-bin"
$env:DISTRIBUTED_WAREHOUSE = "C:\dev\amazon-movie-warehouse\warehouse\distributed\data\sample_dw"
$env:DISTRIBUTED_METASTORE = "$env:DISTRIBUTED_WAREHOUSE\metastore_db"

python warehouse/distributed/load/export_parquet.py --source data/sample.sqlite
python warehouse/distributed/load/init_tables.py --skip-analyze
```

`DISTRIBUTED_WAREHOUSE` 与 `DISTRIBUTED_METASTORE` 让抽样与全量两套数据完全隔离，
互不污染。

### 3.5 冒烟

单次查询：

```powershell
python warehouse/distributed/adapter.py --once --query B01
```

基准验收：

```powershell
python bench/runner.py --query B01 --engine distributed `
  --adapter warehouse/distributed/adapter.py `
  --dataset-version 20261202-sample `
  --golden bench/catalog/golden/B01.json
```

### 3.6 环境变量

| 变量 | 默认 | 用途 |
| --- | --- | --- |
| `HADOOP_HOME` | 自动指向 `load/hadoop-bin` | Hadoop 原生库 |
| `DISTRIBUTED_WAREHOUSE` | `warehouse/distributed/data` | Parquet 根目录 + Spark warehouse |
| `DISTRIBUTED_METASTORE` | `<warehouse>/metastore_db` | Derby metastore |
| `SPARK_MASTER` | `local[*]` | Spark master |
| `SPARK_DRIVER_MEMORY` | `6g` | driver 内存 |
| `SPARK_LOG_LEVEL` | `WARN` | 日志级别 |

## 4. 验收状态

数据版本 `20261202`（全量）与 `20261202-sample`（抽样）；机器：32 逻辑核 / 32 GB / Temurin 21。

### 4.1 查询验收（抽样库）

预热 1 次、正式 5 次，全部 `golden=match`：

| 查询 | 行数 | median_ms | min_ms | max_ms |
| --- | ---: | ---: | ---: | ---: |
| B01 年度电影数 | 120 | 612.854 | 595.735 | 656.992 |
| B02 年度评论量与均分 | 15 | 845.380 | 723.531 | 998.103 |
| B03 月度评论量 | 12 | 560.721 | 484.416 | 619.582 |
| B03 季度评论量 | 4 | 541.310 | 481.684 | 637.412 |
| B04 周几评论量 | 7 | 864.170 | 799.921 | 1043.657 |
| B05 片名检索与版本数 | 7 | 1856.147 | 1751.754 | 2081.774 |
| B06 导演作品数 | 1 | 377.511 | 316.095 | 468.313 |
| B07 演员参演/主演 | 2 | 442.945 | 396.349 | 664.182 |
| B08 类型电影数 | 25 | 520.638 | 467.023 | 671.988 |
| B09 演员合作 TopN | 20 | 580.153 | 522.926 | 776.079 |
| B11 高分电影 TopN | 20 | 1725.958 | 1641.451 | 2065.843 |

核心对比集 8 条（B01/B02/B05/B06/B07/B08/B09/B11）与分布式特色集 B03/B04 全部通过。

> B03 的月度与季度是同一 `query_id` 的两种参数，runner 的结果文件按 `query_id` 命名，
> 因此 `bench/results/.../distributed/B03.json` 只保留最后一次运行（季度版）。
> 上表两个数字来自各自的独立运行，均由 `--golden` 校验为 `match`。

装载行数与 manifest 逐表一致（`scripts/validate_counts.py` 校验通过）。

> 抽样库数据量小，Spark 的 JVM 启动与任务调度开销占主导，耗时显著高于 SQLite 参考实现。
> 这不是实现问题，而是小数据量下的正常现象；全量数据与优化对比见 4.2、4.3。

### 4.2 全量核心集（runner）

全量 `20261202`，预热 1 次、正式 5 次，`--no-golden`（golden 是抽样库答案，全量不能直接比对）。
行数与关系型全量结果一致：

| 查询 | 行数 | median_ms | min_ms | max_ms |
| --- | ---: | ---: | ---: | ---: |
| B01 年度电影数 | 120 | 636.561 | 578.983 | 678.947 |
| B02 年度评论量与均分 | 16 | 3907.827 | 3817.029 | 4285.364 |
| B05 片名检索与版本数 | 20 | 8107.753 | 7988.109 | 8494.433 |
| B06 导演作品数 | 1 | 563.371 | 530.369 | 751.168 |
| B07 演员参演/主演 | 4 | 856.044 | 791.766 | 1144.512 |
| B08 类型电影数 | 27 | 648.591 | 546.228 | 746.303 |
| B09 演员合作 TopN | 20 | 2946.546 | 2860.987 | 3413.593 |
| B11 高分电影 TopN | 20 | 8155.963 | 8025.480 | 8410.514 |

详细说明见 `optimization/final_benchmark.md`；B02、B03、B04 现按 `review_year` 分区列过滤。

### 4.3 优化对比（全量数据）

脚本 `optimization/run_experiments.py`，预热 1 次、正式 5 次，原始数据见
`optimization/experiment_report.json`（执行计划已脱敏，不含本机路径）。

| 优化项 | 基线 | 优化后 | 变化 | 判断 |
| --- | ---: | ---: | ---: | --- |
| 分区裁剪 | 2872.0 ms | 454.0 ms | **−84.2%** | 有效 |
| 广播 join | 392.7 ms | 506.8 ms | +29.1% | 单机为负 |
| 分桶 join | 216.9 ms | 432.6 ms | +99.4% | 单机为负 |
| CBO | 7759.6 ms | 7811.5 ms | +0.7% | 无差异 |
| 文件合并 | 7214.9 ms | 3173.6 ms | **−56.0%** | 有效 |

关键结论：

- **分区裁剪必须直接比较分区列**。写成 `YEAR(r.review_date) = 2010` 无法下推，
  实测没有收益；改成 `r.review_year = 2010` 后才生效。
- **广播 join 与分桶 join 的收益依赖跨节点网络**。单机 `local[*]` 下 shuffle 不走网络，
  广播反而要向 32 个 task 分发小表副本，分桶副本的桶数也与并行度不匹配，两者均为负收益。
- **文件合并属于「减少要读的数据量」**，任何部署形态都有效。

详细分析与执行计划对比见 `docs/04_存储设计/分布式.md` 第 5 节。

### 4.4 数据质量

`quality/check_quality.py` 输出 `quality/quality_report.json`，35 项检查全部通过，另有 6 项空值率信息：

| 类别 | 项数 | 结果 |
| --- | ---: | --- |
| 行数（vs manifest） | 10 | 全部 pass |
| 主键唯一性 | 10 | 全部 pass |
| 外键孤儿 | 10 | 全部 pass |
| 值域 | 3 | 全部 pass |
| 分区覆盖 | 2 | product 7 个、review 182 个，pass |
| 空值率 | 6 | 记录性检查（info） |

空值率关键数据：`entity.year` 61.78%、`entity.tconst` 61.77%、
`entity_person.ordering` 39.75%，与 `docs/01_数据字典与口径.md` 第 5 节一致。

## 5. 已踩的 Spark 语法坑

| 写法 | 现象 | 正确写法 |
| --- | --- | --- |
| `sequence(d1, d2, interval 1 month)` | `PARSE_SYNTAX_ERROR` | `add_months(date, n)` + 整数偏移 |
| `quarter(date)` 作函数 | `PARSE_SYNTAX_ERROR`（保留字） | `CAST((month(d)-1)/3 AS INT)+1` |
| `CASE WHEN 'quarter' = ...` | `PARSE_SYNTAX_ERROR` | 避免该字面量出现在 CASE 条件，改用 `length(...)` 判断 |
| `'{param}'` 占位符加引号 | 注入后变成 `''value''` | 占位符**不带引号**，由 adapter 的 `_sql_literal` 注入 |
| `GROUP BY` 混用 join 列再按别名排序 | `MISSING_AGGREGATION`（B09） | 先按 pair 聚合，再 join 取姓名 |
| 声明 `CLUSTERED BY` 但文件未分桶 | `INVALID_BUCKET_FILE`（B06/B07/B09） | 去掉 DDL 分桶声明，分桶改为实验对照 |
| `ordering NOT GLOB '*[^0-9]*'` | SQLite 专有语法 | Spark 用 `RLIKE '^[0-9]+$'` |

## 6. 状态

- [x] H1 Hive 模型设计（10 表 DDL、分区、字段映射，已核对真实 schema）
- [x] H2 数据导出（SQLite → Parquet，全量 10 表 1284 MB）
- [x] H3 装载（外部表、分区注册、统计信息，行数与 manifest 一致）
- [x] H4 查询实现（B01–B09、B11 全部 golden match：核心集 8 条 + 特色集 B03/B04）
- [x] H5 优化对比（五组实验，分区裁剪 −84.2%、文件合并 −56.0%）
- [x] H6 质量报告（`quality_report.json`，35 项检查全部通过，另有 6 项 informational）
- [x] H7 文档（`docs/04_存储设计/分布式.md` 已补全实测结果）
- [x] H8 环境支持（部署说明、导出脚本、Windows 踩坑记录）

### 6.1 本地常驻适配器

本机由常驻容器 `movie-spark-local` 提供适配器，数据放在 Docker 卷 `spark_warehouse`，不再使用 Windows 绑定挂载：

```bash
docker exec -i -w /repo movie-spark-local python3 warehouse/distributed/adapter.py --serve
```

端点、库名、表名与重装步骤见 `docs/10_本地运行环境.md`。2026-12-14 本机三库都已切到全量
`20261202`：Spark 侧 10 张表 3,856,944 行，8 条核心查询与另外两库逐行一致，单次请求耗时见
`docs/10` §5.1。全量 runner 的 CSV/JSON 仍按仓库规则不入库。2026-12-16 已用 runner 跑出
全量 8 条核心集的正式结果，见 `optimization/final_benchmark.md`。

## 7. 与文档约定的差异

| 文档原约定 | 实际落地 | 原因 |
| --- | --- | --- |
| Hive 3.x + Spark 3.5 | Spark 3.5.10 + Hive 兼容 DDL + 嵌入式 Derby | Windows 上 Hive metastore 依赖 Hadoop 文件系统 API，需 winutils；本项目全部外部表 + 显式 LOCATION，用 Spark 内置 Hive catalog 效果等价，DDL 语法一致 |
| `person`/`entity_person` 分桶 16 | DDL 不分桶，优化实验中动态建桶副本对照 | 导出的 Parquet 未按桶组织，声明分桶触发 `INVALID_BUCKET_FILE` |
| 装载后合并小文件 | 未在装载阶段合并，改在查询侧调 `maxPartitionBytes` | 实测查询侧调整即可获得 −56% 收益，无需重写数据 |

## 8. 跨语言片名查询扩展版（9169）

本扩展为 `extended/full`（全量 20261202）：在 `movie_dw.title_lookup_9169` 导入
`title_lookup.csv`，B05 和 B14 同时走原英文标题子串与中文别名精确匹配两路，合并 `entity_id`
并去重。`title_lookup.csv` 不在仓库中，需要向 R1 获取成品表（SHA-256
`41acd7fa680aa815c2803bb4b0c4a2735945343169996b59b291be5f7e4a3f96`），或按工具包
说明第 6 节本地生成；**别名表和导出的 `pairs.csv` 不要提交到公开仓库**。
本地生成的结果默认在 `title_search_9169/extended/full/title_lookup.csv`，
`load_title_lookup.py` 会自动识别这个位置，也可显式传 `--csv`。

```powershell
# 1. 导入 title_lookup.csv：校验 → Parquet → 建外部表 → 校验 → 导出 pairs.csv
python warehouse/distributed/load/load_title_lookup.py --csv D:\data\title_lookup.csv

# 2. 用工具包 check.py 核对 CSV 与从 Spark 表导出的 pairs.csv（两条 PASS）
python -X utf8 -B title_search_9169/check.py --lookup D:\data\title_lookup.csv --pairs data/title_lookup_pairs.csv

# 3. 跑 29 个通用 B05 + 3 个扩展 B05 用例，写 quality/title_search_9169_report.json
python warehouse/distributed/quality/check_title_search.py

# 4. 跑 B14 的 5 个用例（按当前 9 列契约），写 quality/title_search_9169_b14_report.json
python warehouse/distributed/quality/check_title_search_b14.py
```

说明：

- 装载前需已执行全量 `init_tables.py`，且 `movie_dw.entity` 等基础表已存在；
  `load_title_lookup.py` 用 `--recreate` 重建表后仍指向同一 Parquet 目录，数据文件保留。
- 共享解析函数 `title_search.py` 与 `series_keyword.csv` 保持同目录。本轮先复制自
  9169 工具包的 `common/`（文件哈希与 `version.json` 一致），R1 提供统一共享位置后可改导入路径。
- B05、B14 的 SQL 占位符由 `{keyword}` 改为 `{title_term}` 与 `{alias_key}`；adapter 内部调用
  `resolve_title(keyword)` 解析后再注入，空白关键词返回错误消息 `请输入片名`。
- 用例正确性以 `title_search_9169/expected.json`、`extended_cases.json` 为准；B05 跑
  29 + 3 = 32 项，B14 跑 5 项（按 master 当前 9 列契约，工具包 B14 仍是旧 6 列）。
- 抽样库如需继续跑旧 B05 golden：在抽样环境重跑 `init_tables.py`（会创建空的
  `title_lookup_9169` 表），B05 等价于原英文标题检索；已用空表验证旧 golden 仍 `match`。

2026-12-23 实测（全量 `extended/full`）：`title_lookup.csv` 的 SHA-256 与工具包一致，
导入 14,299 行，`check.py` 对源 CSV 和 Spark 导出的 `pairs.csv` 两次 `PASS`；
32 个 B05 用例全部通过，报告见 `quality/title_search_9169_report.json`。

2026-12-25 按全面覆盖口径补齐 B14：`B14.sql` 同样改为标题 + 中文别名两路 `UNION`
去重，保留当前 9 列输出与排序。全量实测 B14 5/5 通过、默认参数回归通过，报告见
`quality/title_search_9169_b14_report.json`。
