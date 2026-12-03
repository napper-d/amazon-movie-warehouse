# 分布式数仓（R3）

引擎：Hive / Spark SQL

## 目录

| 路径 | 内容 |
| --- | --- |
| `ddl/` | 库表 DDL、分区、分桶、外部表 |
| `load/` | SQLite → Parquet/CSV → Hive 装载脚本 |
| `queries/` | 核心对比集 Spark SQL；分布式特色集 B03–B04 |
| `optimization/` | 分区裁剪、分桶、广播、CBO 与文件合并 |
| `quality/` | `quality_report.json` 与检查说明 |
| `adapter.py` | 适配器入口 |

## 本地运行

[todo] 连接配置、初始化、装载与冒烟命令。

## 状态

[todo] 模型、装载、查询、优化进度。
