-- Run this script only after the full review load has completed.

TRUNCATE TABLE staging.reviewer_stage;

INSERT INTO staging.reviewer_stage (
    reviewer_id,
    profile_name,
    review_count,
    first_review_time_epoch,
    last_review_time_epoch
)
SELECT
    reviewer_id,
    MIN(profile_name) AS profile_name,
    COUNT(*) AS review_count,
    MIN(review_time_epoch) AS first_review_time_epoch,
    MAX(review_time_epoch) AS last_review_time_epoch
FROM staging.review_raw
WHERE reviewer_id IS NOT NULL
GROUP BY reviewer_id;

-- Task 1 acceptance counts.
SELECT
    COUNT(*) AS review_count,
    COUNT(DISTINCT product_id) AS product_count,
    COUNT(DISTINCT reviewer_id) AS user_count
FROM staging.review_raw;

-- Records that need investigation.
SELECT COUNT(*) AS missing_product_id_count
FROM staging.review_raw
WHERE product_id IS NULL OR product_id = '';

SELECT COUNT(*) AS missing_reviewer_id_count
FROM staging.review_raw
WHERE reviewer_id IS NULL OR reviewer_id = '';

SELECT COUNT(*) AS missing_review_time_count
FROM staging.review_raw
WHERE review_time_epoch IS NULL;

SELECT
    record_status,
    COUNT(*) AS record_count
FROM staging.review_raw
GROUP BY record_status;

SELECT
    source_row_num,
    product_id,
    reviewer_id,
    error_message
FROM staging.review_raw
WHERE record_status <> 'VALID'
ORDER BY source_row_num
LIMIT 100;
