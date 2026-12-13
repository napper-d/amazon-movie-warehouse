-- B05 片名检索与版本数（Spark SQL）
-- 口径：标题包含关键词，英文忽略大小写；版本数取 entity.size；
--       商品数与评论数经 entity_product 汇总。
-- 分布式要点：
--   entity → entity_product → review 三表关联，review 是 191 万行大表；
--   先聚合再 join，避免 entity 侧膨胀。
WITH matched AS (
  SELECT entity_id, display_title, year, size
  FROM movie_dw.entity
  WHERE display_title IS NOT NULL
    AND instr(lower(display_title), lower({keyword})) > 0
),
product_cnt AS (
  SELECT entity_id, COUNT(*) AS product_count
  FROM movie_dw.entity_product
  GROUP BY entity_id
),
review_cnt AS (
  SELECT ep.entity_id, COUNT(*) AS review_count
  FROM movie_dw.entity_product AS ep
  JOIN movie_dw.review AS r
    ON r.asin = ep.asin
  GROUP BY ep.entity_id
)
SELECT
  m.entity_id AS entity_id,
  m.display_title AS display_title,
  m.year AS year,
  m.size AS version_count,
  COALESCE(pc.product_count, 0) AS product_count,
  COALESCE(rc.review_count, 0) AS review_count
FROM matched AS m
LEFT JOIN product_cnt AS pc
  ON pc.entity_id = m.entity_id
LEFT JOIN review_cnt AS rc
  ON rc.entity_id = m.entity_id
ORDER BY review_count DESC, product_count DESC, m.entity_id ASC
LIMIT {limit}
