WITH matched AS (
    SELECT entity_id, display_title, year, size
    FROM entity
    WHERE instr(lower(display_title), lower(:keyword)) > 0
),
matched_products AS (
    SELECT asin
    FROM entity_product
    WHERE entity_id IN (SELECT entity_id FROM matched)
),
first_work AS (
    SELECT entity_id, display_title, year, size
    FROM matched
    ORDER BY (year IS NULL), year, display_title, entity_id
    LIMIT 1
),
totals AS (
    SELECT
        (SELECT COUNT(*) FROM matched) AS entity_count,
        (SELECT COUNT(*) FROM matched_products) AS product_count,
        (SELECT COUNT(*) FROM review WHERE asin IN (SELECT asin FROM matched_products))
            AS review_count
)
SELECT
    t.entity_count,
    t.product_count,
    t.review_count,
    f.entity_id AS first_entity_id,
    f.display_title AS first_title,
    f.year AS first_year,
    f.size AS first_version_count,
    CASE WHEN f.entity_id IS NOT NULL THEN (
        SELECT COUNT(*) FROM entity_product AS ep WHERE ep.entity_id = f.entity_id
    ) END AS first_product_count,
    CASE WHEN f.entity_id IS NOT NULL THEN (
        SELECT COUNT(*) FROM review AS r
        WHERE r.asin IN (SELECT ep.asin FROM entity_product AS ep WHERE ep.entity_id = f.entity_id)
    ) END AS first_review_count
FROM totals AS t
LEFT JOIN first_work AS f ON 1 = 1;
