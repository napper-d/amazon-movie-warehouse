WITH matched AS (
    SELECT p.person_id, p.name
    FROM person AS p
    WHERE (:person_id <> '' AND p.person_id = :person_id)
       OR (:person_id = '' AND :person_name <> '' AND (
           p.name = :person_name
           OR (
               :person_name_key <> ''
               AND p.name_key = :person_name_key
               AND NOT EXISTS (SELECT 1 FROM person WHERE name = :person_name)
           )
       ))
),
credits AS (
    SELECT ep.person_id, ep.entity_id, trim(ep.ordering) AS ranking
    FROM entity_person AS ep
    JOIN matched AS m ON m.person_id = ep.person_id
    WHERE ep.role = 'actor'
      AND (:strict = 0 OR ep.sources IN ('imdb', 'imdb,page'))
),
parsed_credits AS (
    SELECT person_id, entity_id, ranking,
           CASE WHEN substr(ranking, 1, 1) IN ('+', '-')
                THEN substr(ranking, 2) ELSE ranking END AS digits
    FROM credits
)
SELECT
    m.person_id,
    m.name,
    COUNT(DISTINCT c.entity_id) AS acted_count,
    COUNT(DISTINCT CASE
        WHEN c.digits <> '' AND c.digits NOT GLOB '*[^0-9]*'
          AND CAST(c.ranking AS INTEGER) <= 5
        THEN c.entity_id
    END) AS lead_count
FROM matched AS m
LEFT JOIN parsed_credits AS c ON c.person_id = m.person_id
GROUP BY m.person_id, m.name
ORDER BY acted_count DESC, m.person_id;
