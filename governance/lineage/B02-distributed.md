# B02 年度评论量与均分（分布式）

R3 使用 B02 展示评论统计如何从交付包追到 Parquet 分区、Spark 外部表和 golden。查询按年输出电影评论数与平均评分。 [查询目录](../../bench/catalog/queries.yaml) · [Spark SQL](../../warehouse/distributed/queries/B02.sql)

## 数据链路

1. 版本 `20261202` 的 SQLite 交付包保存 `review`、`product` 等 10 张业务表。`warehouse/distributed/load/export_parquet.py` 只读导出：`review` 增加由 `review_date` 派生的 `review_year`/`review_month` 两级分区目录，`product` 按 `v8_class` 分区，10 张表共写出约 1.3 GB Parquet。 [源包 manifest](../../data/manifest.json) · [导出脚本](../../warehouse/distributed/load/export_parquet.py)
2. `load/init_tables.py` 建外部表，扫描 Parquet 目录并逐条 `ADD PARTITION`，再 `ANALYZE TABLE`。全量 `review` 注册 182 个年月分区；抽样库 `20261202-sample` 使用独立的 `DISTRIBUTED_WAREHOUSE`/`DISTRIBUTED_METASTORE`，不污染全量。 [装载脚本](../../warehouse/distributed/load/init_tables.py)
3. `queries/B02.sql` 将 `review` 与 `product` 按 `asin` 连接，过滤 `product.v8_class = 'movie'`、`review_date IS NOT NULL` 和分区列 `review_year BETWEEN {year_from} AND {year_to}`，按 `YEAR(review_date)` 分组输出。参数由 `adapter.py` 从查询目录的类型定义注入。 [适配器](../../warehouse/distributed/adapter.py)
4. `bench/runner.py` 各预热 1 次、正式 5 次运行，规范化 `rows` 后计算 SHA-256，与抽样 golden 对比；全量运行加 `--no-golden`，只记录行数、耗时和哈希。 [runner](../../bench/runner.py) · [B02 golden](../../bench/catalog/golden/B02.json)

## 输出字段

| 输出 | 来源和计算方式 |
| --- | --- |
| `year` | `YEAR(review.review_date)`；只统计 `review_date` 非空的电影评论。 |
| `review_count` | 满足年份与 `movie` 过滤的 `review` 行数；每个评论一行。 |
| `avg_rating` | `ROUND(AVG(review.rating), 3)`，`AVG` 忽略 `rating` 为 NULL 的行。 |

分区键 `review_year` 由 `review_date` 在导出阶段用同一套 `strftime` 派生，所以 `review_year BETWEEN ...` 与 `YEAR(review_date) BETWEEN ...` 语义等价；前者能触发分区裁剪，后者是函数调用、无法下推。这条改写记录在 `optimization/FIXES.md`，优化实验中的 B02 单年变体从 2,872 ms 降到 454 ms（−84.2%）。

## 已核验实例

抽样库 `20261202-sample` 上 B02 返回 15 行并与 golden 一致，例如 1998 年 34 条评论、均分 4.294，1999 年 704 条、均分 4.313。改掉分区谓词后重跑，抽样 golden 仍全部 `match`。全量 `20261202` 上以 runner 预热 1 次、正式 5 次跑出 16 行，中位数 3,907.827 ms，规范化结果 SHA-256 为 `651bfa6f125c595c4697e0f78c98aeaada562eea452f11e230b879f3e8cbc210`；行数与关系型全量结果一致（16 行）。 [全量结果](../../warehouse/distributed/optimization/final_benchmark.md)

从仓库根目录复现：

```powershell
# 抽样：与 golden 比对
python bench/runner.py --query B02 --engine distributed `
  --adapter warehouse/distributed/adapter.py `
  --dataset-version 20261202-sample `
  --golden bench/catalog/golden/B02.json

# 全量：只计时和记哈希
python bench/runner.py --query B02 --engine distributed `
  --adapter warehouse/distributed/adapter.py `
  --dataset-version 20261202 --no-golden
```

运行前需设置 `HADOOP_HOME`，并在抽样场景设置 `DISTRIBUTED_WAREHOUSE`/`DISTRIBUTED_METASTORE` 指向 `data/sample_dw`（见[分布式 README](../../warehouse/distributed/README.md)）。本次运行的原始结果在 `bench/results/20261202-sample/distributed/B02.json` 与 `bench/results/20261202/distributed/B02.json`，按仓库规则忽略。
