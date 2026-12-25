WITH scores AS (
 SELECT e.entity_id,e.display_title,count(*) AS review_count,sum(CASE WHEN r.rating>=4 THEN 1 ELSE 0 END) AS positive_count
 FROM movie_dw.entity e JOIN movie_dw.entity_product ep ON ep.entity_id=e.entity_id JOIN movie_dw.review r ON r.asin=ep.asin
 LEFT JOIN movie_dw.entity_genre g ON g.entity_id=e.entity_id AND g.genre_id={genre_id} AND g.source='imdb'
 WHERE e.year BETWEEN {year_from} AND {year_to} AND ({genre_id} IS NULL OR g.genre_id IS NOT NULL)
 GROUP BY e.entity_id,e.display_title HAVING count(*)>=5
)
SELECT *,round(positive_count/review_count,4) AS positive_ratio FROM scores
ORDER BY positive_ratio DESC,review_count DESC,entity_id LIMIT {top_n}
