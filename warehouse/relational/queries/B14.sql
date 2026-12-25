-- B14 系列溯源（跨语言片名查询扩展版 9169）
-- 原标题子串匹配 + 中文别名精确匹配，两路 entity_id 先 UNION 去重，
-- 再按 ASIN 汇总商品版本。输出列与排序保持当前查询契约不变。
WITH matched AS (
    SELECT entity_id, display_title, year, tconst, imdb_title_type, method
    FROM {entity}
    WHERE strpos(
        lower(display_title COLLATE "C"),
        lower(%(title_term)s::text COLLATE "C")
    ) > 0
    UNION
    SELECT e.entity_id, e.display_title, e.year, e.tconst, e.imdb_title_type, e.method
    FROM {entity} AS e
    JOIN {title_lookup} AS a ON a.entity_id = e.entity_id
    WHERE a.normalized_title = %(alias_key)s
),
product_rows AS (
    SELECT
        ep.entity_id,
        p.asin,
        p.title AS product_title,
        p.v8_class,
        p.media_format, p.page_status,
        COUNT(r.review_id) AS review_count
    FROM {entity_product} AS ep
    JOIN {product} AS p ON p.asin = ep.asin
    LEFT JOIN {review} AS r ON r.asin = p.asin
    WHERE ep.entity_id IN (SELECT entity_id FROM matched)
    GROUP BY ep.entity_id, p.asin, p.title, p.v8_class, p.media_format, p.page_status
)
SELECT
    m.entity_id,
    m.display_title,
    m.year, m.tconst, m.imdb_title_type, m.method,
    COUNT(pr.asin) AS product_count,
    COALESCE(SUM(pr.review_count), 0)::bigint AS review_count,
    COALESCE(
        jsonb_object_agg(
            pr.asin,
            jsonb_build_object(
                'product_title', pr.product_title,
                'v8_class', pr.v8_class,
                'media_format', pr.media_format, 'page_status', pr.page_status,
                'review_count', pr.review_count
            )
        ) FILTER (WHERE pr.asin IS NOT NULL),
        jsonb_build_object()
    )::text AS products
FROM matched AS m
LEFT JOIN product_rows AS pr ON pr.entity_id = m.entity_id
GROUP BY m.entity_id, m.display_title, m.year, m.tconst, m.imdb_title_type, m.method
ORDER BY
    m.year NULLS LAST,
    m.display_title COLLATE "C",
    m.entity_id COLLATE "C";
