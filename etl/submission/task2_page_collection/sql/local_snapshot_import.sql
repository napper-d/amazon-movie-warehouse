-- Incremental migration. Keep reviews, queue, attempts, evidence and fields.
-- Execute inside a caller-managed transaction. crawl is the production schema;
-- the isolated acceptance runner substitutes its own schema in this file.
ALTER TABLE crawl.crawl_attempts
    ADD COLUMN IF NOT EXISTS attempt_kind text NOT NULL DEFAULT 'network',
    ADD COLUMN IF NOT EXISTS import_key text,
    ADD COLUMN IF NOT EXISTS import_metadata jsonb NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE crawl.crawl_attempts ALTER COLUMN requested_url DROP NOT NULL;

ALTER TABLE crawl.page_evidence
    ADD COLUMN IF NOT EXISTS page_kind text NOT NULL DEFAULT 'unknown',
    ADD COLUMN IF NOT EXISTS identity_check jsonb NOT NULL DEFAULT '{}'::jsonb,
    ADD COLUMN IF NOT EXISTS source_metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    ADD COLUMN IF NOT EXISTS storage_format text NOT NULL DEFAULT 'gzip',
    ADD COLUMN IF NOT EXISTS imported_at timestamptz;
ALTER TABLE crawl.page_evidence ALTER COLUMN url DROP NOT NULL;
ALTER TABLE crawl.page_evidence ALTER COLUMN fetched_at DROP NOT NULL;

-- Re-runnable; existing rows stay network/unknown and retain their old values.
ALTER TABLE crawl.crawl_attempts DROP CONSTRAINT IF EXISTS task2_attempt_kind_check;
ALTER TABLE crawl.crawl_attempts ADD CONSTRAINT task2_attempt_kind_check
    CHECK (attempt_kind IN ('network','local_import')
           AND (attempt_kind = 'local_import' OR requested_url IS NOT NULL)
           AND (import_key IS NULL OR attempt_kind = 'local_import'));
ALTER TABLE crawl.page_evidence DROP CONSTRAINT IF EXISTS task2_evidence_source_check;
ALTER TABLE crawl.page_evidence ADD CONSTRAINT task2_evidence_source_check
    CHECK ((fetched_by = 'local_snapshot' OR (url IS NOT NULL AND fetched_at IS NOT NULL))
           AND storage_format IN ('gzip','html'));

CREATE UNIQUE INDEX IF NOT EXISTS idx_local_import_key
    ON crawl.crawl_attempts (import_key) WHERE import_key IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS idx_local_evidence_attempt
    ON crawl.page_evidence (attempt_id) WHERE imported_at IS NOT NULL;

COMMENT ON COLUMN crawl.crawl_attempts.attempt_kind IS
    'network = legacy/network attempt; local_import never increments queue.attempt_count';
COMMENT ON COLUMN crawl.page_evidence.fetched_at IS
    'Actual source acquisition time; unknown local capture time is NULL, not import time';
COMMENT ON COLUMN crawl.page_evidence.imported_at IS
    'Local import time only; does not establish original capture time';
COMMENT ON COLUMN crawl.page_evidence.content_bytes IS
    'Stored file bytes; consult storage_format (legacy gzip or local html)';
