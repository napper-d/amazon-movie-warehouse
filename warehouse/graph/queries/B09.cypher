MATCH (a:Person)-[r:CO_ACTED_WITH]->(b:Person)
WITH a,b, CASE WHEN $strict THEN r.supported ELSE r.total END AS collaboration_count
WHERE collaboration_count >= $min_collaborations
RETURN a.person_id AS person1_id, a.name AS person1_name, b.person_id AS person2_id, b.name AS person2_name, collaboration_count
ORDER BY collaboration_count DESC, person1_id, person2_id LIMIT $top_n
