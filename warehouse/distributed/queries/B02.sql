-- B02 年度评论量与均分（Spark SQL）
-- 口径：先 join product 过滤 v8_class='movie'；按 review_date 取年；avg(rating) 忽略空值。
-- 分布式要点：
--   review 按 review_year 分区，year_from/year_to 会触发分区裁剪；
--   过滤条件必须直接比较分区列 review_year：写成 YEAR(review_date) 是函数调用，
--   Catalyst 无法下推，实测扫描全部 182 个分区（见 optimization/FIXES.md）。
--   product 只有 25.3 万行，走广播 join（AQE 自动判定）。
SELECT
  YEAR(r.review_date) AS year,
  COUNT(*) AS review_count,
  ROUND(AVG(r.rating), 3) AS avg_rating
FROM movie_dw.review AS r
JOIN movie_dw.product AS p
  ON p.asin = r.asin
WHERE p.v8_class = 'movie'
  AND r.review_date IS NOT NULL
  AND r.review_year BETWEEN {year_from} AND {year_to}
GROUP BY YEAR(r.review_date)
ORDER BY year
