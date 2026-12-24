# R4 图数仓质量规则与复核

适用范围为 `20261202` 共享包及其 Neo4j 全量图。R4 负责检查图装载、映射和结果，源包疑点交 R1 与上游核对。[质量框架](../../docs/05_数据治理.md) · [共享行数](../../data/manifest.json) · [实测报告](../../warehouse/graph/quality/quality_report.json) · [问题台账](../issues/graph.md)

## 一、DQ-01 装载完整性

行数检查和统一规则分别计数。10 张表共 3,856,944 行。各表行数与 manifest 的差值均为 0。图库将评论和演职信息存为边，额外的评论人节点、合作关系和中文别名不计入这十张表的行数。

| 交付表 | Neo4j 映射 | 逻辑主键 | 行数 |
|---|---|---|---:|
| product | Product | asin | 253,059 |
| review | Reviewer → REVIEWED → Product | review_id | 1,916,021 |
| entity | Entity | entity_id | 109,402 |
| entity_product | Product → BELONGS_TO → Entity | asin | 160,584 |
| genre_dim | Genre | genre_id | 27 |
| product_genre | Product → PRODUCT_GENRE → Genre | asin、genre_id、source | 235,868 |
| entity_genre | Entity → HAS_GENRE → Genre | entity_id、genre_id、source | 140,479 |
| person | Person | person_id | 226,220 |
| person_alias | Alias，经 HAS_ALIAS 连到 Person | person_id、raw_name | 231,643 |
| entity_person | Person 经 ACTED_IN 或 DIRECTED 连到 Entity | entity_id、person_id、role | 583,641 |

[检查程序](../../warehouse/graph/quality/check.py)以业务键非空且去重后的数量等于总数为通过条件。10 项主键规则均通过。7 项引用检查覆盖评论到商品、商品归属的两端、两类类型关系、人物别名归属和演职关系。所有错误端点数为 0。任一表行数不符、键冲突或引用失败，暂停该批次装载验收并复查源 ID 和导入方向。

## 二、DQ-02 查询与关系一致性

[全量结果](../../warehouse/graph/quality/full_reference.json)逐列、逐行、按顺序比对 12 条共享查询及 SQLite 参考结果。核心集为 B01、B02、B05、B06、B07、B08、B09、B11。比较范围、参数、版本需相同。R4 单库通过后，由 R1 对齐三库。存在差异的输入不参与性能排名。

[图专项检查](../../warehouse/graph/quality/graph_coverage.py)与主检查脚本合计执行下列 11 项，全部差异为 0。

| 规则 ID | 通过条件 |
|---|---|
| `movie_mapping`、`entity_size` | movie 商品恰好归属一个作品，其他类别没有归属边。作品 size 为正且等于关联商品数 |
| `reviewer_orphan`、`alias_edge` | 评论人有 ID 且至少一条评论。人物别名边的方向和标签正确 |
| `pair_bounds`、`pair_duplicates`、`pair_source_diff` | 合作边无自环或重复，演员组合按 ID 排序，导演与演员按角色定向。总数至少为 2，受支持数在 0 与总数之间。与只读源库重算的 118,323 个关系键和计数逐一比对 |
| `unexpected_isolated_node`、`isolated_product_source_diff` | 只允许源包中同样无作品、类型和评论的非电影商品孤立，逐 ASIN 检查类别 |
| `missing_title_source_diff`、`no_review_source_diff` | 标题缺失的商品和无评论作品的 ID 集合与源包完全一致 |

**B05 扩展版**单独进行文件和图库验收。`TitleAlias.normalized_title` 唯一，`ALIAS_OF` 按检索键与作品 ID 组合唯一。校验 14,299 个映射、边属性和两端标识，原始人物别名仍有 231,643 个。重复导入新建节点和边均为 0。32 个用例通过，14,057 个中文键逐项调用适配器，命中 9,169 个实体。保留 224 个同名多候选键。该检查不替代人工译名审查。见 [验收摘要](../../warehouse/graph/quality/b05_9169.json)、[逐键复核](../../warehouse/graph/quality/b05_sweep.json) 和 [血缘](../lineage/B05-graph.md)。

## 三、DQ-03 字段有效性

| 指标 | 允许范围 | 实测 |
|---|---|---|
| 评分、评论日期、商品分类空值率 | 各为 0 | 3 项均为 0 |
| 上映年空值率 | 不超过模板规定的 65% | 67,589 / 109,402，约 61.78% |
| `rating_range`、`v8_class_enum`、`role_enum` | 评分 1 至 5，商品分类为模板七类，演职边与 actor 或 director 角色匹配 | 3 项违规数均为 0 |

统一检查共 10 项主键、7 项引用、4 项空值率和 3 项值域，合计 24 项均通过。8 条有用票异常单独登记，未将其算入这 24 项。[异常复核](../../warehouse/graph/quality/graph_issues.json)里的 pass 表示与来源一致。

## 四、DQ-04 可追溯性与复跑

在仓库根目录配置全量 Bolt 连接和只读源包 `MOVIE_DATA_DB`。执行以下命令，核对版本、各规则状态和异常明细。扩展数据按 [R4 操作步骤](../../warehouse/graph/TITLE_SEARCH.md) 另行装载和验收。

~~~powershell
$py = '.\.venv\Scripts\python.exe'
& $py warehouse/graph/quality/check.py
& $py scripts/validate_counts.py --engine graph
& $py warehouse/graph/quality/check_graph_issues.py
& $py warehouse/graph/quality/reference.py
& $py warehouse/graph/quality/regression.py
~~~

如源值与图库不一致，先核对数据版本、CSV 列类型、边方向及重复装载情况，修复后重测。源值本身有异常时保留原值，记录原因与影响，并在版本更新时重新核对。报告只保存聚合结果，不发布评论正文、用户标识或批量别名。
