-- B10 导演—演员合作 TopN
-- 口径：同一实体下一位 director 与一位 actor 构成一对，按实体去重；
--       排除同一人既导又演的自配对；
--       strict=true 时两侧人物边都只取 IMDb 支撑。
WITH directors AS (
  SELECT
    ep.entity_id AS entity_id,
    ep.person_id AS person_id
  FROM entity_person AS ep
  WHERE ep.role = 'director'
    AND (:strict = 0 OR ep.sources IN ('imdb', 'imdb,page'))
),
actors AS (
  SELECT
    ep.entity_id AS entity_id,
    ep.person_id AS person_id
  FROM entity_person AS ep
  WHERE ep.role = 'actor'
    AND (:strict = 0 OR ep.sources IN ('imdb', 'imdb,page'))
),
pairs AS (
  SELECT
    d.person_id AS director_id,
    a.person_id AS actor_id
  FROM directors AS d
  JOIN actors AS a
    ON a.entity_id = d.entity_id
   AND a.person_id <> d.person_id
)
SELECT
  pd.person_id AS director_id,
  pd.name AS director_name,
  pa.person_id AS actor_id,
  pa.name AS actor_name,
  COUNT(*) AS collaboration_count
FROM pairs AS x
JOIN person AS pd ON pd.person_id = x.director_id
JOIN person AS pa ON pa.person_id = x.actor_id
GROUP BY x.director_id, pd.name, x.actor_id, pa.name
HAVING COUNT(*) >= :min_collaborations
ORDER BY collaboration_count DESC, director_id ASC, actor_id ASC
LIMIT :top_n;
