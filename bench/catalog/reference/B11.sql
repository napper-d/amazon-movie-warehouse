-- 交付包的评分都是整数星级。先缩放再舍入，保留三位小数的十进制半值。
SELECT
    e.entity_id,
    e.display_title,
    e.year,
    COUNT(r.review_id) AS review_count,
    ROUND(SUM(r.rating) * 1000.0 / COUNT(r.rating)) / 1000.0 AS avg_rating
FROM entity AS e
JOIN entity_product AS ep ON ep.entity_id = e.entity_id
JOIN review AS r ON r.asin = ep.asin
GROUP BY e.entity_id, e.display_title, e.year
HAVING COUNT(r.review_id) >= :min_reviews AND AVG(r.rating) >= :min_rating
ORDER BY AVG(r.rating) DESC, review_count DESC, e.entity_id
LIMIT :top_n;
