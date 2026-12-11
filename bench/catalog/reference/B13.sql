WITH total AS (
    SELECT COUNT(*) AS product_total FROM product
)
SELECT
    p.v8_class,
    COUNT(*) AS product_count,
    ROUND(COUNT(*) * 10000.0 / t.product_total) / 10000.0 AS share
FROM product AS p
CROSS JOIN total AS t
GROUP BY p.v8_class, t.product_total
ORDER BY product_count DESC, p.v8_class;
