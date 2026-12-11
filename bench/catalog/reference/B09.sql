WITH pair_counts AS (
    SELECT a.person_id AS person1_id, b.person_id AS person2_id,
           COUNT(DISTINCT a.entity_id) AS collaboration_count
    FROM entity_person AS a
    JOIN entity_person AS b
        ON a.entity_id = b.entity_id AND a.person_id < b.person_id
    WHERE a.role = 'actor' AND b.role = 'actor'
      AND (:strict = 0 OR (
          a.sources IN ('imdb', 'imdb,page') AND b.sources IN ('imdb', 'imdb,page')
      ))
      AND (:genre_id = '' OR EXISTS (
          SELECT 1
          FROM entity_genre AS eg
          WHERE eg.entity_id = a.entity_id AND eg.genre_id = :genre_id
            AND (:strict = 0 OR eg.source = 'imdb')
      ))
    GROUP BY a.person_id, b.person_id
    HAVING COUNT(DISTINCT a.entity_id) >= :min_collaborations
)
SELECT c.person1_id, p1.name AS person1_name, c.person2_id, p2.name AS person2_name,
       c.collaboration_count
FROM pair_counts AS c
JOIN person AS p1 ON p1.person_id = c.person1_id
JOIN person AS p2 ON p2.person_id = c.person2_id
ORDER BY c.collaboration_count DESC, c.person1_id, c.person2_id
LIMIT :top_n;
