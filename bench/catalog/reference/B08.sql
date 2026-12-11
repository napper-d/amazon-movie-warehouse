-- 按作品和类型去重后，再对各类型的作品数分组。
WITH matched_pairs AS (
    SELECT DISTINCT genre_id, entity_id
    FROM entity_genre
    WHERE (:genre_id = '' OR genre_id = :genre_id)
      AND (:strict = 0 OR source = 'imdb')
)
SELECT
    g.genre_id,
    g.name_zh,
    COUNT(*) AS entity_count
FROM matched_pairs AS m
JOIN genre_dim AS g ON g.genre_id = m.genre_id
GROUP BY g.genre_id, g.name_zh
ORDER BY entity_count DESC, g.genre_id;
