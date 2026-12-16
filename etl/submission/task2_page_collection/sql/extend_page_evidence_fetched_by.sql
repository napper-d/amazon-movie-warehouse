-- Task 2 增量：扩宽 page_evidence.fetched_by 允许值（对已建库执行）
-- 新增：commoncrawl_snapshot（Common Crawl WARC 快照）、local_snapshot（人工提供的本地快照文件）

ALTER TABLE crawl.page_evidence
    DROP CONSTRAINT IF EXISTS page_evidence_fetched_by_check;

ALTER TABLE crawl.page_evidence
    ADD CONSTRAINT page_evidence_fetched_by_check
    CHECK (fetched_by = ANY (ARRAY[
        'live','wayback_snapshot','commoncrawl_snapshot','local_snapshot','teacher_source'
    ]::text[]));

-- 核对
SELECT conname, pg_get_constraintdef(oid) AS definition
FROM pg_constraint
WHERE conrelid = 'crawl.page_evidence'::regclass
  AND conname LIKE '%fetched_by%';
