MATCH (e:Entity)-[r:HAS_GENRE]->(g:Genre)
WHERE ($genre_id IS NULL OR g.genre_id=$genre_id) AND (NOT $strict OR r.source='imdb')
RETURN g.genre_id AS genre_id, g.name_zh AS name_zh, count(DISTINCT e) AS entity_count
ORDER BY entity_count DESC, genre_id
