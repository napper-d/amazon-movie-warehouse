WITH movie_reviews AS (
    SELECT EXTRACT(YEAR FROM r.review_date::date)::integer AS year, r.rating::numeric AS rating
    FROM {review} AS r
    JOIN {product} AS p ON p.asin = r.asin
    WHERE p.v8_class = 'movie'
)
SELECT
    year,
    COUNT(*) AS review_count,
    ROUND(AVG(rating), 3)::double precision AS avg_rating
FROM movie_reviews
WHERE year BETWEEN %(year_from)s AND %(year_to)s
GROUP BY year
ORDER BY year;
