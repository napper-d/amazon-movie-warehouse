MATCH (a:Person)-[r:WORKED_WITH]->(b:Person)
WITH a,b, CASE WHEN $strict THEN r.supported ELSE r.total END AS collaboration_count
WHERE collaboration_count >= $min_collaborations
RETURN a.person_id AS director_id, a.name AS director_name, b.person_id AS actor_id, b.name AS actor_name, collaboration_count
ORDER BY collaboration_count DESC, director_id, actor_id LIMIT $top_n
