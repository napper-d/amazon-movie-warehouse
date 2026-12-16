-- Task 2：把 Task 1 全量去重 ASIN 装入 crawl.crawl_queue
-- 前提：task1 的 staging.review_raw 仍在库中（ nt execute task1 的 01_create_staging.sql）
-- 可重复执行（ON CONFLICT DO NOTHING）。

INSERT INTO crawl.crawl_queue (product_id, crawl_status)
SELECT product_id, 'pending'
FROM staging.review_raw
WHERE product_id IS NOT NULL AND btrim(product_id) <> ''
GROUP BY product_id
ON CONFLICT (product_id) DO NOTHING;

-- 必须等于 253,059
SELECT COUNT(*) AS queue_count FROM crawl.crawl_queue;
