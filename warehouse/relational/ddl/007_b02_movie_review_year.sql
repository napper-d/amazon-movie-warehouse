CREATE TABLE IF NOT EXISTS relational_full.movie_review_year (
    year INTEGER PRIMARY KEY,
    review_count BIGINT NOT NULL,
    rated_count BIGINT NOT NULL,
    rating_sum NUMERIC
);

-- 与全量装载保持相同的锁顺序，查询仍可读取上一次已提交的汇总。
LOCK TABLE relational_full.product, relational_full.review IN ACCESS SHARE MODE;
LOCK TABLE relational_full.movie_review_year IN SHARE ROW EXCLUSIVE MODE;

DELETE FROM relational_full.movie_review_year;

INSERT INTO relational_full.movie_review_year (year, review_count, rated_count, rating_sum)
SELECT
    EXTRACT(YEAR FROM r.review_date::date)::integer AS year,
    COUNT(*) AS review_count,
    COUNT(r.rating) AS rated_count,
    SUM(r.rating::numeric) AS rating_sum
FROM relational_full.review AS r
JOIN relational_full.product AS p ON p.asin = r.asin
WHERE p.v8_class = 'movie' AND r.review_date IS NOT NULL
GROUP BY year;

ANALYZE relational_full.movie_review_year;
