# R4 图数仓问题台账

复核日期为 2026-12-23，批次为 `20261202`。R4 负责确认 Neo4j 与交付包的一致性，R1 协调上游源值修订。下列已知限制在汇报时保留，不能把源库对账通过解读为业务异常消失。

| 编号 | 发现时间 | 现象 | 影响范围 | 原因 | 处理 | 状态 |
|---|---|---|---|---|---|---|
| G-DQ-01 | 2026-12-23 | 8 条评论的有用票超过总票数 | 7 条 movie、1 条 not_applicable，影响有用率 | SQLite 同样存在，逐行比对 ID、两类票数和商品分类均一致 | 原值保留，不把异常票数用于可信比例。交上游复查 | 已复核，源值待处理 |
| G-DQ-02 | 2026-12-23 | 67,589 个作品缺上映年 | B01、B12 等分年结果无法覆盖这些作品 | 源包和图库的缺失 ID 集合一致 | 未知年份保留空值，分年时不虚构年份，单列覆盖率 | 低于 65% 阈值，持续披露 |
| G-DQ-03 | 2026-12-23 | 40,477 个商品缺标题，34,206 个商品无连接 | 导航、关键词查找与连通性分析 | 缺失和孤立集合分别与来源一致，孤立者均非 movie | 保留商品和 ASIN，按缺失与孤立分别计数，不将两集合直接相加 | 已核对，保留 |
| G-DQ-04 | 2026-12-23 | 29,520 个实体无评论 | S01 详情、评分和商品统计 | 源库无对应评论 | 保留作品，评论数为 0，平均评分为 null。用 `tt0036474` 回归 | 查询已修正，数据保留 |
| G-DQ-05 | 2026-12-23 | 67,574 个实体无 IMDb 编号，另有 224 个中文键指向多个实体 | 中文检索存在覆盖边界与同名歧义 | 既有编号缺失、地区译名不齐和同名作品 | 只连已有编号，保留全部候选。按作品去重后计数，B05 展示年份和 ID | 扩展版 9,169 个实体可查，未全覆盖 |
| G-DQ-06 | 2026-12-23 | 哈利波特系列词命中 48 个实体和 95 个商品页 | 直接当作正片数会高估 | 展示标题中包含合集、专题和不同载体 | 区分系列词和完整单片名。首部 `EB00003CXI0` 当前关联 4 个商品，不自动合并其他页面 | 查询已核对，跨实体归并由 R2 复核 |

## 复核证据

[源包对账脚本](../../warehouse/graph/quality/check_graph_issues.py)对照缺失的实体 ID 和异常票数，生成[聚合结果](../../warehouse/graph/quality/graph_issues.json)。与 [R2 的 REL-DQ-001](relational.md) 是同一组异常，组内汇总时只计 8 条。可在 Neo4j 运行下列查询。

~~~cypher
MATCH (:Reviewer)-[r:REVIEWED]->(p:Product)
WHERE r.helpful_yes > r.helpful_total OR r.helpful_yes < 0 OR r.helpful_total < 0
RETURN p.v8_class AS category, count(*) AS invalid_rows
ORDER BY invalid_rows DESC;
~~~

G-DQ-02 至 04 另见 [质量报告中的 coverage 和 graph_failed_rows](../../warehouse/graph/quality/quality_report.json) 及 [S01 回归记录](../../warehouse/graph/quality/full_regression.json)。G-DQ-05 至 06 见 [B05 来源与明细](../lineage/B05-graph.md) 和 [扩展验收记录](../../warehouse/graph/quality/b05_9169.json)。

当源包版本变化时，重新按 [规则映射](../quality_rules/graph.md) 检测。若发现新差异，先区分上游变更和图库装载错误，再更新台账、测试证据和报告。
