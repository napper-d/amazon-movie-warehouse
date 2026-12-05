-- B11 高分电影 TopN
-- 口径：评论经 entity_product 汇总到实体；
--       review_count 为实体全部评论数，avg_rating 为 AVG(rating)（忽略空值，保留 3 位小数）；
--       having 同时过滤 min_reviews 与 min_rating；
--       按均分、评论数降序，同分按 entity_id 升序。
WITH stats AS (
  SELECT
    ep.entity_id AS entity_id,
    COUNT(*) AS review_count,
    AVG(r.rating) AS avg_rating
  FROM entity_product AS ep
  JOIN review AS r ON r.asin = ep.asin
  GROUP BY ep.entity_id
)
SELECT
  e.entity_id AS entity_id,
  e.display_title AS display_title,
  e.year AS year,
  s.review_count AS review_count,
  ROUND(s.avg_rating, 3) AS avg_rating
FROM stats AS s
JOIN entity AS e ON e.entity_id = s.entity_id
WHERE s.review_count >= :min_reviews
  AND s.avg_rating >= :min_rating
ORDER BY s.avg_rating DESC, s.review_count DESC, e.entity_id ASC
LIMIT :top_n;
