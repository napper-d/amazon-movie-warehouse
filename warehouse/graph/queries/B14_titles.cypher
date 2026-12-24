// Same entity selection as B05. Group once per ASIN before building B14 detail.
CALL () {
  MATCH (e:Entity) WHERE e.title_key CONTAINS $title_term
  RETURN e
  UNION
  MATCH (:TitleAlias {normalized_title: $alias_key})-[:ALIAS_OF]->(e:Entity)
  RETURN e
}
MATCH (e)<-[:BELONGS_TO]-(p:Product)
WITH e, p, COUNT { (p)<-[:REVIEWED]-() } AS n
RETURN e.entity_id AS entity_id, e.display_title AS display_title, e.year AS year,
       e.tconst AS tconst, e.imdb_title_type AS imdb_title_type, e.method AS method,
       count(p) AS product_count, sum(n) AS review_count,
       collect([p.asin, {product_title: p.title, v8_class: p.v8_class,
                         media_format: p.media_format, page_status: p.page_status,
                         review_count: n}]) AS products
ORDER BY year, display_title, entity_id
