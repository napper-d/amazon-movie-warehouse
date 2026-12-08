CALL () {
  MATCH (p:Person {person_id:$person_id}) RETURN p
  UNION ALL
  MATCH (p:Person {name:$person_name}) WHERE $person_id IS NULL RETURN p
  UNION ALL
  MATCH (p:Person {name_key:$key})
  WHERE $person_id IS NULL AND NOT EXISTS { (:Person {name:$person_name}) }
  RETURN p
}
MATCH (p)-[r:ACTED_IN]->(e:Entity)
WHERE NOT $strict OR r.sources IN ['imdb','imdb,page']
RETURN p.person_id AS person_id, p.name AS name, count(DISTINCT e) AS acted_count,
       count(DISTINCT CASE WHEN r.ordering =~ '[0-9]+' AND toInteger(r.ordering) <= 5 THEN e END) AS lead_count
ORDER BY acted_count DESC, person_id
