CREATE TABLE IF NOT EXISTS relational_full.genre_entity_count (
    genre_id TEXT PRIMARY KEY,
    imdb_entity_count BIGINT NOT NULL,
    covered_entity_count BIGINT NOT NULL
);

LOCK TABLE relational_full.entity_genre IN ACCESS SHARE MODE;
LOCK TABLE relational_full.genre_entity_count IN SHARE ROW EXCLUSIVE MODE;

DELETE FROM relational_full.genre_entity_count;

INSERT INTO relational_full.genre_entity_count (genre_id, imdb_entity_count, covered_entity_count)
SELECT
    genre_id,
    COUNT(*) FILTER (WHERE has_imdb),
    COUNT(*)
FROM (
    SELECT genre_id, entity_id, BOOL_OR(source = 'imdb') AS has_imdb
    FROM relational_full.entity_genre
    GROUP BY genre_id, entity_id
) AS distinct_pairs
GROUP BY genre_id;

ANALYZE relational_full.genre_entity_count;
