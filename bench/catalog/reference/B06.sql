-- 先定位人物，再分别计算每位人物的导演作品数。
SELECT
    p.person_id,
    p.name,
    (
        SELECT COUNT(DISTINCT ep.entity_id)
        FROM entity_person AS ep
        WHERE ep.person_id = p.person_id
          AND ep.role = 'director'
          AND (:strict = 0 OR ep.sources IN ('imdb', 'imdb,page'))
    ) AS directed_count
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
ORDER BY directed_count DESC, p.person_id;
