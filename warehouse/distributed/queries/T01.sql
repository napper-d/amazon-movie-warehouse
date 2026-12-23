WITH first_seen AS (
 SELECT ep.entity_id,min(cast(r.review_date AS date)) AS dt FROM movie_dw.entity_product ep JOIN movie_dw.review r ON ep.asin=r.asin GROUP BY ep.entity_id
)
SELECT CASE WHEN {granularity}='weekday' THEN weekday(dt)+1 WHEN {granularity}='quarter' THEN cast(ceil(month(dt)/3.0) AS int) ELSE month(dt) END AS period,
 count(*) AS entity_count FROM first_seen WHERE year(dt)={year} GROUP BY 1 ORDER BY period
