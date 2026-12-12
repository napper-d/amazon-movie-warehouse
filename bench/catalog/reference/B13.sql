-- B13 非电影数据量
-- 口径：对 product 全表按 v8_class 分组，不按 movie 过滤；
--       share 为该类商品数占全部商品的比例，保留 4 位小数。
SELECT
  p.v8_class AS v8_class,
  COUNT(*) AS product_count,
  ROUND(COUNT(*) * 1.0 / (SELECT COUNT(*) FROM product), 4) AS share
FROM product AS p
GROUP BY p.v8_class
ORDER BY product_count DESC, v8_class ASC;
