WITH scoped_counts AS (
    SELECT
        genre_id,
        CASE WHEN %(strict)s THEN imdb_entity_count ELSE covered_entity_count END AS entity_count
    FROM relational_full.genre_entity_count
    WHERE (%(genre_id)s::text IS NULL OR genre_id = %(genre_id)s)
)
SELECT g.genre_id, g.name_zh, s.entity_count
FROM scoped_counts AS s
JOIN relational_full.genre_dim AS g ON g.genre_id = s.genre_id
WHERE s.entity_count > 0
ORDER BY s.entity_count DESC, g.genre_id COLLATE "C";
