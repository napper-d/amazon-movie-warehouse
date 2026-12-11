WITH work_scores AS (
    SELECT
        ep.entity_id,
        COUNT(*) AS review_count,
        AVG(r.rating::numeric) AS avg_rating_raw
    FROM {entity_product} AS ep
    JOIN {review} AS r ON r.asin = ep.asin
    GROUP BY ep.entity_id
    HAVING COUNT(*) >= %(min_reviews)s
       AND AVG(r.rating::numeric)::double precision >= %(min_rating)s
)
SELECT
    e.entity_id,
    e.display_title,
    e.year,
    s.review_count,
    ROUND(s.avg_rating_raw, 3)::double precision AS avg_rating
FROM work_scores AS s
JOIN {entity} AS e ON e.entity_id = s.entity_id
ORDER BY s.avg_rating_raw DESC, s.review_count DESC, e.entity_id COLLATE "C"
LIMIT CASE WHEN %(top_n)s < 0 THEN NULL ELSE %(top_n)s END;
