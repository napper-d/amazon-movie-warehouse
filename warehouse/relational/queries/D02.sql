SELECT e.entity_id,e.display_title,e.year,e.tconst,e.method,e.confidence,p.asin,p.title,p.imdb_match_status
FROM {entity} e JOIN {entity_product} ep ON ep.entity_id=e.entity_id JOIN {product} p ON p.asin=ep.asin
WHERE e.year>%(year)s ORDER BY e.year DESC,e.entity_id,p.asin LIMIT 200
