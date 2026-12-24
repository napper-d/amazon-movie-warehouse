WITH counts AS (
 SELECT CASE WHEN %(granularity)s='month' THEN extract(month FROM r.review_date::date)
 ELSE extract(quarter FROM r.review_date::date) END AS n, count(*) AS reviews
 FROM {review} r JOIN {product} p ON r.asin=p.asin
 WHERE p.v8_class='movie' AND extract(year FROM r.review_date::date)=%(year)s GROUP BY 1
)
SELECT %(year)s::text || '-' || CASE WHEN %(granularity)s='month' THEN lpad(i::text,2,'0') ELSE 'Q'||i END AS period,
 coalesce(reviews,0) AS review_count
FROM generate_series(1,CASE WHEN %(granularity)s='month' THEN 12 ELSE 4 END) i
LEFT JOIN counts ON i=n ORDER BY i
