-- B07 演员参演/主演作品数
-- 口径：role='actor'；
--       acted_count = 全部演员边去重实体数；
--       lead_count  = ordering 为纯数字且 CAST(ordering AS INTEGER) <= 5 的实体数，
--                     空值、空串、非数字、页面边无 ordering 只计入 acted_count；
--       person_name 先精确匹配 person.name，没有精确匹配时才退回 name_key；
--       strict=true 只取 IMDb 支撑的边。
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
  COUNT(DISTINCT ep.entity_id) AS acted_count,
  COUNT(DISTINCT CASE
    WHEN ep.ordering IS NOT NULL
     AND ep.ordering <> ''
     AND ep.ordering NOT GLOB '*[^0-9]*'
     AND CAST(ep.ordering AS INTEGER) <= 5
    THEN ep.entity_id
  END) AS lead_count
FROM target AS t
JOIN entity_person AS ep
  ON ep.person_id = t.person_id
 AND ep.role = 'actor'
WHERE :strict = 0
   OR ep.sources IN ('imdb', 'imdb,page')
GROUP BY t.person_id, t.name
ORDER BY acted_count DESC, t.person_id ASC;
