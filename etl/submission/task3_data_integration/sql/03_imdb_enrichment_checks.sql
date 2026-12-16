-- SQLite queries: open WORK_DIR/enrichment.sqlite, NOT PostgreSQL.
SELECT run_id,total,last_batch FROM etl_run;
SELECT count(*) AS batches,sum(input_rows) AS input_rows,sum(matched) AS matched,
       sum(assertion_count) AS assertions,sum(match_seconds) AS match_seconds FROM batch;
SELECT status,count(*) FROM result GROUP BY status;
SELECT field_name,count(*) FROM assertion GROUP BY field_name;
SELECT r.seq,r.asin,r.tconst,a.field_name,
       json_extract(a.payload,'$.normalized_value') AS value,
       json_extract(a.payload,'$.source.file') AS source_file,
       json_extract(a.payload,'$.source.line') AS source_line
FROM result r JOIN assertion a ON a.run_id=r.run_id AND a.seq=r.seq LIMIT 20;
PRAGMA foreign_key_check;
