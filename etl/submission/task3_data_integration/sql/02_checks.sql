-- Run after MODE=postgres. These queries read only the new stage3 schema.
SELECT run_id,rule_version,input_count,last_batch FROM stage3.etl_run;
SELECT run_id,count(*) AS processed,count(DISTINCT asin) AS products
FROM stage3.product GROUP BY run_id;
SELECT run_id,content_class,count(*) FROM stage3.product GROUP BY run_id,content_class;
SELECT p.asin,p.content_class,p.class_reason,p.source_record,
       f.field_name,f.member_no,f.raw_value,f.normalized_value,f.field_location,f.quality_state
FROM stage3.product p JOIN stage3.field_value f USING(run_id,seq)
ORDER BY p.run_id,p.seq,f.field_name,f.member_no LIMIT 100;
SELECT p.asin,c.role,c.raw_name,c.normalized_name,c.quality_state
FROM stage3.product p JOIN stage3.credit c USING(run_id,seq) ORDER BY p.seq,c.credit_no LIMIT 30;
SELECT reason,count(*) FROM stage3.quality_issue GROUP BY reason ORDER BY count(*) DESC;
-- Deferred information: filter run_id when multiple versions exist.
SELECT f.run_id,f.task_code,f.field_name,count(DISTINCT f.seq)
FROM stage3.followup f GROUP BY f.run_id,f.task_code,f.field_name;
SELECT p.asin,p.content_class,f.task_code,f.field_name,f.reason,f.status,f.evidence_id
FROM stage3.followup f JOIN stage3.product p USING(run_id,seq)
ORDER BY f.run_id,p.seq,f.task_code,f.field_name LIMIT 100;
-- Must return zero rows: committed batch counts agree with checkpoint and products.
SELECT r.run_id FROM stage3.etl_run r
WHERE (SELECT count(*) FROM stage3.batch b WHERE b.run_id=r.run_id)<>r.last_batch
OR (SELECT coalesce(sum(input_rows),0) FROM stage3.batch b WHERE b.run_id=r.run_id)
 <> (SELECT count(*) FROM stage3.product p WHERE p.run_id=r.run_id);
