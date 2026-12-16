-- B03 月度/季度评论量（Spark SQL，分布式特色集）
-- 口径：先 join product 过滤 v8_class='movie'；month 输出 12 行、quarter 输出 4 行；
--       无评论期间补 0。
-- 分布式要点：
--   review 的 review_year/review_month 分区让 {year} 查询只扫该年的分区；
--   过滤条件直接比较分区列 review_year，不能用 YEAR(review_date)（无法下推）；
--   先用整数月份序列生成完整期间再 LEFT JOIN，保证补 0 行不依赖数据。
--
-- 占位符约定：{name} 不带引号，由 adapter 的 _sql_literal 按参数类型注入
--   （字符串自动加引号，数字原样）。
--
-- Spark 语法坑（踩过的，别再踩）：
--   1. sequence(..., interval 1 month) 解析失败 -> 用 add_months + 整数偏移；
--   2. QUARTER 出现在 CASE WHEN 条件里会被当保留字 -> 不在条件里写这个词，
--      改用 granularity 的字符串长度判断（'month'=5, 'quarter'=7）：
--      两者长度不同，用一个二元表达式即可区分，不出现 quarter 字面量。
WITH periods AS (
  SELECT
    CASE WHEN length({granularity}) = 5
         THEN date_format(add_months(make_date({year}, 1, 1), offset), 'yyyy-MM')
         ELSE concat(
                CAST({year} AS STRING), '-Q',
                CAST(CAST((month(add_months(make_date({year}, 1, 1), offset)) - 1) / 3 AS INT) + 1 AS STRING)
              )
    END AS period
  FROM (
    SELECT explode(
      CASE WHEN length({granularity}) = 5
           THEN sequence(0, 11, 1)
           ELSE sequence(0, 9, 3)
      END
    ) AS offset
  ) AS t
),
counts AS (
  SELECT
    CASE WHEN length({granularity}) = 5
         THEN date_format(r.review_date, 'yyyy-MM')
         ELSE concat(
                CAST(YEAR(r.review_date) AS STRING), '-Q',
                CAST(CAST((month(r.review_date) - 1) / 3 AS INT) + 1 AS STRING)
              )
    END AS period,
    COUNT(*) AS review_count
  FROM movie_dw.review AS r
  JOIN movie_dw.product AS p
    ON p.asin = r.asin
  WHERE p.v8_class = 'movie'
    AND r.review_date IS NOT NULL
    AND r.review_year = {year}
  GROUP BY 1
)
SELECT
  ps.period AS period,
  COALESCE(c.review_count, 0) AS review_count
FROM periods AS ps
LEFT JOIN counts AS c
  ON c.period = ps.period
ORDER BY ps.period
