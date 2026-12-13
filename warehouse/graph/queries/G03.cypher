// Local extension. The unique IMDb genre edge and unique actor credits give one cast per film.
MATCH (e:Entity)-[:HAS_GENRE {source:'imdb'}]->(:Genre {genre_id:$genre_id})
WITH e, COUNT { (e)<-[:BELONGS_TO]-()<-[:REVIEWED]-() } AS reviews
MATCH (p:Person)-[credit:ACTED_IN]->(e)
WHERE NOT $strict OR credit.sources IN ['imdb','imdb,page']
WITH e,reviews,p ORDER BY p.person_id
WITH e,reviews,collect(p) AS actors
WHERE size(actors)>=3
UNWIND range(0,size(actors)-3) AS i
WITH actors[i] AS a,collect({tail:actors[i+1..], n:reviews}) AS films
// Each triple belongs to a single lowest-ID actor. Global top N must be in that actor's top N.
CALL (films) {
  UNWIND films AS film
  WITH film.tail AS rest, film.n AS n
  UNWIND range(0,size(rest)-2) AS j
  UNWIND range(j+1,size(rest)-1) AS k
  WITH rest[j] AS b, rest[k] AS c, count(*) AS entity_count, sum(n) AS review_count
  RETURN b,c,entity_count,review_count
  ORDER BY review_count DESC,entity_count DESC,b.person_id,c.person_id LIMIT $top_n
}
WITH a,b,c,entity_count,review_count
ORDER BY review_count DESC,entity_count DESC,a.person_id,b.person_id,c.person_id LIMIT $top_n
RETURN a.person_id AS person1_id,a.name AS person1_name,b.person_id AS person2_id,
       b.name AS person2_name,c.person_id AS person3_id,c.name AS person3_name,entity_count,review_count
