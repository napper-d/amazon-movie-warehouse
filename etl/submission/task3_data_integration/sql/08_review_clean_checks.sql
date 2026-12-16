-- SQLite: output/review_clean_v2_full/reviews.sqlite. Never run against PostgreSQL.
-- O(1) checkpoint: suitable for progress queries.
SELECT total,processed,mapped,logical_count,changed,quality_rows,batch_no,stage,complete FROM run;
SELECT * FROM runtime_revision ORDER BY id;
SELECT * FROM storage_baseline;
-- Final checks below scan disk indexes/tables; do not run each batch or refresh.
SELECT count(*) AS raw_reviews FROM review;
SELECT count(*) AS logical_reviews,sum(size) AS all_source_members FROM component WHERE parent=source_row_num;
SELECT count(*) AS mapping_rows FROM review_mapping;
SELECT case_name,count(*) AS forest_evidence_edges FROM duplicate_evidence GROUP BY case_name;
SELECT left_row,right_row,case_name,batch_no FROM duplicate_evidence LIMIT 20;
SELECT * FROM source_logical_mapping LIMIT 20;
SELECT * FROM logical_review WHERE member_count>1 LIMIT 20;
PRAGMA foreign_key_check;
PRAGMA page_count;
PRAGMA page_size;
PRAGMA freelist_count;
