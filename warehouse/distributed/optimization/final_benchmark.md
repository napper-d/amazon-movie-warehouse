# Spark 全量核心集结果

2026-12-16，Spark 3.5.10（Python 3.10.0，Java 21），数据版本 `20261202`（全量），Windows 11，32 逻辑核 / 32 GB。交付包 SHA-256、10 张业务表行数与 manifest 一致；全量 Parquet 1,284 MB，10 张外部表共 3,856,944 行。

全量 8 条核心查询使用同一实例，每条预热 1 次、串行运行 5 次，`--no-golden`（golden 是 `20261202-sample` 的答案，全量不能直接比对），单位毫秒。

测量方式：Spark 直接读取仓库内 `warehouse/distributed/data/movie_dw.db` 的 Parquet（Windows 本地路径，未使用 Docker 卷），adapter 由 `bench/runner.py` 每条查询冷启动一次。该测法与 `docs/10_本地运行环境.md` §6.1 的容器卷测法不同，耗时不可直接比较。

| 查询 | 全量行数 | 中位数 (ms) | 最小值 (ms) | 最大值 (ms) |
| --- | ---: | ---: | ---: | ---: |
| B01 年度电影数 | 120 | 636.561 | 578.983 | 678.947 |
| B02 年度评论量与均分 | 16 | 3,907.827 | 3,817.029 | 4,285.364 |
| B05 片名检索与版本数 | 20 | 8,107.753 | 7,988.109 | 8,494.433 |
| B06 导演作品数 | 1 | 563.371 | 530.369 | 751.168 |
| B07 演员参演/主演作品数 | 4 | 856.044 | 791.766 | 1,144.512 |
| B08 各类型电影数 | 27 | 648.591 | 546.228 | 746.303 |
| B09 演员合作 TopN | 20 | 2,946.546 | 2,860.987 | 3,413.593 |
| B11 高分电影 TopN | 20 | 8,155.963 | 8,025.480 | 8,410.514 |

行数与关系型全量结果（`warehouse/relational/optimization/final_benchmark.md`）逐条一致；结果已由 R1 的 UI 桥接做过三库逐行比对，行内容相同。

B02、B03、B04 已把过滤条件从 `YEAR(review_date)` 改为直接比较分区列 `review_year`，抽样 golden 仍全部 `match`；上表是改后的全量结果。B02 全量 16 行（抽样 15 行）、B05 20 行（抽样 7 行）、B07 4 行（抽样 2 行）、B08 27 行（抽样 25 行），与抽样差异来自数据范围，不是口径变化。

结果哈希（规范化 `rows` 的 SHA-256，行序不敏感）：

```text
B01 8cf709f0e5f5158b991a649f85dcc021eda893d0d7d2faf508a99539b38e5d87
B02 651bfa6f125c595c4697e0f78c98aeaada562eea452f11e230b879f3e8cbc210
B05 f5e7e2a8944f0ca66293584ee92d7e3c81da7fb22e49d756433dc8a592f2cb3c
B06 2ae6eb10f5f74cf3cbc7057b6a2305ca6c6c24c9dea1bc28044155c502622b69
B07 749c479a9f7af09843537f0831427ab47b3f18e85207901f8cc7944bbcd1bdd8
B08 47d022aff87e16cb3cf1385812e59483a3ff2a15951b752df626af249f26fdcf
B09 196c96f9cb6402972232ac5596aa0c56bedaa08350cac04e947c946865ec1722
B11 95c20630b587ad7b195f9b22b01b7bec9c706c42e5f3699e52dc485b47bebe94
```

原始 CSV 和 JSON 由 runner 在本地生成（`bench/results/20261202/summary.csv` 与 `bench/results/20261202/distributed/`），按仓库规则忽略。复现命令见 [分布式 README](../README.md)。质量检查与抽样验收见 [质量报告](../quality/quality_report.json) 和 [设计章节](../../../docs/04_存储设计/分布式.md)。
