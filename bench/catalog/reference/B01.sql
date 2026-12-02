-- B01 年度电影数
-- 口径：entity.year 非空，按年统计实体数；仅 41,813 个实体有年份。
SELECT
  e.year AS year,
  COUNT(DISTINCT e.entity_id) AS entity_count
FROM entity AS e
WHERE e.year IS NOT NULL
  AND e.year BETWEEN :year_from AND :year_to
GROUP BY e.year
ORDER BY e.year;
