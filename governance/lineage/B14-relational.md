# B14 哈利波特系列溯源

R2 使用 B14 展示片名统计如何追溯到作品、商品和去重评论。默认关键词为 `Harry Potter`，在展示片名中按英文大小写不敏感的字面子串匹配。第一部作品按上映年、片名和作品 ID 升序确定，空年份排在最后。 [查询目录](../../bench/catalog/queries.yaml) · [PostgreSQL SQL](../../warehouse/relational/queries/B14.sql)

## 数据链路和指标

1. 版本 `20261202` 的 SQLite 交付包保存 `entity`、`entity_product` 和 `review`。全量装载器按列复制到 `relational_full` 同名表，按 manifest 校验行数。 [源包 manifest](../../data/manifest.json) · [全量装载器](../../warehouse/relational/load/full_tables.py)
2. 抽样验收使用 `20261202-sample`。抽样器按作品分层抽取，再按作品 ID 带出商品关系，通过 ASIN 带出关联评论。PostgreSQL 抽样路径依次读取 `relational_sample.dim_entity`、`bridge_entity_product` 和 `fact_review`。 [抽样器](../../scripts/make_sample.py) · [抽样装载说明](../../warehouse/relational/README.md)
3. 查询从命中的作品反查关联的 ASIN，再按 ASIN 反查评论。runner 用同一抽样 SQLite 生成的 golden 检查输出列和结果值。 [SQLite 参考 SQL](../../bench/catalog/reference/B14.sql) · [抽样 golden](../../bench/catalog/golden/B14.json)

| 输出 | 来源和计算方式 |
| --- | --- |
| `entity_count` | 以 `entity.display_title` 筛片名，按 `entity_id` 计命中作品。 |
| `product_count` | 通过 `entity_product.entity_id` 关联命中作品，汇总各作品的去重 ASIN 数。 |
| `review_count` | 通过 `review.asin` 关联命中 ASIN，按去重事实中的 `review_id` 计数。 |
| `first_entity_id`、`first_title`、`first_year`、`first_version_count` | 取排序第一的作品，其 `entity_id`、`display_title`、`year`、`size` 直接来自作品表。 |
| `first_product_count`、`first_review_count` | 取同一作品经桥表与事实表算出的商品数和去重评论数。 |

## 已核验实例

抽样接口返回 **1 部作品、9 个商品、0 条评论**。唯一命中的作品 `EB000ZECQ08` 上映于 2009 年。源包中的代表商品为 `B000ZECQ08`，作品的 9 个 ASIN 在全量源包、抽样 SQLite 和 PostgreSQL 抽样桥表逐条一致。这组 ASIN 在源包和 PostgreSQL 全量评论表中也均查得 0 条评论。5 次抽样 runner 均与 golden 一致，结果 SHA-256 为 `c87b0ed5aaae33f403c874e0eaeb119932c966369f282775d011dd213a148670`。 [抽样 runner](../../bench/results/20261202/final/B14-sample-runner.json)

从仓库根目录使用已装载的 PostgreSQL 抽样库复查这组商品及其评论。完整输出可用关系型运行指南的 B14 runner 命令复现。

```sql
SELECT ep.asin, COUNT(r.review_id) AS review_count
FROM relational_sample.bridge_entity_product AS ep
LEFT JOIN relational_sample.fact_review AS r ON r.asin = ep.asin
WHERE ep.entity_id = 'EB000ZECQ08'
GROUP BY ep.asin
ORDER BY ep.asin;
```

将 B14 PostgreSQL 查询中的三个抽样表改为 `relational_full` 的 `entity`、`entity_product`、`review` 后，结果与全量 SQLite 参考查询逐列一致，得到 **48 部作品、95 个商品、1,202 条评论**。全量排序第一的作品为 `EB00005UF8H`，上映于 2001 年。全量结果 SHA-256 为 `5121fcc703c4d5ad48b6e8fc31e15d3941e8a2579a4e541725cb6a9705fe0565`。 [全量与抽样对照证据](../../bench/results/20261202/final/governance-evidence.json) · [B14 运行说明](../../warehouse/relational/README.md#b14-哈利波特系列溯源)
