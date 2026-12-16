-- B04 周几评论量（Spark SQL，分布式特色集）
-- 口径：先 join product 过滤 v8_class='movie'；固定 7 行；周一=1，周日=7；无评论补 0。
-- 分布式要点：
--   year_from/year_to 直接比较分区列 review_year 触发裁剪；
--   默认 1900–2030 覆盖全部年份时仍扫全部分区，可作为分区裁剪的对照组。
--   Spark 的 dayofweek() 周日=1、周一=2…周六=7，需要映射到周一=1。
WITH weekdays AS (
  SELECT explode(sequence(1, 7)) AS weekday
),
counts AS (
  SELECT
    ((dayofweek(r.review_date) + 5) % 7) + 1 AS weekday,
    COUNT(*) AS review_count
  FROM movie_dw.review AS r
  JOIN movie_dw.product AS p
    ON p.asin = r.asin
  WHERE p.v8_class = 'movie'
    AND r.review_date IS NOT NULL
    AND r.review_year BETWEEN {year_from} AND {year_to}
  GROUP BY 1
)
SELECT
  w.weekday AS weekday,
  COALESCE(c.review_count, 0) AS review_count
FROM weekdays AS w
LEFT JOIN counts AS c
  ON c.weekday = w.weekday
ORDER BY w.weekday
