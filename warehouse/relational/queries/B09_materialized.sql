WITH top_pairs AS (
    SELECT person1_id, person2_id, {count_column} AS collaboration_count
    FROM relational_full.mv_person_pair
    WHERE {count_column} > 0 AND {count_column} >= %(min_collaborations)s
    ORDER BY {count_column} DESC, person1_id, person2_id
    LIMIT CASE WHEN %(top_n)s < 0 THEN NULL ELSE %(top_n)s END
)
SELECT c.person1_id, p1.name AS person1_name, c.person2_id, p2.name AS person2_name,
       c.collaboration_count
FROM top_pairs AS c
JOIN relational_full.person AS p1 ON p1.person_id = c.person1_id COLLATE "default"
JOIN relational_full.person AS p2 ON p2.person_id = c.person2_id COLLATE "default"
ORDER BY c.collaboration_count DESC, c.person1_id, c.person2_id;
