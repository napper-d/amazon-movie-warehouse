-- Only new stage3 schema; existing crawl/staging data is read-only input.
CREATE SCHEMA IF NOT EXISTS stage3;
CREATE TABLE IF NOT EXISTS stage3.etl_run (
    run_id TEXT PRIMARY KEY, manifest_hash TEXT NOT NULL, rule_version TEXT NOT NULL,
    input_count BIGINT NOT NULL, last_batch INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS stage3.product (
    run_id TEXT NOT NULL REFERENCES stage3.etl_run(run_id), seq BIGINT NOT NULL,
    batch_no INTEGER NOT NULL, asin TEXT NOT NULL, evidence_id BIGINT,
    capture_status TEXT NOT NULL, raw_title TEXT, normalized_title TEXT,
    content_class TEXT NOT NULL CHECK(content_class IN
      ('movie','non_movie','collection','series','concert_or_other','uncertain','not_applicable')),
    class_reason TEXT NOT NULL, quality_state TEXT NOT NULL,
    source_record JSONB NOT NULL, rule_version TEXT NOT NULL,
    page_status TEXT NOT NULL DEFAULT 'valid_product',
    PRIMARY KEY(run_id,seq), UNIQUE(run_id,asin)
);
CREATE TABLE IF NOT EXISTS stage3.field_value (
    run_id TEXT NOT NULL, seq BIGINT NOT NULL, field_name TEXT NOT NULL,
    member_no INTEGER NOT NULL, raw_value JSONB, normalized_value JSONB,
    field_location TEXT NOT NULL, quality_state TEXT NOT NULL,
    evidence_id BIGINT, rule_version TEXT NOT NULL,
    PRIMARY KEY(run_id,seq,field_name,member_no),
    FOREIGN KEY(run_id,seq) REFERENCES stage3.product(run_id,seq)
);
CREATE TABLE IF NOT EXISTS stage3.credit (
    run_id TEXT NOT NULL, seq BIGINT NOT NULL, credit_no INTEGER NOT NULL,
    role TEXT NOT NULL, raw_name TEXT NOT NULL, normalized_name TEXT NOT NULL,
    field_location TEXT NOT NULL, quality_state TEXT NOT NULL,
    PRIMARY KEY(run_id,seq,credit_no),
    FOREIGN KEY(run_id,seq) REFERENCES stage3.product(run_id,seq)
);
CREATE TABLE IF NOT EXISTS stage3.quality_issue (
    run_id TEXT NOT NULL, seq BIGINT NOT NULL, issue_no INTEGER NOT NULL,
    reason TEXT NOT NULL, recorded_at TEXT NOT NULL,
    PRIMARY KEY(run_id,seq,issue_no),
    FOREIGN KEY(run_id,seq) REFERENCES stage3.product(run_id,seq)
);
CREATE TABLE IF NOT EXISTS stage3.batch (
    run_id TEXT NOT NULL REFERENCES stage3.etl_run(run_id), batch_no INTEGER NOT NULL,
    input_rows INTEGER NOT NULL, class_counts JSONB NOT NULL, committed_at TEXT NOT NULL,
    PRIMARY KEY(run_id,batch_no)
);
-- Deferred work is separate from content class and page availability.
CREATE TABLE IF NOT EXISTS stage3.followup (
    run_id TEXT NOT NULL, seq BIGINT NOT NULL, task_code TEXT NOT NULL,
    field_name TEXT NOT NULL, reason TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'deferred',
    evidence_id BIGINT,
    PRIMARY KEY(run_id,seq,task_code,field_name),
    FOREIGN KEY(run_id,seq) REFERENCES stage3.product(run_id,seq)
);
CREATE INDEX IF NOT EXISTS stage3_followup_task ON stage3.followup(run_id,task_code,status);
CREATE INDEX IF NOT EXISTS stage3_product_class ON stage3.product(run_id,content_class);
CREATE INDEX IF NOT EXISTS stage3_product_asin ON stage3.product(asin);
