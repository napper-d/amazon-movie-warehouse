WITH selected AS (
 SELECT e.entity_id,e.display_title,e.year,e.size AS version_count FROM {entity} e
 WHERE e.year BETWEEN %(year_from)s AND %(year_to)s AND e.size >= %(min_versions)s
 AND position(lower(%(keyword)s) IN lower(e.display_title))>0
 AND (%(genre_id)s::text IS NULL OR e.entity_id IN (SELECT entity_id FROM {entity_genre} WHERE source='imdb' AND genre_id=%(genre_id)s))
 AND (%(actor)s='' OR e.entity_id IN (SELECT a.entity_id FROM {entity_person} a JOIN {person} p ON p.person_id=a.person_id
 WHERE a.role='actor' AND lower(p.name)=lower(%(actor)s)))
 AND (%(director)s='' OR e.entity_id IN (SELECT a.entity_id FROM {entity_person} a JOIN {person} p ON p.person_id=a.person_id
 WHERE a.role='director' AND lower(p.name)=lower(%(director)s)))
)
SELECT e.entity_id,e.display_title,e.year,e.version_count,count(*) AS review_count,round(avg(r.rating)::numeric,3)::float8 AS avg_rating,
 round(avg(CASE WHEN r.rating>=4 THEN 1.0 ELSE 0.0 END),4)::float8 AS positive_ratio
FROM selected e JOIN {entity_product} ep ON ep.entity_id=e.entity_id JOIN {review} r ON r.asin=ep.asin
GROUP BY e.entity_id,e.display_title,e.year,e.version_count
HAVING count(*) >= %(min_reviews)s AND avg(r.rating)>=%(min_rating)s
 AND avg(CASE WHEN r.rating>=4 THEN 100.0 ELSE 0.0 END)>=%(min_positive)s
ORDER BY review_count DESC,e.entity_id LIMIT %(top_n)s
