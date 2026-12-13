SELECT
    e.entity_id,
    e.display_title,
    e.year,
    e.size AS version_count,
    COUNT(DISTINCT ep.asin) AS product_count,
    COUNT(r.review_id) AS review_count
FROM {entity} AS e
LEFT JOIN {entity_product} AS ep ON ep.entity_id = e.entity_id
LEFT JOIN {review} AS r ON r.asin = ep.asin
WHERE strpos(
    lower(e.display_title COLLATE "C"),
    lower(%(keyword)s::text COLLATE "C")
) > 0
GROUP BY e.entity_id
ORDER BY review_count DESC, product_count DESC, e.entity_id COLLATE "C"
LIMIT CASE WHEN %(limit)s < 0 THEN NULL ELSE %(limit)s END;
