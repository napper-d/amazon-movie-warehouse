SELECT
    g.genre_id,
    g.name_zh,
    COUNT(DISTINCT eg.entity_id) AS entity_count
FROM {genre_dim} AS g
JOIN {entity_genre} AS eg ON eg.genre_id = g.genre_id
WHERE (%(genre_id)s::text IS NULL OR g.genre_id = %(genre_id)s)
  AND (NOT %(strict)s OR eg.source = 'imdb')
GROUP BY g.genre_id, g.name_zh
ORDER BY entity_count DESC, g.genre_id COLLATE "C";
