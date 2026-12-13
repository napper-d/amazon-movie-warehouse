WITH cast_members AS (
    SELECT DISTINCT ep.entity_id, ep.person_id COLLATE "C" AS person_id
    FROM {entity_person} AS ep
    WHERE ep.role = 'actor'
      AND (NOT %(strict)s OR ep.sources IN ('imdb', 'imdb,page'))
      AND (%(genre_id)s::text IS NULL OR EXISTS (
          SELECT 1
          FROM {entity_genre} AS eg
          WHERE eg.entity_id = ep.entity_id AND eg.genre_id = %(genre_id)s
            AND (NOT %(strict)s OR eg.source = 'imdb')
      ))
),
pair_counts AS (
    SELECT a.person_id AS person1_id, b.person_id AS person2_id,
           COUNT(*) AS collaboration_count
    FROM cast_members AS a
    JOIN cast_members AS b
        ON a.entity_id = b.entity_id AND a.person_id < b.person_id
    GROUP BY a.person_id, b.person_id
    HAVING COUNT(*) >= %(min_collaborations)s
)
SELECT c.person1_id, p1.name AS person1_name, c.person2_id, p2.name AS person2_name,
       c.collaboration_count
FROM pair_counts AS c
JOIN {person} AS p1 ON p1.person_id = c.person1_id
JOIN {person} AS p2 ON p2.person_id = c.person2_id
ORDER BY c.collaboration_count DESC, c.person1_id, c.person2_id
LIMIT CASE WHEN %(top_n)s < 0 THEN NULL ELSE %(top_n)s END;
