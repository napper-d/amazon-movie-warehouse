SELECT e.entity_id,e.display_title,e.year,e.tconst,e.method,e.confidence,p.asin,p.title,p.imdb_match_status
FROM movie_dw.entity e JOIN movie_dw.entity_product ep ON ep.entity_id=e.entity_id JOIN movie_dw.product p ON p.asin=ep.asin
WHERE e.year>{year} ORDER BY e.year DESC,e.entity_id,p.asin LIMIT 200
