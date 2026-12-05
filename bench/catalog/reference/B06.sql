-- B06 导演作品数
-- 口径：role='director'，按 entity 去重计数；
--       person_id 与 person_name 二选一，person_name 先精确匹配 person.name，
--       没有精确匹配时才退回 name_key；strict=true 只取 IMDb 支撑的边。
WITH target AS (
  SELECT
    p.person_id,
    p.name
  FROM person AS p
  WHERE (:person_id IS NOT NULL AND p.person_id = :person_id)
     OR (
       :person_id IS NULL
       AND :person_name IS NOT NULL
       AND (
         p.name = :person_name
         OR (
           p.name_key = lower(:person_name)
           AND NOT EXISTS (
             SELECT 1 FROM person AS p2 WHERE p2.name = :person_name
           )
         )
       )
     )
)
SELECT
  t.person_id AS person_id,
  t.name AS name,
  COUNT(DISTINCT ep.entity_id) AS directed_count
FROM target AS t
JOIN entity_person AS ep
  ON ep.person_id = t.person_id
 AND ep.role = 'director'
WHERE :strict = 0
   OR ep.sources IN ('imdb', 'imdb,page')
GROUP BY t.person_id, t.name
ORDER BY directed_count DESC, t.person_id ASC;
