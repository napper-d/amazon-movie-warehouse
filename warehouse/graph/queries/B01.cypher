MATCH (e:Entity)
WHERE $year_from <= e.year <= $year_to
RETURN e.year AS year, count(*) AS entity_count ORDER BY year
