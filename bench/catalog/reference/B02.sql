-- B02 年度评论量与均分
-- 口径：先过滤 product.v8_class='movie'，按 review.review_date 取年；
--       avg(rating) 忽略空值。
SELECT
  CAST(strftime('%Y', r.review_date) AS INTEGER) AS year,
  COUNT(*) AS review_count,
  ROUND(AVG(r.rating), 3) AS avg_rating
FROM review AS r
JOIN product AS p ON p.asin = r.asin
WHERE p.v8_class = 'movie'
  AND r.review_date IS NOT NULL
  AND CAST(strftime('%Y', r.review_date) AS INTEGER)
      BETWEEN :year_from AND :year_to
GROUP BY year
ORDER BY year;
