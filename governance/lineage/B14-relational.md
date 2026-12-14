# B14 哈利波特系列溯源

R2 使用 B14 展示片名统计如何追溯到作品、商品和去重评论。默认关键词为 `Harry Potter`，在展示片名中按英文大小写不敏感的字面子串匹配。查询按实体一行输出，命中实体按上映年、片名和作品 ID 升序排列，空年份排在最后；每个实体的商品版本聚合到 `products` 字段，展开后可核对具体 ASIN。 [查询目录](../../bench/catalog/queries.yaml) · [PostgreSQL SQL](../../warehouse/relational/queries/B14.sql)

## 数据链路和指标

1. 版本 `20261202` 的 SQLite 交付包保存 `entity`、`entity_product`、`product` 和 `review`。全量装载器按列复制到 `relational_full` 同名表，按 manifest 校验行数。 [源包 manifest](../../data/manifest.json) · [全量装载器](../../warehouse/relational/load/full_tables.py)
2. 抽样验收使用 `20261202-sample`。抽样器按作品分层抽取，再按作品 ID 带出商品关系，通过 ASIN 带出关联评论。PostgreSQL 抽样路径依次读取 `relational_sample.dim_entity`、`bridge_entity_product`、`dim_product` 和 `fact_review`。 [抽样器](../../scripts/make_sample.py) · [抽样装载说明](../../warehouse/relational/README.md)
3. 查询从命中的作品反查关联的 ASIN，再按 ASIN 反查评论；商品版本与评论数在子查询里先按 ASIN 聚合，避免对每条评论重复计数。runner 用同一抽样 SQLite 生成的 golden 检查输出列和结果值。 [SQLite 参考 SQL](../../bench/catalog/reference/B14.sql) · [抽样 golden](../../bench/catalog/golden/B14.json)

| 输出 | 来源和计算方式 |
| --- | --- |
| `entity_id`、`display_title`、`year` | 以 `entity.display_title` 筛片名，直接输出命中作品的主键、片名和上映年。 |
| `product_count` | 通过 `entity_product.entity_id` 关联命中作品，按 `asin` 去重计数，即该实体的商品版本数。 |
| `review_count` | 通过 `review.asin` 关联该实体的全部 ASIN，按 `review_id` 计数；无评论时为 0。 |
| `products` | 该实体的商品版本 JSON 对象，键为 `asin`，值为 `product_title`、`v8_class`、`media_format`、`review_count`；条目数与 `product_count` 一致。 |

`entity.size` 与 `entity_product` 的去重 ASIN 数恒等（全量 109,402 个实体逐一核对），所以界面只保留“版本数”一列，不再重复展示“商品数”。

## 已核验实例

抽样接口返回 **1 行、9 个商品版本、0 条评论**。唯一命中的作品 `EB000ZECQ08` 上映于 2009 年，`products` 中有 9 个 ASIN。源包中的代表商品为 `B000ZECQ08`，作品的 9 个 ASIN 在全量源包、抽样 SQLite 和 PostgreSQL 抽样桥表逐条一致。这组 ASIN 在源包和 PostgreSQL 全量评论表中也均查得 0 条评论。5 次抽样 runner 均与 golden 一致，结果 SHA-256 为 `81d2dfc18a5829a28e8dfe1a4a3261d11f742c324e88f6ffa7e116e5961667ea`。

从仓库根目录使用已装载的 PostgreSQL 抽样库复查这组商品及其评论。完整输出可用关系型运行指南的 B14 runner 命令复现。

```sql
SELECT ep.asin, COUNT(r.review_id) AS review_count
FROM relational_sample.bridge_entity_product AS ep
LEFT JOIN relational_sample.fact_review AS r ON r.asin = ep.asin
WHERE ep.entity_id = 'EB000ZECQ08'
GROUP BY ep.asin
ORDER BY ep.asin;
```

将 B14 PostgreSQL 查询中的四个抽样表改为 `relational_full`（或 DataTrust 的 `public`）的 `entity`、`entity_product`、`product`、`review` 后，结果与全量 SQLite 参考查询逐行一致，得到 **48 行、95 个商品版本、1,202 条评论**。全量结果 SHA-256 为 `84deb0146bc3ef2235f954d92d7f630b4b325a1859e67724535c7f19ed10dca9`，SQLite 与 PostgreSQL 两侧相同。排序第一的行为 `EB00005UF8H`（2001 年），它是标题中含 `Harry Potter` 的纪录片，说明按标题匹配会把正片之外的衍生内容一并纳入，系列正片清单仍需人工复核。 [B14 运行说明](../../warehouse/relational/README.md#b14-哈利波特系列溯源)

另有 `Rocky` 关键词变体（3 个实体），用于覆盖多实体排序；golden 为 `bench/catalog/golden/B14.series.json`，结果 SHA-256 为 `59dd6275e300faaca83f6fe713b6740ad5e5918b1d45ea5d55b8f524f3c93d60`。
