CREATE SCHEMA IF NOT EXISTS staging;

DROP TABLE IF EXISTS staging.reviewer_stage;
DROP TABLE IF EXISTS staging.review_raw;

CREATE TABLE staging.review_raw (
    source_row_num BIGINT PRIMARY KEY,
    product_id VARCHAR(32),
    reviewer_id VARCHAR(64),
    profile_name TEXT,
    helpfulness_raw VARCHAR(32),
    helpfulness_numerator INTEGER,
    helpfulness_denominator INTEGER,
    review_score NUMERIC(2, 1),
    review_time_epoch BIGINT,
    review_summary TEXT,
    review_text TEXT,
    record_status VARCHAR(16) NOT NULL DEFAULT 'VALID',
    error_message TEXT,
    source_file TEXT NOT NULL DEFAULT 'movies.txt.gz',
    ingested_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX idx_review_raw_product_id
    ON staging.review_raw (product_id);

CREATE INDEX idx_review_raw_reviewer_id
    ON staging.review_raw (reviewer_id);

CREATE INDEX idx_review_raw_review_time
    ON staging.review_raw (review_time_epoch);

-- This table is populated after the full review load.
CREATE TABLE staging.reviewer_stage (
    reviewer_id VARCHAR(64) PRIMARY KEY,
    profile_name TEXT,
    review_count BIGINT NOT NULL DEFAULT 0,
    first_review_time_epoch BIGINT,
    last_review_time_epoch BIGINT
);
