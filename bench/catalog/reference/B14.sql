-- B14 哈利波特系列溯源
-- 口径：标题包含关键词（英文忽略大小写）；
--       entity_count / product_count / review_count 为整个匹配集合的汇总；
--       第一部取年份最早，年份为空排最后，年份相同按标题、entity_id；
--       first_version_count 为 entity.size，first_product_count 为商品数。
WITH matched AS (
  SELECT
    e.entity_id,
    e.display_title,
    e.year,
    e.size
  FROM entity AS e
  WHERE e.display_title IS NOT NULL
    AND instr(lower(e.display_title), lower(:keyword)) > 0
),
totals AS (
  SELECT
    (SELECT COUNT(*) FROM matched) AS entity_count,
    (
      SELECT COUNT(*)
      FROM entity_product AS ep
      WHERE ep.entity_id IN (SELECT entity_id FROM matched)
    ) AS product_count,
    (
      SELECT COUNT(*)
      FROM entity_product AS ep
      JOIN review AS r ON r.asin = ep.asin
      WHERE ep.entity_id IN (SELECT entity_id FROM matched)
    ) AS review_count
),
first AS (
  SELECT
    entity_id,
    display_title,
    year,
    size
  FROM matched
  ORDER BY (year IS NULL), year ASC, display_title ASC, entity_id ASC
  LIMIT 1
)
SELECT
  t.entity_count AS entity_count,
  t.product_count AS product_count,
  t.review_count AS review_count,
  f.entity_id AS first_entity_id,
  f.display_title AS first_title,
  f.year AS first_year,
  f.size AS first_version_count,
  (
    SELECT COUNT(*)
    FROM entity_product AS ep
    WHERE ep.entity_id = f.entity_id
  ) AS first_product_count,
  (
    SELECT COUNT(*)
    FROM entity_product AS ep
    JOIN review AS r ON r.asin = ep.asin
    WHERE ep.entity_id = f.entity_id
  ) AS first_review_count
FROM totals AS t
LEFT JOIN first AS f ON 1 = 1;
