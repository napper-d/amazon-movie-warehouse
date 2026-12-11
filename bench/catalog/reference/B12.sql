SELECT
    e.year,
    COUNT(DISTINCT e.entity_id) AS entity_count,
    COUNT(r.review_id) AS review_count,
    ROUND(SUM(r.rating) * 1000.0 / NULLIF(COUNT(r.rating), 0)) / 1000.0 AS avg_rating
FROM entity AS e
JOIN entity_genre AS eg ON eg.entity_id = e.entity_id
LEFT JOIN entity_product AS ep ON ep.entity_id = e.entity_id
LEFT JOIN review AS r ON r.asin = ep.asin
WHERE eg.genre_id = :genre_id AND eg.source = 'imdb'
  AND e.year BETWEEN :year_from AND :year_to
GROUP BY e.year
ORDER BY e.year;
