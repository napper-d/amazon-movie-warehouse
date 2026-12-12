-- B09 演员—演员合作 TopN
-- 口径：同一实体下两位 role='actor' 的人物构成一对，按实体去重；
--       配对固定为 person1_id < person2_id，排除自配对与重复对；
--       strict=true 时演员边与类型过滤都只取 IMDb 支撑；
--       genre_id 非空时只统计该类型下的实体。
WITH actor_edges AS (
  SELECT
    ep.entity_id AS entity_id,
    ep.person_id AS person_id
  FROM entity_person AS ep
  WHERE ep.role = 'actor'
    AND (:strict = 0 OR ep.sources IN ('imdb', 'imdb,page'))
),
genre_entities AS (
  SELECT DISTINCT
    eg.entity_id AS entity_id
  FROM entity_genre AS eg
  WHERE eg.genre_id = :genre_id
    AND (:strict = 0 OR eg.source = 'imdb')
),
pairs AS (
  SELECT
    a.person_id AS person1_id,
    b.person_id AS person2_id
  FROM actor_edges AS a
  JOIN actor_edges AS b
    ON b.entity_id = a.entity_id
   AND b.person_id > a.person_id
  WHERE :genre_id IS NULL
     OR a.entity_id IN (SELECT entity_id FROM genre_entities)
)
SELECT
  p1.person_id AS person1_id,
  p1.name AS person1_name,
  p2.person_id AS person2_id,
  p2.name AS person2_name,
  COUNT(*) AS collaboration_count
FROM pairs AS x
JOIN person AS p1 ON p1.person_id = x.person1_id
JOIN person AS p2 ON p2.person_id = x.person2_id
GROUP BY x.person1_id, p1.name, x.person2_id, p2.name
HAVING COUNT(*) >= :min_collaborations
ORDER BY collaboration_count DESC, person1_id ASC, person2_id ASC
LIMIT :top_n;
