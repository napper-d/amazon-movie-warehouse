WITH matched_works AS (
    SELECT e.entity_id, e.year
    FROM relational_sample.dim_entity AS e
    WHERE e.year BETWEEN %(year_from)s AND %(year_to)s
      AND EXISTS (
          SELECT 1
          FROM relational_sample.bridge_entity_genre AS eg
          WHERE eg.entity_id = e.entity_id AND eg.genre_id = %(genre_id)s
            AND eg.source = 'imdb'
      )
),
yearly_works AS (
    SELECT year, COUNT(*) AS entity_count
    FROM matched_works
    GROUP BY year
),
yearly_reviews AS (
    SELECT w.year, COUNT(*) AS review_count,
           ROUND(AVG(r.rating), 3)::double precision AS avg_rating
    FROM matched_works AS w
    JOIN relational_sample.bridge_entity_product AS ep ON ep.entity_id = w.entity_id
    JOIN relational_sample.fact_review AS r ON r.asin = ep.asin
    GROUP BY w.year
)
SELECT
    w.year,
    w.entity_count,
    COALESCE(r.review_count, 0) AS review_count,
    r.avg_rating
FROM yearly_works AS w
LEFT JOIN yearly_reviews AS r ON r.year = w.year
ORDER BY w.year;
