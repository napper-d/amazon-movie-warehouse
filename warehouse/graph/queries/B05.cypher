// UNION removes duplicate entities before either count is evaluated.
CALL () {
  MATCH (e:Entity) WHERE e.title_key CONTAINS $title_term
  RETURN e
  UNION
  MATCH (:TitleAlias {normalized_title: $alias_key})-[:ALIAS_OF]->(e:Entity)
  RETURN e
}
RETURN e.entity_id AS entity_id, e.display_title AS display_title, e.year AS year,
       e.size AS version_count, COUNT { (e)<-[:BELONGS_TO]-() } AS product_count,
       COUNT { (e)<-[:BELONGS_TO]-()<-[:REVIEWED]-() } AS review_count
ORDER BY review_count DESC, product_count DESC, entity_id LIMIT $limit
