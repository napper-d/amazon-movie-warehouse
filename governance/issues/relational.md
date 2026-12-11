# PostgreSQL 关系型问题台账

| 编号 | 发现时间 | 现象 | 影响范围 | 原因 | 处理 | 状态 |
| --- | --- | --- | --- | --- | --- | --- |
| `REL-DQ-001` | 2026-12-10 | 8 条评论的 `helpful_yes` 大于 `helpful_total`。 | 涉及 7 条 `movie` 评论及 1 条 `not_applicable` 评论。用票数计算评论有用率时会受到影响。 | SQLite 交付包 `20261202` 已含相同异常。 | PostgreSQL 保留源值，质量规则 `helpful_yes_le_total` 如实标记失败。 | 2026-12-11 已复核，源包异常待上游处理。 |

## 复核证据

在 PostgreSQL 执行以下查询。连接 SQLite 源包时去掉 `relational_full.` 前缀并以只读方式执行。两边得到的 8 行按 `review_id`、`helpful_yes`、`helpful_total`、`v8_class` 逐项完全相同。

```sql
SELECT r.review_id, r.helpful_yes, r.helpful_total, p.v8_class
FROM relational_full.review AS r
JOIN relational_full.product AS p ON p.asin = r.asin
WHERE r.helpful_yes > r.helpful_total
ORDER BY r.review_id;
```

当前 8 条核心查询和 B14 的结果计算均未使用这两列票数。记录的核对范围是同一版本内的异常行一致性，上游产生异常的具体原因尚未定位。 [源数据 manifest](../../data/manifest.json) · [质量报告](../../warehouse/relational/quality/quality_report.json) · [复核证据](../../bench/results/20261202/final/governance-evidence.json)
