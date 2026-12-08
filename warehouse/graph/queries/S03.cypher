MATCH (e:Entity)
WHERE $year_from <= e.year <= $year_to AND
  ($genre_id IS NULL OR EXISTS { (e)-[:HAS_GENRE {source:'imdb'}]->(:Genre {genre_id:$genre_id}) })
MATCH (e)<-[:BELONGS_TO]-()<- [r:REVIEWED]-()
WITH e,count(*) AS review_count,count(CASE WHEN r.rating>=4 THEN 1 END) AS positive_count
WHERE review_count>=5
RETURN e.entity_id AS entity_id,e.display_title AS display_title, review_count, positive_count,
       round(1.0*positive_count/review_count,4) AS positive_ratio
ORDER BY positive_ratio DESC, review_count DESC, entity_id LIMIT $top_n
