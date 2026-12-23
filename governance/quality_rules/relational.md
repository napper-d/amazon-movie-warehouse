# PostgreSQL 关系型质量规则

责任人为 R2。检查对象为版本 `20261202` 的 `movie_dw` 库下的 `public`（由 `RELATIONAL_SCHEMA` 指定），期望行数取自同版本 manifest。质量脚本在只读、可重复读事务中执行，核对实时数据和实际约束。 [manifest](../../data/manifest.json) · [检查脚本](../../warehouse/relational/quality/check_full.py) · [实测报告](../../warehouse/relational/quality/quality_report.json)

| 类别 | 规则与判定标准 | 实测 |
| --- | --- | ---: |
| 行数 | 十张业务表逐表与 manifest 比较，差值为 0。 | 10 / 10 |
| 主键 | 实际主键列与设计一致，主键约束已验证，键空值与完整主键重复行均为 0。 | 10 / 10 |
| 外键 | 实际外键及目标列与设计一致，约束已验证，所有非空外键值均能找到父表行。 | 11 / 11 |
| 完整性 | 逐列记录 SQL `NULL` 计数与比率。仅必填列有空值时判失败。 | 76 / 76 |
| 值域 | 按下表统计违规行数，允许为空的字段按非空值检查。违规行数为 0 才通过。 | 12 / 13 |
| **合计** | | **119 / 120** |

| 表 | 值域规则 ID | 判定标准 |
| --- | --- | --- |
| `product` | `v8_class_enum` | 取值为 `movie`、`not_applicable`、`non_movie`、`series`、`concert_or_other`、`collection` 或 `uncertain`。 |
| `review` | `rating_range`、`review_date_iso` | 非空评分在 1 至 5。非空评论日期必须为有效的 `YYYY-MM-DD`。 |
| `review` | `helpful_votes_nonnegative`、`helpful_yes_le_total`、`duplicate_count_positive` | 票数非负，有用票不超过总票数，`duplicate_count` 至少为 1。 |
| `entity` | `entity_size_positive`、`entity_year_conflict_flag` | 作品版本数至少为 1，年份冲突标记取 0 或 1。 |
| `genre_dim` | `genre_status_enum` | 状态取 `active` 或 `inactive`。 |
| `product_genre`、`entity_genre` | `product_genre_source_enum`、`entity_genre_source_enum` | 来源取 `imdb` 或 `amazon`。 |
| `entity_person` | `role_enum`、`entity_person_sources_enum` | 角色取 `actor` 或 `director`。来源取 `imdb`、`page` 或 `imdb,page`。 |

## 表级测试用例

| 用例 | 期望 | 实测 |
| --- | --- | --- |
| `ROWS_review` 评论行数 | 1,916,021 行 | 差值 0 |
| `PK_entity_genre` 按 `(entity_id, genre_id, source)` 查重 | 主键无空值或重复 | 0 空值，0 重复 |
| `FK_review_asin` 通过 ASIN 回查商品 | 每条评论可连接到商品 | 0 孤儿 |
| `NULL_entity_year` 作品年份缺失 | 记录空值率，允许年份为空 | 67,589 行为空，占 61.78% |
| `rating_range`、`review_date_iso` | 非空值落在有效范围 | 0 违规 |
| `helpful_yes_le_total` 票数关系 | 0 违规 | 8 条源包异常，规则失败 |

在仓库根目录配置 `RELATIONAL_DSN` 后运行。脚本总是为成功执行的检查生成报告，有规则失败时退出码为 `1`，执行失败时为 `2`。

```powershell
.\.venv\Scripts\python.exe scripts/validate_counts.py --engine relational
.\.venv\Scripts\python.exe warehouse/relational/quality/check_full.py
```

票数异常按 `REL-DQ-001` 交接。跨库结果一致性使用各库 runner 的规范化结果哈希，关联 PostgreSQL 最终复测记录。 [问题台账](../issues/relational.md) · [最终复测](../../warehouse/relational/optimization/final_benchmark.md)
