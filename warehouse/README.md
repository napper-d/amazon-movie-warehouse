# warehouse

三套存储各自独立，只共享逻辑契约与查询接口。

| 目录 | 存储 | 负责人 |
| --- | --- | --- |
| `relational/` | PostgreSQL / openGauss | R2 |
| `distributed/` | Hive / Spark SQL | R3 |
| `graph/` | Neo4j | R4 |

每个库包含：

- `ddl/`：建表、约束、索引
- `load/`：装载脚本与行数校验
- `queries/`：查询实现
- `optimization/`：优化前后实现与执行计划
- `quality/`：质量报告
- `adapter.py`：适配器入口
- `README.md`：本地环境与运行方式

适配器协议见 `docs/00_架构与接口.md`。
