# 数据治理

| 目录 | 内容 |
| --- | --- |
| `quality_rules/` | 三库共用的质量规则与 test case 模板 |
| `lineage/` | 表、字段、查询与 ETL 的血缘 |
| `issues/` | 问题台账与修复记录 |

元数据（数据版本、表说明、负责人）统一记录在 `docs/01_数据字典与口径.md`。

## R2 PostgreSQL 交接

| 材料 | 内容 |
| --- | --- |
| [关系型质量规则](quality_rules/relational.md) | 检查口径、表级用例、质量报告和复跑命令 |
| [关系型问题台账](issues/relational.md) | 有用票超过总票数的源包异常、影响及复核 SQL |
| [B14 关系型血缘](lineage/B14-relational.md) | 从交付包追到 PostgreSQL、查询输出和 golden 验收的示例 |
| [PostgreSQL 最终全量复测](../warehouse/relational/optimization/final_benchmark.md) | 供 R1 汇总的 8 条核心查询耗时、行数和哈希核对 |
