MATCH (e:Entity)-[:HAS_GENRE {source:'imdb'}]->(:Genre {genre_id:$genre_id})
WHERE $year_from<=e.year<=$year_to
OPTIONAL MATCH (e)<-[:BELONGS_TO]-()<- [r:REVIEWED]-()
RETURN e.year AS year,count(DISTINCT e) AS entity_count,count(r) AS review_count,round(avg(r.rating),3,'HALF_UP') AS avg_rating ORDER BY year
