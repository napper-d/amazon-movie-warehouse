WITH matched AS (
    SELECT entity_id, display_title, year, tconst, imdb_title_type, method
    FROM {entity}
    WHERE strpos(
        lower(display_title COLLATE "C"),
        lower(%(keyword)s::text COLLATE "C")
    ) > 0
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
