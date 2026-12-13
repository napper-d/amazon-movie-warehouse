-- B08 类型电影数（Spark SQL）
-- 口径：entity_genre 按 entity 去重计数；
--       strict=true 只用 entity_genre.source='imdb'，避免双来源重复；
--       genre_id 为空表示全部类型。
--
-- 分布式要点：
--   genre_dim 只有 27 行，走广播 join；
--   entity_genre 140,479 行，全表扫描后按 genre_id 聚合。
SELECT
  eg.genre_id AS genre_id,
  g.name_zh AS name_zh,
  COUNT(DISTINCT eg.entity_id) AS entity_count
FROM movie_dw.entity_genre AS eg
JOIN movie_dw.genre_dim AS g
  ON g.genre_id = eg.genre_id
WHERE ({genre_id} IS NULL OR eg.genre_id = {genre_id})
  AND (NOT {strict} OR eg.source = 'imdb')
GROUP BY eg.genre_id, g.name_zh
ORDER BY entity_count DESC, eg.genre_id ASC
