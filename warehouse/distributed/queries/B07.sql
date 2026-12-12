-- B07 演员参演/主演作品数（Spark SQL）
-- 口径：role='actor'；
--       acted_count = 全部演员边去重实体数；
--       lead_count  = ordering 为纯数字且 CAST(ordering AS INTEGER) <= 5 的实体数，
--                     空值、空串、非数字、页面边无 ordering 只计入 acted_count；
--       person_name 先精确匹配 person.name，没有精确匹配时才退回 name_key；
--       strict=true 只取 IMDb 支撑的边。
--
-- Spark 与 SQLite 的差异：
--   SQLite 用 ordering NOT GLOB '*[^0-9]*' 判断纯数字，
--   Spark 用 rlike '^[0-9]+$' 等价表达（只允许数字字符，至少一位）。
WITH target AS (
  SELECT p.person_id AS person_id, p.name AS name
  FROM movie_dw.person AS p
  WHERE ({person_id} IS NOT NULL AND p.person_id = {person_id})
     OR (
       {person_id} IS NULL
       AND {person_name} IS NOT NULL
       AND (
         p.name = {person_name}
         OR (
           p.name_key = lower({person_name})
           AND NOT EXISTS (
             SELECT 1 FROM movie_dw.person AS p2 WHERE p2.name = {person_name}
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
     AND ep.ordering RLIKE '^[0-9]+$'
     AND CAST(ep.ordering AS INT) <= 5
    THEN ep.entity_id
  END) AS lead_count
FROM target AS t
JOIN movie_dw.entity_person AS ep
  ON ep.person_id = t.person_id
 AND ep.role = 'actor'
WHERE NOT {strict}
   OR ep.sources IN ('imdb', 'imdb,page')
GROUP BY t.person_id, t.name
ORDER BY acted_count DESC, t.person_id ASC
