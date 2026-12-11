SELECT
    year,
    COUNT(DISTINCT entity_id) AS entity_count
FROM {entity}
WHERE year BETWEEN %(year_from)s AND %(year_to)s
GROUP BY year
ORDER BY year;
