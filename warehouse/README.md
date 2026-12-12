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

质量报告模板已在每个库的 `quality/` 下：

```text
quality/counts.example.json          # 行数，给 validate_counts.py 用
quality/quality_report.example.json  # 行数 + 主键 + 外键 + 空值 + 值域
```

复制为 `counts.json` / `quality_report.json` 后，用本库的检查脚本重新生成，不要直接提交模板。字段与检查项 `id` 见 `docs/05_数据治理.md`。

- `adapter.py`：适配器入口
- `README.md`：本地环境与运行方式

适配器协议见 `docs/00_架构与接口.md`。
