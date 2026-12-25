-- B14 系列溯源（Spark SQL，跨语言片名查询扩展版 9169）
-- 原标题按 title_term 做大小写不敏感子串匹配；中文别名按 alias_key 精确
-- 匹配 title_lookup_9169.normalized_title；两路 entity_id 先 UNION 去重，
-- 再按 ASIN 汇总商品版本。输出列、排序与当前 9 列查询契约不变。
WITH matched AS (
  SELECT entity_id
  FROM movie_dw.entity
  WHERE display_title IS NOT NULL
    AND instr(lower(display_title), lower({title_term})) > 0
  UNION
  SELECT entity_id
  FROM movie_dw.title_lookup_9169
  WHERE normalized_title = {alias_key}
),
versions AS (
 SELECT e.entity_id,e.display_title,e.year,e.tconst,e.imdb_title_type,e.method,p.asin,p.title,p.v8_class,p.media_format,p.page_status,count(r.review_id) AS reviews
 FROM matched AS m
 JOIN movie_dw.entity e ON e.entity_id=m.entity_id
 JOIN movie_dw.entity_product ep ON ep.entity_id=e.entity_id
 JOIN movie_dw.product p ON p.asin=ep.asin
 LEFT JOIN movie_dw.review r ON r.asin=p.asin
 GROUP BY e.entity_id,e.display_title,e.year,e.tconst,e.imdb_title_type,e.method,p.asin,p.title,p.v8_class,p.media_format,p.page_status
)
SELECT entity_id,display_title,year,tconst,imdb_title_type,method,count(*) AS product_count,sum(reviews) AS review_count,
 to_json(map_from_entries(collect_list(struct(asin,named_struct('product_title',title,'v8_class',v8_class,
 'page_status',page_status,'media_format',media_format,'review_count',reviews)))),map('ignoreNullFields','false')) AS products
FROM versions GROUP BY entity_id,display_title,year,tconst,imdb_title_type,method ORDER BY year NULLS LAST,display_title,entity_id
