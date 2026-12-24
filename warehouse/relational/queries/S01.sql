WITH target AS (
 SELECT * FROM {entity} WHERE (%(tconst)s::text IS NOT NULL AND tconst=%(tconst)s) OR (%(tconst)s::text IS NULL AND entity_id=%(entity_id)s)
), reviews AS (
 SELECT ep.entity_id,count(*) AS review_count,round(avg(r.rating)::numeric,3)::float8 AS avg_rating
 FROM target t JOIN {entity_product} ep ON t.entity_id=ep.entity_id JOIN {review} r ON ep.asin=r.asin GROUP BY ep.entity_id
), genres AS (
 SELECT a.entity_id,coalesce(json_agg(g.name_zh ORDER BY g.genre_id)::text,'[]') AS names FROM {entity_genre} a JOIN {genre_dim} g ON g.genre_id=a.genre_id WHERE a.source='imdb'
 AND a.entity_id IN (SELECT entity_id FROM target) GROUP BY a.entity_id
), directors AS (
 SELECT a.entity_id,coalesce(json_agg(p.name ORDER BY p.person_id)::text,'[]') AS names FROM {entity_person} a JOIN {person} p ON p.person_id=a.person_id WHERE a.role='director'
 AND a.entity_id IN (SELECT entity_id FROM target) GROUP BY a.entity_id
), actors AS (
 SELECT a.entity_id,coalesce(json_agg(p.name ORDER BY CASE WHEN a.ordering ~ '^[0-9]+$' THEN a.ordering::int END NULLS LAST,p.person_id)::text,'[]') AS names FROM {entity_person} a JOIN {person} p ON p.person_id=a.person_id WHERE a.role='actor'
 AND a.entity_id IN (SELECT entity_id FROM target) GROUP BY a.entity_id
)
SELECT t.entity_id,t.display_title,t.year,t.runtime_minutes,t.imdb_title_type,
 coalesce(g.names,'[]') AS genres,coalesce(d.names,'[]') AS directors,coalesce(a.names,'[]') AS cast,
 coalesce(r.review_count,0) AS review_count,r.avg_rating
FROM target t LEFT JOIN reviews r ON r.entity_id=t.entity_id LEFT JOIN genres g ON g.entity_id=t.entity_id
LEFT JOIN directors d ON d.entity_id=t.entity_id LEFT JOIN actors a ON a.entity_id=t.entity_id
