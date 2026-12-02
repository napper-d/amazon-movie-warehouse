-- B03 某年按月/季度评论量
-- 口径：先过滤 product.v8_class='movie'；month 输出 12 行，quarter 输出 4 行；
--       无评论期间补 0。
WITH RECURSIVE
  params AS (
    SELECT CAST(:year AS INTEGER) AS y, :granularity AS g
  ),
  months(m) AS (
    SELECT 1
    UNION ALL
    SELECT m + 1 FROM months WHERE m < 12
  ),
  periods AS (
    SELECT printf('%04d-%02d', p.y, m.m) AS period
    FROM params AS p, months AS m
    WHERE p.g = 'month'
    UNION ALL
    SELECT printf('%04d-Q%d', p.y, q.q) AS period
    FROM params AS p,
         (SELECT 1 AS q UNION ALL SELECT 2 UNION ALL SELECT 3 UNION ALL SELECT 4) AS q
    WHERE p.g = 'quarter'
  ),
  counts AS (
    SELECT
      CASE
        WHEN :granularity = 'month'
          THEN strftime('%Y-%m', r.review_date)
        ELSE printf(
          '%04d-Q%d',
          CAST(strftime('%Y', r.review_date) AS INTEGER),
          (CAST(strftime('%m', r.review_date) AS INTEGER) + 2) / 3
        )
      END AS period,
      COUNT(*) AS review_count
    FROM review AS r
    JOIN product AS p ON p.asin = r.asin
    WHERE p.v8_class = 'movie'
      AND r.review_date IS NOT NULL
      AND CAST(strftime('%Y', r.review_date) AS INTEGER) = :year
    GROUP BY period
  )
SELECT
  periods.period AS period,
  COALESCE(counts.review_count, 0) AS review_count
FROM periods
LEFT JOIN counts ON counts.period = periods.period
ORDER BY periods.period;
