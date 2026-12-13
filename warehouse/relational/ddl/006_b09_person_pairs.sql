CREATE MATERIALIZED VIEW IF NOT EXISTS relational_full.mv_person_pair AS
WITH actors AS (
    -- entity_person 的主键保证每部作品的每位演员只出现一次。
    SELECT entity_id, person_id COLLATE "C" AS person_id,
           sources IN ('imdb', 'imdb,page') AS imdb_supported
    FROM relational_full.entity_person
    WHERE role = 'actor'
)
SELECT a.person_id AS person1_id, b.person_id AS person2_id,
       COUNT(*) AS collaboration_count,
       COUNT(*) FILTER (WHERE a.imdb_supported AND b.imdb_supported) AS imdb_collaboration_count
FROM actors AS a
JOIN actors AS b
    ON a.entity_id = b.entity_id AND a.person_id < b.person_id
GROUP BY a.person_id, b.person_id
WITH NO DATA;

CREATE INDEX IF NOT EXISTS mv_person_pair_coverage_rank
    ON relational_full.mv_person_pair (collaboration_count DESC, person1_id, person2_id);

CREATE INDEX IF NOT EXISTS mv_person_pair_imdb_rank
    ON relational_full.mv_person_pair (imdb_collaboration_count DESC, person1_id, person2_id)
    WHERE imdb_collaboration_count > 0;

REFRESH MATERIALIZED VIEW relational_full.mv_person_pair;
ANALYZE relational_full.mv_person_pair;
