-- S01 实体全景
-- 口径：entity_id 或 tconst 定位单个实体；
--       genres 取 entity_genre.source='imdb'，按 genre_id 升序；
--       directors / cast 取全部人物边，cast 按 ordering 数字升序、空值排后、再按 person_id；
--       三个数组都输出紧凑 JSON 字符串，例如 ["A","B"]；
--       review_count / avg_rating 经 entity_product 汇总到实体。
SELECT
  e.entity_id AS entity_id,
  e.display_title AS display_title,
  e.year AS year,
  e.runtime_minutes AS runtime_minutes,
  e.imdb_title_type AS imdb_title_type,
  (
    SELECT json_group_array(name)
    FROM (
      SELECT g.name_zh AS name
      FROM entity_genre AS eg
      JOIN genre_dim AS g ON g.genre_id = eg.genre_id
      WHERE eg.entity_id = e.entity_id
        AND eg.source = 'imdb'
      ORDER BY eg.genre_id ASC
    )
  ) AS genres,
  (
    SELECT json_group_array(name)
    FROM (
      SELECT p.name AS name
      FROM entity_person AS ep
      JOIN person AS p ON p.person_id = ep.person_id
      WHERE ep.entity_id = e.entity_id
        AND ep.role = 'director'
      ORDER BY ep.person_id ASC
    )
  ) AS directors,
  (
    SELECT json_group_array(name)
    FROM (
      SELECT p.name AS name
      FROM entity_person AS ep
      JOIN person AS p ON p.person_id = ep.person_id
      WHERE ep.entity_id = e.entity_id
        AND ep.role = 'actor'
      ORDER BY (ep.ordering IS NULL), CAST(ep.ordering AS INTEGER) ASC, ep.person_id ASC
    )
  ) AS cast,
  (
    SELECT COUNT(*)
    FROM entity_product AS ep
    JOIN review AS r ON r.asin = ep.asin
    WHERE ep.entity_id = e.entity_id
  ) AS review_count,
  (
    SELECT ROUND(AVG(r.rating), 3)
    FROM entity_product AS ep
    JOIN review AS r ON r.asin = ep.asin
    WHERE ep.entity_id = e.entity_id
  ) AS avg_rating
FROM entity AS e
WHERE (:entity_id IS NOT NULL AND e.entity_id = :entity_id)
   OR (:entity_id IS NULL AND :tconst IS NOT NULL AND e.tconst = :tconst);
