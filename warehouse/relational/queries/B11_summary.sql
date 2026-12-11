WITH top_scores AS (
    SELECT entity_id, review_count, avg_rating_raw
    FROM relational_full.entity_review_score
    WHERE avg_rating_raw IS NOT NULL
      AND review_count >= %(min_reviews)s
      AND avg_rating_raw::double precision >= %(min_rating)s
    ORDER BY avg_rating_raw DESC, review_count DESC, entity_id COLLATE "C"
    LIMIT CASE WHEN %(top_n)s < 0 THEN NULL ELSE %(top_n)s END
)
SELECT
    e.entity_id,
    e.display_title,
    e.year,
    s.review_count,
    ROUND(s.avg_rating_raw, 3)::double precision AS avg_rating
FROM top_scores AS s
JOIN relational_full.entity AS e ON e.entity_id = s.entity_id
ORDER BY s.avg_rating_raw DESC, s.review_count DESC, e.entity_id COLLATE "C";
