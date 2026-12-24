WITH counts AS (
 SELECT extract(isodow FROM r.review_date::date) AS n,count(*) AS reviews
 FROM {review} r JOIN {product} p ON p.asin=r.asin
 WHERE p.v8_class='movie' AND extract(year FROM r.review_date::date) BETWEEN %(year_from)s AND %(year_to)s GROUP BY 1
)
SELECT i AS weekday,coalesce(reviews,0) AS review_count
FROM generate_series(1,7) i LEFT JOIN counts ON i=n ORDER BY i
