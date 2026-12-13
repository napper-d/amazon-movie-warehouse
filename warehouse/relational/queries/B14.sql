WITH matched AS (
    SELECT entity_id, display_title, year, size
    FROM relational_sample.dim_entity
    WHERE strpos(
        lower(display_title COLLATE "C"),
        lower(%(keyword)s::text COLLATE "C")
    ) > 0
),
work_counts AS (
    SELECT
        m.entity_id,
        m.display_title,
        m.year,
        m.size,
        COUNT(DISTINCT ep.asin) AS product_count,
        COUNT(r.review_id) AS review_count
    FROM matched AS m
    LEFT JOIN relational_sample.bridge_entity_product AS ep ON ep.entity_id = m.entity_id
    LEFT JOIN relational_sample.fact_review AS r ON r.asin = ep.asin
    GROUP BY m.entity_id, m.display_title, m.year, m.size
),
totals AS (
    SELECT
        COUNT(*) AS entity_count,
        COALESCE(SUM(product_count), 0)::bigint AS product_count,
        COALESCE(SUM(review_count), 0)::bigint AS review_count
    FROM work_counts
),
first_work AS (
    SELECT *
    FROM work_counts
    ORDER BY year NULLS LAST, display_title COLLATE "C", entity_id COLLATE "C"
    LIMIT 1
)
SELECT
    t.entity_count,
    t.product_count,
    t.review_count,
    f.entity_id AS first_entity_id,
    f.display_title AS first_title,
    f.year AS first_year,
    f.size AS first_version_count,
    COALESCE(f.product_count, 0) AS first_product_count,
    COALESCE(f.review_count, 0) AS first_review_count
FROM totals AS t
LEFT JOIN first_work AS f ON TRUE;
