-- SQLite only: output/review_clean1000_20261102/reviews.sqlite
SELECT rule,input_sha256,summary FROM demo_run;
SELECT count(*) AS raw_reviews FROM clean_review;
SELECT count(*) AS logical_reviews,sum(member_count) AS mapped_raw_reviews,
       sum(member_count-1) AS collapsed_rows FROM logical_review;
SELECT case_name,count(*) AS duplicate_pairs FROM duplicate_decision GROUP BY case_name;
SELECT logical_id,count(*) AS raw_members FROM review_mapping GROUP BY logical_id HAVING count(*)>1;
SELECT d.case_name,d.left_row,d.right_row,a.product_id,b.product_id,d.details
FROM duplicate_decision d JOIN clean_review a ON a.source_row_num=d.left_row
JOIN clean_review b ON b.source_row_num=d.right_row LIMIT 20;
PRAGMA foreign_key_check;
