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

## R3 Spark 分布式交接

| 材料 | 内容 |
| --- | --- |
| [Spark 分布式质量规则](quality_rules/distributed.md) | 10 张表行数、主键、外键、值域与分区覆盖；35 项通过、6 项信息项 |
| [Spark 分布式问题台账](issues/distributed.md) | DIST-DQ-001～007 的发现、处置、复核命令与源数据缺失限制 |
| [B02 分布式血缘](lineage/B02-distributed.md) | 从交付包追到 Parquet 分区、Spark 外部表、查询与 golden 的示例 |
| [Spark 最终全量复测](../warehouse/distributed/optimization/final_benchmark.md) | 全量 8 条核心查询耗时、行数和哈希核对 |

## R4 Neo4j 交接

| 材料 | 内容 |
| --- | --- |
| [图库质量规则](quality_rules/graph.md) | 10 张表映射、24 项统一检查、11 项图专项检查与复跑命令 |
| [图库问题台账](issues/graph.md) | 6 类问题、影响范围、处置和核对结果 |
| [B05 图库血缘](lineage/B05-graph.md) | 中文别名到作品、商品与评论边的追溯示例 |
| [源包异常复核](../warehouse/graph/quality/graph_issues.json) | 缺失 ID 集合及 8 条异常票数的比对结果 |

### R4 答辩交接

- 第 10 页可以用《致命魔术》说明图库血缘。中文别名指向 The Prestige，作品下有两个商品页，分别有 0 条和 497 条评论。汇总为 497 条评论，两个商品页都保留。
- 第 11 页可将图库后续工作更新为扩展中文别名覆盖并复核同名候选。当前 9,169 个作品实体有中文别名，另有 224 个检索键各自对应多个作品。三个数据库均已有规则、台账和血缘示例。
