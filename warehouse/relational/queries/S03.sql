WITH scores AS (
 SELECT e.entity_id,e.display_title,count(*) AS review_count,sum(CASE WHEN r.rating>=4 THEN 1 ELSE 0 END) AS positive_count
 FROM {entity} e JOIN {entity_product} ep ON ep.entity_id=e.entity_id JOIN {review} r ON r.asin=ep.asin
 LEFT JOIN {entity_genre} g ON g.entity_id=e.entity_id AND g.genre_id=%(genre_id)s AND g.source='imdb'
 WHERE e.year BETWEEN %(year_from)s AND %(year_to)s AND (%(genre_id)s::text IS NULL OR g.genre_id IS NOT NULL)
 GROUP BY e.entity_id,e.display_title HAVING count(*)>=5
)
SELECT *,round(1.0*positive_count/review_count,4)::float8 AS positive_ratio FROM scores
ORDER BY positive_ratio DESC,review_count DESC,entity_id LIMIT %(top_n)s
