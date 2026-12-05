-- B12 类型 + 年代统计
-- 口径：类型只用 entity_genre.source='imdb'；
--       entity_count 为该年该类型的实体数；
--       review_count / avg_rating 来自这些实体的全部商品评论（左连接，无评论记 0 / null）。
SELECT
  e.year AS year,
  COUNT(DISTINCT e.entity_id) AS entity_count,
  COUNT(r.review_id) AS review_count,
  ROUND(AVG(r.rating), 3) AS avg_rating
FROM entity AS e
JOIN entity_genre AS eg
  ON eg.entity_id = e.entity_id
 AND eg.genre_id = :genre_id
 AND eg.source = 'imdb'
LEFT JOIN entity_product AS ep ON ep.entity_id = e.entity_id
LEFT JOIN review AS r ON r.asin = ep.asin
WHERE e.year IS NOT NULL
  AND e.year BETWEEN :year_from AND :year_to
GROUP BY e.year
ORDER BY e.year;
