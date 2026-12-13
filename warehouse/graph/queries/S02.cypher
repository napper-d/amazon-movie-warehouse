MATCH (e:Entity)-[:HAS_GENRE {source:'imdb'}]->(:Genre {genre_id:$genre_id})
WITH e, COUNT { (e)<-[:BELONGS_TO]-()<-[:REVIEWED]-() } AS reviews
MATCH (a:Person)-[x:ACTED_IN]->(e)<-[y:ACTED_IN]-(b:Person)
WHERE a.person_id < b.person_id AND
      (NOT $strict OR (x.sources IN ['imdb','imdb,page'] AND y.sources IN ['imdb','imdb,page']))
WITH a,b,count(*) AS entity_count,sum(reviews) AS review_count
RETURN a.person_id AS person1_id, a.name AS person1_name, b.person_id AS person2_id,
       b.name AS person2_name, entity_count, review_count
ORDER BY review_count DESC, entity_count DESC, person1_id, person2_id LIMIT $top_n
