-- B01 年度电影数（Spark SQL）
-- 口径：entity.year 非空，按年 count distinct entity_id；仅 41,813 个实体有年份。
-- 分布式要点：entity 是 10.9 万行小表，全表扫描即可，无分区可用。
SELECT
  year,
  COUNT(DISTINCT entity_id) AS entity_count
FROM movie_dw.entity
WHERE year IS NOT NULL
  AND year BETWEEN {year_from} AND {year_to}
GROUP BY year
ORDER BY year
