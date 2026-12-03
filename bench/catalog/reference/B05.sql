-- B05 片名检索与版本数
-- 口径：标题包含关键词，英文忽略大小写；版本数取 entity.size；
--       商品数与评论数经 entity_product 汇总。
WITH matched AS (
  SELECT
    e.entity_id,
    e.display_title,
    e.year,
    e.size
  FROM entity AS e
  WHERE e.display_title IS NOT NULL
    AND instr(lower(e.display_title), lower(:keyword)) > 0
)
SELECT
  m.entity_id AS entity_id,
  m.display_title AS display_title,
  m.year AS year,
  m.size AS version_count,
  (
    SELECT COUNT(*)
    FROM entity_product AS ep
    WHERE ep.entity_id = m.entity_id
  ) AS product_count,
  (
    SELECT COUNT(*)
    FROM entity_product AS ep
    JOIN review AS r ON r.asin = ep.asin
    WHERE ep.entity_id = m.entity_id
  ) AS review_count
FROM matched AS m
ORDER BY review_count DESC, product_count DESC, m.entity_id ASC
LIMIT :limit;
