-- B08 类型电影数
-- 口径：entity_genre 按 entity 去重计数；
--       strict=true 只用 entity_genre.source='imdb'，避免 IMDb 与 Amazon 双来源重复；
--       genre_id 为空表示全部类型。
SELECT
  eg.genre_id AS genre_id,
  g.name_zh AS name_zh,
  COUNT(DISTINCT eg.entity_id) AS entity_count
FROM entity_genre AS eg
JOIN genre_dim AS g ON g.genre_id = eg.genre_id
WHERE (:genre_id IS NULL OR eg.genre_id = :genre_id)
  AND (:strict = 0 OR eg.source = 'imdb')
GROUP BY eg.genre_id, g.name_zh
ORDER BY entity_count DESC, eg.genre_id ASC;
