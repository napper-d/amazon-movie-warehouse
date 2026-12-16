-- Existing local databases: run outside a transaction, before applying imports.
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_remote_assignment_items_product
 ON crawl.remote_assignment_items(product_id);
