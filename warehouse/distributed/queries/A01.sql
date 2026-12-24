WITH selected AS (
 SELECT e.entity_id,e.display_title,e.year,e.size AS version_count FROM movie_dw.entity e
 WHERE e.year BETWEEN {year_from} AND {year_to} AND e.size >= {min_versions}
 AND position(lower({keyword}) IN lower(e.display_title))>0
 AND ({genre_id} IS NULL OR e.entity_id IN (SELECT entity_id FROM movie_dw.entity_genre WHERE source='imdb' AND genre_id={genre_id}))
 AND ({actor}='' OR e.entity_id IN (SELECT a.entity_id FROM movie_dw.entity_person a JOIN movie_dw.person p ON p.person_id=a.person_id
 WHERE a.role='actor' AND lower(p.name)=lower({actor})))
 AND ({director}='' OR e.entity_id IN (SELECT a.entity_id FROM movie_dw.entity_person a JOIN movie_dw.person p ON p.person_id=a.person_id
 WHERE a.role='director' AND lower(p.name)=lower({director})))
)
SELECT e.entity_id,e.display_title,e.year,e.version_count,count(*) AS review_count,round(avg(r.rating),3) AS avg_rating,
 round(count(CASE WHEN r.rating>=4 THEN 1 END)/count(*),4) AS positive_ratio
FROM selected e JOIN movie_dw.entity_product ep ON ep.entity_id=e.entity_id JOIN movie_dw.review r ON r.asin=ep.asin
GROUP BY e.entity_id,e.display_title,e.year,e.version_count
HAVING count(*) >= {min_reviews} AND avg(r.rating)>={min_rating}
 AND 100*count(CASE WHEN r.rating>=4 THEN 1 END)>={min_positive}*count(*)
ORDER BY review_count DESC,e.entity_id LIMIT {top_n}
