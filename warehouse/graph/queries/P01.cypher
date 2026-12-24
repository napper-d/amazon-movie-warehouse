MATCH (:Person {person_id:$person_id})-[a:ACTED_IN|DIRECTED]->(e:Entity)
RETURN e.entity_id AS entity_id,e.display_title AS display_title,e.year AS year,
 CASE WHEN type(a)='ACTED_IN' THEN 'actor' ELSE 'director' END AS role,toString(a.ordering) AS ordering
ORDER BY year IS NULL,year DESC,entity_id,role
