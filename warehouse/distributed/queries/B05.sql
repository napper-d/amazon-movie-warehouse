-- B05 片名检索与版本数（Spark SQL，跨语言片名查询扩展版 9169）
-- 口径：原英文标题按 title_term 做大小写不敏感的子串匹配；中文别名按
--       alias_key 精确匹配 title_lookup_9169.normalized_title；两路命中的
--       entity_id 合并去重。版本数取 entity.size；商品数与评论数经
--       entity_product 汇总。原输出列、排序与 limit 不变。
-- 参数：{title_term}、{alias_key} 由 adapter 调用共享 title_search 解析 {keyword}
--       得到；SQL 文件不直接接收原始 keyword。
-- 分布式要点：
--   entity → entity_product → review 三表关联，review 是 191 万行大表；
--   先聚合再 join，避免 entity 侧膨胀；禁止直接把别名行连接评论表。
WITH title_matched AS (
  SELECT entity_id
  FROM movie_dw.entity
  WHERE display_title IS NOT NULL
    AND instr(lower(display_title), lower({title_term})) > 0
),
alias_matched AS (
  SELECT entity_id
  FROM movie_dw.title_lookup_9169
  WHERE normalized_title = {alias_key}
),
matched AS (
  SELECT e.entity_id, e.display_title, e.year, e.size
  FROM movie_dw.entity AS e
  JOIN (
    SELECT entity_id FROM title_matched
    UNION
    SELECT entity_id FROM alias_matched
  ) AS matched_ids
    ON matched_ids.entity_id = e.entity_id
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
