-- S03 正面评价占比
-- 口径：正面评价用 rating>=4 作为代理指标，数据没有 NLP 情感字段；
--       review_count 为实体全部评论数，positive_ratio = positive_count / review_count，保留 4 位；
--       至少 5 条评论才进入结果；genre_id 非空时只用 imdb 来源的类型；
--       年份为空或不在此范围的实体不参与。
WITH stats AS (
  SELECT
    ep.entity_id AS entity_id,
    COUNT(r.review_id) AS review_count,
    SUM(CASE WHEN r.rating >= 4 THEN 1 ELSE 0 END) AS positive_count
  FROM entity_product AS ep
  JOIN review AS r ON r.asin = ep.asin
  GROUP BY ep.entity_id
)
SELECT
  e.entity_id AS entity_id,
  e.display_title AS display_title,
  s.review_count AS review_count,
  s.positive_count AS positive_count,
  ROUND(s.positive_count * 1.0 / s.review_count, 4) AS positive_ratio
FROM stats AS s
JOIN entity AS e ON e.entity_id = s.entity_id
WHERE s.review_count >= 5
  AND e.year IS NOT NULL
  AND e.year BETWEEN :year_from AND :year_to
  AND (
    :genre_id IS NULL
    OR e.entity_id IN (
      SELECT eg.entity_id
      FROM entity_genre AS eg
      WHERE eg.genre_id = :genre_id
        AND eg.source = 'imdb'
    )
  )
ORDER BY positive_ratio DESC, review_count DESC, e.entity_id ASC
LIMIT :top_n;
