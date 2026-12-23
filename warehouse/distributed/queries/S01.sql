WITH target AS (
 SELECT * FROM movie_dw.entity WHERE ({tconst} IS NOT NULL AND tconst={tconst}) OR ({tconst} IS NULL AND entity_id={entity_id})
), reviews AS (
 SELECT ep.entity_id,count(*) AS review_count,round(avg(r.rating),3) AS avg_rating
 FROM target t JOIN movie_dw.entity_product ep ON t.entity_id=ep.entity_id JOIN movie_dw.review r ON ep.asin=r.asin GROUP BY ep.entity_id
), genres AS (
 SELECT a.entity_id,to_json(transform(sort_array(collect_list(struct(g.genre_id,g.name_zh AS label))),x->x.label)) AS names FROM movie_dw.entity_genre a JOIN movie_dw.genre_dim g ON g.genre_id=a.genre_id WHERE a.source='imdb'
 AND a.entity_id IN (SELECT entity_id FROM target) GROUP BY a.entity_id
), directors AS (
 SELECT a.entity_id,to_json(transform(sort_array(collect_list(struct(p.person_id,p.name AS label))),x->x.label)) AS names FROM movie_dw.entity_person a JOIN movie_dw.person p ON p.person_id=a.person_id WHERE a.role='director'
 AND a.entity_id IN (SELECT entity_id FROM target) GROUP BY a.entity_id
), actors AS (
 SELECT a.entity_id,to_json(transform(sort_array(collect_list(struct(coalesce(try_cast(a.ordering AS int),2147483647) AS pos,p.person_id,p.name AS label))),x->x.label)) AS names FROM movie_dw.entity_person a JOIN movie_dw.person p ON p.person_id=a.person_id WHERE a.role='actor'
 AND a.entity_id IN (SELECT entity_id FROM target) GROUP BY a.entity_id
)
SELECT t.entity_id,t.display_title,t.year,t.runtime_minutes,t.imdb_title_type,
 coalesce(g.names,'[]') AS genres,coalesce(d.names,'[]') AS directors,coalesce(a.names,'[]') AS cast,
 coalesce(r.review_count,0) AS review_count,r.avg_rating
FROM target t LEFT JOIN reviews r ON r.entity_id=t.entity_id LEFT JOIN genres g ON g.entity_id=t.entity_id
LEFT JOIN directors d ON d.entity_id=t.entity_id LEFT JOIN actors a ON a.entity_id=t.entity_id
