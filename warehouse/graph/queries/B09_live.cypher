MATCH (a:Person)-[x:ACTED_IN]->(e:Entity)<-[y:ACTED_IN]-(b:Person)
WHERE a.person_id < b.person_id
  AND (NOT $strict OR (x.sources IN ['imdb','imdb,page'] AND y.sources IN ['imdb','imdb,page']))
  AND ($genre_id IS NULL OR EXISTS {
    MATCH (e)-[g:HAS_GENRE]->(:Genre {genre_id:$genre_id}) WHERE NOT $strict OR g.source='imdb'
  })
WITH a,b,count(*) AS collaboration_count
WHERE collaboration_count >= $min_collaborations
RETURN a.person_id AS person1_id, a.name AS person1_name, b.person_id AS person2_id, b.name AS person2_name, collaboration_count
ORDER BY collaboration_count DESC, person1_id, person2_id LIMIT $top_n
