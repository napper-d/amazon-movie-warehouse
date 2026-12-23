MATCH (e:Entity) WHERE $year_from<=e.year<=$year_to AND e.size >= $min_versions
 AND toLower(e.display_title) CONTAINS toLower($keyword)
 AND ($genre_id IS NULL OR EXISTS { (e)-[:HAS_GENRE {source:'imdb'}]->(:Genre {genre_id:$genre_id}) })
 AND ($actor='' OR EXISTS { MATCH (e)<-[:ACTED_IN]-(a) WHERE toLower(a.name)=toLower($actor) })
 AND ($director='' OR EXISTS { MATCH (e)<-[:DIRECTED]-(d) WHERE toLower(d.name)=toLower($director) })
MATCH (e)<-[:BELONGS_TO]-()<- [r:REVIEWED]-()
WITH e,count(*) AS n,avg(r.rating) AS score,count(CASE WHEN r.rating>=4 THEN 1 END) AS good
WHERE n>=$min_reviews AND score>=$min_rating AND 100*good>=n*$min_positive
RETURN e.entity_id AS entity_id,e.display_title AS display_title,e.year AS year,e.size AS version_count,
 n AS review_count,round(score,3,'HALF_UP') AS avg_rating,round(1.0*good/n,4,'HALF_UP') AS positive_ratio
ORDER BY review_count DESC,entity_id LIMIT $top_n
