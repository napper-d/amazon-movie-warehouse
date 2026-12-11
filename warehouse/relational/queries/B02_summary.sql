SELECT
    year,
    review_count,
    ROUND(rating_sum / NULLIF(rated_count, 0), 3)::double precision AS avg_rating
FROM relational_full.movie_review_year
WHERE year BETWEEN %(year_from)s AND %(year_to)s
ORDER BY year;
