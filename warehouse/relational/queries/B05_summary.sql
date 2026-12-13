WITH matched AS (
    SELECT entity_id, display_title, year, size
    FROM relational_full.entity
    WHERE lower(display_title COLLATE "C") LIKE (
        '%%' || replace(
            replace(replace(lower(%(keyword)s::text COLLATE "C"), '!', '!!'), '%%', '!%%'),
            '_', '!_'
        ) || '%%'
    ) ESCAPE '!'
),
matched_products AS (
    SELECT ep.entity_id, COUNT(*) AS product_count
    FROM matched AS m
    JOIN relational_full.entity_product AS ep ON ep.entity_id = m.entity_id
    GROUP BY ep.entity_id
)
SELECT
    m.entity_id,
    m.display_title,
    m.year,
    m.size AS version_count,
    COALESCE(p.product_count, 0) AS product_count,
    COALESCE(s.review_count, 0) AS review_count
FROM matched AS m
LEFT JOIN matched_products AS p ON p.entity_id = m.entity_id
LEFT JOIN relational_full.entity_review_score AS s ON s.entity_id = m.entity_id
ORDER BY review_count DESC, product_count DESC, m.entity_id COLLATE "C"
LIMIT CASE WHEN %(limit)s < 0 THEN NULL ELSE %(limit)s END;
