-- B05 片名检索与版本数（PostgreSQL 汇总版，跨语言片名查询扩展版 9169）
-- 原标题路径保持原来的大小写不敏感子串匹配；别名路径精确匹配
-- title_lookup_9169.normalized_title；两路 entity_id 先 UNION 去重再统计。
-- 输出列、排序与 limit 与基表版一致；schema 前缀由适配器按实际 schema 渲染。
WITH matched AS (
    SELECT entity_id
    FROM relational_full.entity
    WHERE lower(display_title COLLATE "C") LIKE (
        '%%' || replace(
            replace(replace(lower(%(title_term)s::text COLLATE "C"), '!', '!!'), '%%', '!%%'),
            '_', '!_'
        ) || '%%'
    ) ESCAPE '!'
    UNION
    SELECT entity_id
    FROM relational_full.title_lookup_9169
    WHERE normalized_title = %(alias_key)s
),
matched_products AS (
    SELECT ep.entity_id, COUNT(*) AS product_count
    FROM matched AS m
    JOIN relational_full.entity_product AS ep ON ep.entity_id = m.entity_id
    GROUP BY ep.entity_id
)
SELECT
    e.entity_id,
    e.display_title,
    e.year,
    e.size AS version_count,
    COALESCE(p.product_count, 0) AS product_count,
    COALESCE(s.review_count, 0) AS review_count
FROM matched AS m
JOIN relational_full.entity AS e ON e.entity_id = m.entity_id
LEFT JOIN matched_products AS p ON p.entity_id = m.entity_id
LEFT JOIN relational_full.entity_review_score AS s ON s.entity_id = m.entity_id
ORDER BY review_count DESC, product_count DESC, e.entity_id COLLATE "C"
LIMIT CASE WHEN %(limit)s < 0 THEN NULL ELSE %(limit)s END;
