-- S02 类型内演员组合（2 人）
-- 口径：先取该类型（imdb 来源）的实体；
--       同一实体内两位 role='actor' 构成一对，person1_id < person2_id，排除自配对；
--       entity_count 为两人共同出演的实体数；
--       review_count 为这些实体全部评论之和（同一实体只累加一次）；
--       strict=true 时人物边只取 IMDb 支撑。
WITH genre_entities AS (
  SELECT DISTINCT
    eg.entity_id AS entity_id
  FROM entity_genre AS eg
  WHERE eg.genre_id = :genre_id
    AND eg.source = 'imdb'
),
actor_edges AS (
  SELECT
    ep.entity_id AS entity_id,
    ep.person_id AS person_id
  FROM entity_person AS ep
  JOIN genre_entities AS ge ON ge.entity_id = ep.entity_id
  WHERE ep.role = 'actor'
    AND (:strict = 0 OR ep.sources IN ('imdb', 'imdb,page'))
),
pairs AS (
  SELECT
    a.person_id AS person1_id,
    b.person_id AS person2_id,
    a.entity_id AS entity_id
  FROM actor_edges AS a
  JOIN actor_edges AS b
    ON b.entity_id = a.entity_id
   AND b.person_id > a.person_id
),
entity_reviews AS (
  SELECT
    ep.entity_id AS entity_id,
    COUNT(r.review_id) AS review_count
  FROM entity_product AS ep
  JOIN review AS r ON r.asin = ep.asin
  GROUP BY ep.entity_id
)
SELECT
  p1.person_id AS person1_id,
  p1.name AS person1_name,
  p2.person_id AS person2_id,
  p2.name AS person2_name,
  COUNT(DISTINCT x.entity_id) AS entity_count,
  COALESCE(SUM(er.review_count), 0) AS review_count
FROM pairs AS x
JOIN person AS p1 ON p1.person_id = x.person1_id
JOIN person AS p2 ON p2.person_id = x.person2_id
LEFT JOIN entity_reviews AS er ON er.entity_id = x.entity_id
GROUP BY x.person1_id, p1.name, x.person2_id, p2.name
ORDER BY review_count DESC, entity_count DESC, person1_id ASC, person2_id ASC
LIMIT :top_n;
