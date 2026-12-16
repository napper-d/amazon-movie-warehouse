-- Run each statement outside a transaction (CREATE INDEX CONCURRENTLY).
-- Supports the latest-attempt/evidence LATERAL lookups in page_acquisition_current.
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_page_evidence_attempt_latest
    ON crawl.page_evidence (attempt_id, evidence_id DESC);
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_crawl_attempts_product_latest
    ON crawl.crawl_attempts (product_id, attempt_id DESC);
