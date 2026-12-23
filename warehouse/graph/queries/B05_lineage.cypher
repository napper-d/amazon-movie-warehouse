MATCH (a:TitleAlias {normalized_title: $key})-[r:ALIAS_OF]->(e:Entity {entity_id: $id})
      <-[:BELONGS_TO]-(p:Product)
RETURN a.normalized_title AS keyword, r.source AS source, r.tconst AS tconst,
       e.entity_id AS entity_id, e.display_title AS title, p.asin AS asin,
       COUNT { (p)<-[:REVIEWED]-(:Reviewer) } AS reviews
ORDER BY asin
