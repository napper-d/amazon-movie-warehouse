WITH versions AS (
 SELECT e.entity_id,e.display_title,e.year,e.tconst,e.imdb_title_type,e.method,p.asin,p.title,p.v8_class,p.media_format,p.page_status,count(r.review_id) AS reviews
 FROM movie_dw.entity e JOIN movie_dw.entity_product ep ON ep.entity_id=e.entity_id JOIN movie_dw.product p ON p.asin=ep.asin
 LEFT JOIN movie_dw.review r ON r.asin=p.asin WHERE instr(lower(e.display_title),lower({keyword}))>0
 GROUP BY e.entity_id,e.display_title,e.year,e.tconst,e.imdb_title_type,e.method,p.asin,p.title,p.v8_class,p.media_format,p.page_status
)
SELECT entity_id,display_title,year,tconst,imdb_title_type,method,count(*) AS product_count,sum(reviews) AS review_count,
 to_json(map_from_entries(collect_list(struct(asin,named_struct('product_title',title,'v8_class',v8_class,
 'page_status',page_status,'media_format',media_format,'review_count',reviews)))),map('ignoreNullFields','false')) AS products
FROM versions GROUP BY entity_id,display_title,year,tconst,imdb_title_type,method ORDER BY year NULLS LAST,display_title,entity_id
