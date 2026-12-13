MATCH (a:Person)-[x:DIRECTED]->(e:Entity)<-[y:ACTED_IN]-(b:Person)
WHERE a.person_id <> b.person_id
  AND (NOT $strict OR (x.sources IN ['imdb','imdb,page'] AND y.sources IN ['imdb','imdb,page']))
WITH a,b,count(*) AS collaboration_count
WHERE collaboration_count >= $min_collaborations
RETURN a.person_id AS director_id, a.name AS director_name, b.person_id AS actor_id, b.name AS actor_name, collaboration_count
ORDER BY collaboration_count DESC, director_id, actor_id LIMIT $top_n
