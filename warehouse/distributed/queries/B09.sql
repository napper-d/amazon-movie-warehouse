-- B09 演员—演员合作 TopN（Spark SQL）
-- 口径：同一实体下两位 role='actor' 的人物构成一对，按实体去重；
--       配对固定 person1_id < person2_id，排除自配对与重复对；
--       strict=true 时演员边与类型过滤都只取 IMDb 支撑；
--       genre_id 非空时只统计该类型下的实体。
--
-- 分布式要点（核心集里最重的一条）：
--   actor_edges 自连接会放大数据，先过滤 strict 与 role 再 join；
--   pairs 只保留两列 person_id，尽早投影减内存。
--
-- Spark 3.5 限制：GROUP BY 里不能混用 join 进来的非分组列再在 SELECT 中
--   用别名引用（MISSING_AGGREGATION）。因此先只按 person_id 聚合成 pair_counts，
--   再 join person 取姓名，两步分开。
WITH actor_edges AS (
  SELECT ep.entity_id AS entity_id, ep.person_id AS person_id
  FROM movie_dw.entity_person AS ep
  WHERE ep.role = 'actor'
    AND (NOT {strict} OR ep.sources IN ('imdb', 'imdb,page'))
),
genre_entities AS (
  SELECT DISTINCT eg.entity_id AS entity_id
  FROM movie_dw.entity_genre AS eg
  WHERE eg.genre_id = {genre_id}
    AND (NOT {strict} OR eg.source = 'imdb')
),
pairs AS (
  SELECT
    a.person_id AS person1_id,
    b.person_id AS person2_id
  FROM actor_edges AS a
  JOIN actor_edges AS b
    ON b.entity_id = a.entity_id
   AND b.person_id > a.person_id
  WHERE {genre_id} IS NULL
     OR a.entity_id IN (SELECT entity_id FROM genre_entities)
),
pair_counts AS (
  SELECT
    person1_id,
    person2_id,
    COUNT(*) AS collaboration_count
  FROM pairs
  GROUP BY person1_id, person2_id
  HAVING COUNT(*) >= {min_collaborations}
)
SELECT
  c.person1_id AS person1_id,
  p1.name AS person1_name,
  c.person2_id AS person2_id,
  p2.name AS person2_name,
  c.collaboration_count AS collaboration_count
FROM pair_counts AS c
JOIN movie_dw.person AS p1
  ON p1.person_id = c.person1_id
JOIN movie_dw.person AS p2
  ON p2.person_id = c.person2_id
ORDER BY c.collaboration_count DESC, c.person1_id ASC, c.person2_id ASC
LIMIT {top_n}
