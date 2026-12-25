MATCH (e:Entity)<-[:BELONGS_TO]-(p:Product) WHERE toLower(e.display_title) CONTAINS toLower($keyword)
WITH e,p,COUNT { (p)<-[:REVIEWED]-() } AS n
RETURN e.entity_id AS entity_id,e.display_title AS display_title,e.year AS year,e.tconst AS tconst,e.imdb_title_type AS imdb_title_type,e.method AS method,count(p) AS product_count,
 sum(n) AS review_count,collect([p.asin,{product_title:p.title,v8_class:p.v8_class,page_status:p.page_status,media_format:p.media_format,review_count:n}]) AS products
ORDER BY year,display_title,entity_id
