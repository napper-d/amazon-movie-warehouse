# Spark 分布式质量规则

责任人为 R3。检查对象为版本 `20261202` 的 `movie_dw`（Spark 3.5.10，外部表 + Parquet），期望行数取自同版本 manifest。质量脚本通过 Spark SQL 读取全量 Parquet，检查结果写入 `quality_report.json`。 [manifest](../../data/manifest.json) · [检查脚本](../../warehouse/distributed/quality/check_quality.py) · [实测报告](../../warehouse/distributed/quality/quality_report.json)

| 类别 | 规则与判定标准 | 实测 |
| --- | --- | ---: |
| 行数 | 十张业务表逐表与 manifest 比较，差值为 0。 | 10 / 10 |
| 主键 | 各表业务主键唯一，重复行数为 0。 | 10 / 10 |
| 外键 | 通过 `LEFT ANTI JOIN` 检查引用列，孤儿行数为 0。 | 10 / 10 |
| 值域 | 违规行数为 0 才通过，规则见下表。 | 3 / 3 |
| 分区覆盖 | `product` 7 个、`review` 182 个年月分区已注册；`SHOW PARTITIONS` 计数。 | 2 / 2 |
| 空值 | 逐列记录 `NULL` 行数与比率；允许为空的字段只做记录。 | 6 项信息项 |
| **合计** | 报告 `summary.total=35`、`passed=35`、`failed=0`、`informational=6`（另有 6 项空值率） | **35 / 35** |

| 表 | 值域规则 | 判定标准 |
| --- | --- | --- |
| `review` | `range_rating_1_5` | 非空 `rating` 在 1 至 5 之间。 |
| `entity` | `range_entity_year` | 非空 `year` 在 1800 至 2030 之间。 |
| `entity_person` | `range_entity_person_role` | `role` 取 `actor` 或 `director`。 |

`--skip-expensive` 可跳过 `review`、`entity_person`、`person_alias` 的主键检查和 `review` 外键检查；本版报告未使用该模式，完整检查 35 项判定加 6 项信息项。

## 表级测试用例

| 用例 | 期望 | 实测 |
| --- | --- | --- |
| `ROWS_review` 评论行数 | 1,916,021 行 | 差值 0 |
| `ROWS_product` 商品行数 | 253,059 行 | 差值 0 |
| `PK_review` 按 `review_id` 查重 | 主键无重复 | 0 重复 |
| `PK_entity_person` 按 `(entity_id, person_id, role)` 查重 | 主键无重复 | 0 重复 |
| `PK_person_alias` 按 `(person_id, raw_name)` 查重 | 主键无重复 | 0 重复 |
| `FK_review_asin` 通过 ASIN 回查商品 | 每条评论可连接到商品 | 0 孤儿 |
| `FK_entity_person_person` 通过人物回查 | 每条演职边可连接到人物 | 0 孤儿 |
| `null_entity_year` 作品年份缺失 | 记录空值率，允许年份为空 | 67,589 行为空，占 61.78% |
| `null_entity_person_ordering` 演职顺序缺失 | 记录空值率，允许为空 | 231,995 行为空，占 39.75% |
| `range_rating_1_5` 评分范围 | 非空值落在 1–5 | 0 违规 |
| `range_entity_person_role` 角色枚举 | 只取 `actor`/`director` | 0 违规 |
| `PARTITION_review` 年月分区 | 182 个分区 | 182 |
| `PARTITION_product` 商品分类分区 | 7 个分区 | 7 |

`review.rating`、`review.review_date`、`person.name` 的空值率为 0。空值率发现与 `docs/01_数据字典与口径.md` 第 5 节一致：`entity.year` 缺失 61.78%，`entity.tconst` 缺失 61.77%，`entity_person.ordering` 缺失 39.75%，均属源数据限制，不做插补。

从仓库根目录运行。`--skip-expensive` 只适合快速冒烟；正式报告用不带参数的完整检查。

```powershell
python scripts/validate_counts.py --engine distributed
python warehouse/distributed/quality/check_quality.py
```

`quality_report.json` 的 `dataset_scope` 由 `DISTRIBUTED_WAREHOUSE` 目录名判断：默认目录为 `full`，`sample_dw` 为 `sample`。异常记录见[问题台账](../issues/distributed.md)，查询到分区的血缘见 [B02 分布式血缘](../lineage/B02-distributed.md)。
