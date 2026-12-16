-- Open the merge WORK_DIR/integration.sqlite, not enrichment.sqlite or PostgreSQL.
SELECT run_id,total FROM run;
SELECT * FROM phase;
SELECT phase,count(*) batches,sum(anchors) anchors,sum(pairs) pairs FROM batch GROUP BY phase;
SELECT kind,decision,count(*) pairs FROM effective_decision GROUP BY kind,decision;
SELECT status,count(*) products FROM product_outcome GROUP BY status;
SELECT count(*) products FROM product;
SELECT count(*) movies FROM movie;
SELECT count(*) persons FROM person;
SELECT count(*) source_credits FROM credit;
SELECT count(*) role_relationships FROM movie_person;
SELECT status,count(*) collections FROM collection_product GROUP BY status;
SELECT identity_status,count(*) movies FROM movie GROUP BY identity_status;
-- One ASIN can list multiple works; retain order and source-specific evidence.
SELECT pm.asin,pm.member_no,m.movie_id,m.display_title,m.identity_status,pm.status,pm.basis
FROM product_movie pm JOIN movie m ON m.movie_id=pm.movie_id
WHERE pm.relation_type='collection_member' ORDER BY pm.asin,pm.member_no;
SELECT asin,status,reason FROM collection_product WHERE status!='members_listed';
-- Product count is taken at product grain (NOT count(*) after a M:N join).
SELECT count(*) products,sum(mapped_movie_count) product_work_relations FROM product_outcome;
-- For future review/rating queries, join product-grain reviews only through
-- review_movie_attribution. It excludes every collection, resolved or not.
SELECT * FROM review_movie_attribution LIMIT 20;
-- Cross-edition mappings and source fields; human_verified=0 means rule assigned.
SELECT g.movie_id,p.asin,json_extract(p.payload,'$.raw_title') product_title,
       json_extract(p.payload,'$.year') work_year,json_extract(p.payload,'$.field_lineage') lineage
FROM product_movie g JOIN product p ON p.asin=g.asin
WHERE g.movie_id IN (SELECT movie_id FROM product_movie GROUP BY movie_id HAVING count(*)>1)
ORDER BY g.movie_id,p.asin LIMIT 40;
-- Each relationship keeps every source credit and its product/page evidence.
SELECT e.movie_id,e.person_id,e.role,c.cid,json_extract(c.payload,'$.name') raw_name,
       c.asin,json_extract(p.payload,'$.evidence_id') evidence_id,
       json_extract(p.payload,'$.field_lineage') field_lineage
FROM relationship_evidence e JOIN credit c ON c.cid=e.credit_id
JOIN product p ON p.asin=c.asin LIMIT 40;
SELECT a.assertion_id,a.asin,a.field_name,json_extract(a.payload,'$.normalized_value') value,
       json_extract(a.payload,'$.source') source,json_extract(a.payload,'$.parent_sources') parent_sources
FROM source_assertion a LIMIT 20;
PRAGMA foreign_key_check;
