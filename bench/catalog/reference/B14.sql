-- B14 哈利波特系列溯源
-- 口径：标题包含关键词（英文忽略大小写）；一行一个命中实体；
--       商品版本按 asin 聚合为 JSON 对象（键为 asin），供界面展开核对；
--       排序：年份（空排最后）、标题、entity_id。
WITH matched AS (
  SELECT
    entity_id,
    display_title,
    year
  FROM entity
  WHERE display_title IS NOT NULL
    AND instr(lower(display_title), lower(:keyword)) > 0
),
product_rows AS (
  SELECT
    ep.entity_id,
    p.asin,
    p.title AS product_title,
    p.v8_class,
    p.media_format,
    (SELECT COUNT(*) FROM review AS r WHERE r.asin = p.asin) AS review_count
  FROM entity_product AS ep
  JOIN product AS p ON p.asin = ep.asin
  WHERE ep.entity_id IN (SELECT entity_id FROM matched)
)
SELECT
  m.entity_id AS entity_id,
  m.display_title AS display_title,
  m.year AS year,
  COUNT(pr.asin) AS product_count,
  COALESCE(SUM(pr.review_count), 0) AS review_count,
  COALESCE(
    json_group_object(
      pr.asin,
      json_object(
        'product_title', pr.product_title,
        'v8_class', pr.v8_class,
        'media_format', pr.media_format,
        'review_count', pr.review_count
      )
    ) FILTER (WHERE pr.asin IS NOT NULL),
    '{}'
  ) AS products
FROM matched AS m
LEFT JOIN product_rows AS pr ON pr.entity_id = m.entity_id
GROUP BY m.entity_id, m.display_title, m.year
ORDER BY
  (m.year IS NULL),
  m.year ASC,
  m.display_title ASC,
  m.entity_id ASC;
