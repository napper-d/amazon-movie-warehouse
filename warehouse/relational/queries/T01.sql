WITH first_seen AS (
 SELECT ep.entity_id,min(cast(r.review_date AS date)) AS dt FROM {entity_product} ep JOIN {review} r ON ep.asin=r.asin GROUP BY ep.entity_id
)
SELECT CASE WHEN %(granularity)s='weekday' THEN extract(isodow FROM dt)::int WHEN %(granularity)s='quarter' THEN cast(ceil(extract(month FROM dt)::int/3.0) AS int) ELSE extract(month FROM dt)::int END AS period,
 count(*) AS entity_count FROM first_seen WHERE extract(year FROM dt)=%(year)s GROUP BY 1 ORDER BY period
