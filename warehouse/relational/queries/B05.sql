-- B05 片名检索与版本数（PostgreSQL，跨语言片名查询扩展版 9169）
-- 原英文标题按 title_term 做大小写不敏感子串匹配；中文别名按 alias_key
-- 精确匹配 title_lookup_9169.normalized_title；两路 entity_id 先 UNION 去重，
-- 再回连 entity 统计商品数和评论数。输出列、排序与 limit 不变。
-- 别名表占位符由适配器按范围提供：全量指向 title_lookup_9169，抽样为空关系。
WITH matched AS (
    SELECT entity_id
    FROM {entity}
    WHERE display_title IS NOT NULL
      AND strpos(
          lower(display_title COLLATE "C"),
          lower(%(title_term)s::text COLLATE "C")
      ) > 0
    UNION
    SELECT entity_id
    FROM {title_lookup}
    WHERE normalized_title = %(alias_key)s
)
SELECT
    e.entity_id,
    e.display_title,
    e.year,
    e.size AS version_count,
    COUNT(DISTINCT ep.asin) AS product_count,
    COUNT(r.review_id) AS review_count
FROM matched AS m
JOIN {entity} AS e ON e.entity_id = m.entity_id
LEFT JOIN {entity_product} AS ep ON ep.entity_id = e.entity_id
LEFT JOIN {review} AS r ON r.asin = ep.asin
GROUP BY e.entity_id
ORDER BY review_count DESC, product_count DESC, e.entity_id COLLATE "C"
LIMIT CASE WHEN %(limit)s < 0 THEN NULL ELSE %(limit)s END;
