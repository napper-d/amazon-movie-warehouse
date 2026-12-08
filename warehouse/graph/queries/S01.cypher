CALL () {
  MATCH (e:Entity {entity_id:$entity_id}) RETURN e
  UNION ALL
  MATCH (e:Entity {tconst:$tconst}) WHERE $entity_id IS NULL RETURN e
}
CALL (e) {
  MATCH (e)<-[:BELONGS_TO]-()<-[r:REVIEWED]-()
  RETURN count(*) AS review_count, round(avg(r.rating),3) AS avg_rating
}
RETURN e.entity_id AS entity_id, e.display_title AS display_title, e.year AS year,
       e.runtime_minutes AS runtime_minutes, e.imdb_title_type AS imdb_title_type,
       COLLECT { MATCH (e)-[:HAS_GENRE {source:'imdb'}]->(g) RETURN g.name_zh ORDER BY g.genre_id } AS genres,
       COLLECT { MATCH (e)<-[:DIRECTED]-(d) RETURN d.name ORDER BY d.person_id } AS directors,
       COLLECT { MATCH (e)<-[a:ACTED_IN]-(p) RETURN p.name ORDER BY a.ordering IS NULL, coalesce(toInteger(a.ordering),0), p.person_id } AS cast,
       review_count, avg_rating
