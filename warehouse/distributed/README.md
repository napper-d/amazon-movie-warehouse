# 分布式数仓（R3）

引擎：Spark 3.5.10 + Hive 兼容 DDL（`catalogImplementation=hive`，嵌入式 Derby metastore）。

本目录实现 `docs/07_任务与协作.md` 中 R3 的 H1–H8。

## 1. 目录

| 路径 | 内容 |
| --- | --- |
| `ddl/01_create_tables.sql` | 10 张业务表 DDL：分区、分桶、外部表 |
| `load/export_parquet.py` | SQLite 交付包 → Parquet（H2） |
| `load/init_tables.py` | 建库建表 + 分区注册 + 统计信息（H3） |
| `load/hadoop-bin/` | Windows 原生库：`hadoop.dll` + `winutils.exe` 桩 |
| `load/HADOOP_WINDOWS.md` | Windows 环境搭建与踩坑记录 |
| `queries/B01–B09、B11.sql` | Spark SQL（核心集 + 分布式特色集，含 B03/B04） |
| `optimization/` | 分区裁剪、分桶、广播、CBO、文件合并的前后对比（H5） |
| `quality/` | `counts.json`、`quality_report.json`（H6） |
| `adapter.py` | 适配器入口（JSON Lines 协议） |
| `hadoop_env.py` | Spark 会话与 Hadoop 环境的统一配置 |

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
> 中文路径会导致 `hadoop.dll` 定位失败。建议放在 `C:/dev/amazon-movie-warehouse`。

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
$env:HADOOP_HOME = "C:\dev\amazon-movie-warehouse\warehouse\distributed\load\hadoop-bin"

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
$env:HADOOP_HOME = "C:\dev\amazon-movie-warehouse\warehouse\distributed\load\hadoop-bin"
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

数据版本 `20261202`，抽样库 `20261202-sample`，机器：32 逻辑核 / 32 GB / Temurin 21。

| 查询 | 行数 | golden | median_ms | min_ms | max_ms |
| --- | ---: | --- | ---: | ---: | ---: |
| B01 年度电影数 | 120 | match | 631.016 | 601.219 | 691.364 |
| B02 年度评论量与均分 | 15 | match | 864.472 | 850.086 | 1045.109 |
| B03 月度评论量 | 12 | match | 726.974 | 706.594 | 1020.800 |
| B03 季度评论量 | 4 | match | 629.373 | 572.760 | 858.011 |
| B04 周几评论量 | 7 | match | 1086.689 | 881.141 | 1421.543 |
| B05 片名检索与版本数 | 7 | match | 1932.540 | 1781.497 | 2167.173 |

装载行数与 manifest 逐表一致（`scripts/validate_counts.py` 校验通过）。

> 抽样库数据量小，Spark 的 JVM 启动与任务调度开销占主导，耗时显著高于 SQLite 参考实现。
> 这不是实现问题，而是小数据量下的正常现象；全量数据与优化对比见 `optimization/`。

## 5. 已踩的 Spark 语法坑

| 写法 | 现象 | 正确写法 |
| --- | --- | --- |
| `sequence(d1, d2, interval 1 month)` | `PARSE_SYNTAX_ERROR` | `add_months(date, n)` + 整数偏移 |
| `quarter(date)` 作函数 | `PARSE_SYNTAX_ERROR`（保留字） | `CAST((month(d)-1)/3 AS INT)+1` |
| `CASE WHEN 'quarter' = ...` | `PARSE_SYNTAX_ERROR` | 避免该字面量出现在 CASE 条件，改用 `length(...)` 判断 |
| `'{param}'` 占位符加引号 | 注入后变成 `''value''` | 占位符**不带引号**，由 adapter 的 `_sql_literal` 注入 |

## 6. 状态

- [x] H1 Hive 模型设计（DDL、分区、分桶）
- [x] H2 数据导出（SQLite → Parquet）
- [x] H3 装载（外部表、分区注册、统计信息）
- [x] H4 查询实现（B01–B09、B11 全部 golden match；含 B03/B04 月度/季度）
- [x] H5 优化对比（`optimization/experiment_report.json`：分区裁剪、广播、分桶、CBO、文件合并，全量实测）
- [x] H6 质量报告（`quality/counts.json`、`quality/quality_report.json`；2026-12-14 全量复跑 31 项通过、0 失败、6 项 informational）
- [x] H7 文档（`docs/04_存储设计/分布式.md`；报告第 4 章、PPT 分布式页待组员交稿）
- [x] H8 环境支持（部署说明、导出脚本、Windows 踩坑记录）

### 6.1 与 DataTrust 对齐

本机改由常驻容器 `movie-spark-local` 提供适配器，数据放在 Docker 卷 `spark_warehouse`，不再使用 Windows 绑定挂载：

```bash
docker exec -i -w /repo movie-spark-local python3 warehouse/distributed/adapter.py --serve
```

端点、库名、表名与重装步骤见 `docs/10_本地运行环境.md`。2026-12-14 本机三库都已切到全量
`20261202`：Spark 侧 10 张表 3,856,944 行，8 条核心查询与另外两库逐行一致，单次请求耗时见
`docs/10` §5.1。全量 runner 的 CSV/JSON 仍按仓库规则不入库。
