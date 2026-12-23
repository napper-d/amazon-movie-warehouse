SELECT e.year,count(DISTINCT e.entity_id) AS entity_count,count(r.review_id) AS review_count,round(avg(r.rating),3) AS avg_rating
FROM movie_dw.entity e JOIN movie_dw.entity_genre g ON e.entity_id=g.entity_id
LEFT JOIN movie_dw.entity_product ep ON e.entity_id=ep.entity_id LEFT JOIN movie_dw.review r ON ep.asin=r.asin
WHERE g.genre_id={genre_id} AND g.source='imdb' AND e.year BETWEEN {year_from} AND {year_to}
GROUP BY e.year ORDER BY e.year
