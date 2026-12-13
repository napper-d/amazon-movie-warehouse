WITH classification_counts AS (
    SELECT v8_class, COUNT(*) AS product_count
    FROM relational_sample.dim_product
    GROUP BY v8_class
)
SELECT
    v8_class,
    product_count,
    ROUND(product_count::numeric / SUM(product_count) OVER (), 4)::double precision AS share
FROM classification_counts
ORDER BY product_count DESC, v8_class COLLATE "C";
