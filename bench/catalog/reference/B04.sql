-- B04 周几评论量
-- 口径：先过滤 product.v8_class='movie'；固定 7 行；周一=1，周日=7；
--       无评论补 0。
WITH RECURSIVE
  weekdays(weekday) AS (
    SELECT 1
    UNION ALL
    SELECT weekday + 1 FROM weekdays WHERE weekday < 7
  ),
  counts AS (
    SELECT
      ((CAST(strftime('%w', r.review_date) AS INTEGER) + 6) % 7) + 1 AS weekday,
      COUNT(*) AS review_count
    FROM review AS r
    JOIN product AS p ON p.asin = r.asin
    WHERE p.v8_class = 'movie'
      AND r.review_date IS NOT NULL
      AND CAST(strftime('%Y', r.review_date) AS INTEGER)
          BETWEEN :year_from AND :year_to
    GROUP BY weekday
  )
SELECT
  w.weekday AS weekday,
  COALESCE(c.review_count, 0) AS review_count
FROM weekdays AS w
LEFT JOIN counts AS c ON c.weekday = w.weekday
ORDER BY w.weekday;
