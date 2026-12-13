WITH exact_name AS (
    SELECT person_id, name
    FROM {person}
    WHERE %(person_id)s::text IS NULL AND %(person_name)s::text IS NOT NULL AND name = %(person_name)s
),
matched_people AS (
    SELECT person_id, name
    FROM {person}
    WHERE %(person_id)s::text IS NOT NULL AND person_id = %(person_id)s
    UNION ALL
    SELECT person_id, name FROM exact_name
    UNION ALL
    SELECT person_id, name
    FROM {person}
    WHERE %(person_id)s::text IS NULL AND %(person_name)s::text IS NOT NULL
      AND name_key = lower(%(person_name)s::text COLLATE "C") COLLATE "default"
      AND NOT EXISTS (SELECT 1 FROM exact_name)
)
SELECT
    p.person_id,
    p.name,
    COUNT(DISTINCT ep.entity_id) AS acted_count,
    COUNT(DISTINCT ep.entity_id) FILTER (
        WHERE CASE WHEN ep.ordering ~ '^[0-9]+$'
                   THEN ep.ordering::numeric <= 5
                   ELSE FALSE END
    ) AS lead_count
FROM matched_people AS p
JOIN {entity_person} AS ep
    ON ep.person_id = p.person_id
    AND ep.role = 'actor'
    AND (NOT %(strict)s OR ep.sources IN ('imdb', 'imdb,page'))
GROUP BY p.person_id, p.name
ORDER BY acted_count DESC, p.person_id COLLATE "C";
