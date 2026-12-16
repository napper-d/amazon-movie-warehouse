PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS run(run_id TEXT PRIMARY KEY,signature TEXT NOT NULL,total INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS phase(name TEXT PRIMARY KEY,last_batch INTEGER NOT NULL DEFAULT 0,total_batches INTEGER NOT NULL,finalized INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS batch(phase TEXT,batch_no INTEGER,anchors INTEGER,pairs INTEGER,committed_at TEXT,PRIMARY KEY(phase,batch_no));
CREATE TABLE IF NOT EXISTS product(seq INTEGER PRIMARY KEY,asin TEXT UNIQUE NOT NULL,eligible INTEGER NOT NULL,movie_order INTEGER UNIQUE,title_key TEXT,title_rank INTEGER,director_block TEXT,payload TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS product_title ON product(eligible,title_rank,asin);
CREATE INDEX IF NOT EXISTS product_director ON product(eligible,director_block,asin);
CREATE TABLE IF NOT EXISTS credit(order_no INTEGER PRIMARY KEY,cid TEXT UNIQUE NOT NULL,asin TEXT NOT NULL REFERENCES product(asin),name_key TEXT,name_rank INTEGER,family TEXT,payload TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS credit_name ON credit(name_rank,cid);
CREATE INDEX IF NOT EXISTS credit_family ON credit(family,cid);
CREATE TABLE IF NOT EXISTS source_assertion(assertion_id TEXT PRIMARY KEY,asin TEXT NOT NULL REFERENCES product(asin),field_name TEXT,payload TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS assertion_product ON source_assertion(asin,field_name);
CREATE TABLE IF NOT EXISTS decision(kind TEXT,left_id TEXT,right_id TEXT,decision TEXT NOT NULL,reason TEXT NOT NULL,features TEXT NOT NULL,batch_no INTEGER NOT NULL,cluster_decision TEXT,cluster_reason TEXT,PRIMARY KEY(kind,left_id,right_id));
CREATE INDEX IF NOT EXISTS decision_state ON decision(kind,decision);
CREATE TABLE IF NOT EXISTS movie(movie_id TEXT PRIMARY KEY,representative_asin TEXT NOT NULL REFERENCES product(asin),human_verified INTEGER NOT NULL DEFAULT 0,display_title TEXT NOT NULL,identity_status TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS movie_group(asin TEXT PRIMARY KEY REFERENCES product(asin),work_key TEXT NOT NULL,movie_id TEXT REFERENCES movie(movie_id),status TEXT NOT NULL);
-- movie_group is the single-work comparison context. product_movie is the
-- authoritative many-to-many product/work relationship, including collections.
CREATE TABLE IF NOT EXISTS collection_product(asin TEXT PRIMARY KEY REFERENCES product(asin),status TEXT NOT NULL,reason TEXT NOT NULL,payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS collection_member(asin TEXT REFERENCES collection_product(asin),member_no INTEGER NOT NULL,raw_title TEXT NOT NULL,title TEXT NOT NULL,work_year INTEGER,movie_id TEXT NOT NULL REFERENCES movie(movie_id),basis TEXT NOT NULL,PRIMARY KEY(asin,member_no),UNIQUE(asin,movie_id));
CREATE TABLE IF NOT EXISTS product_movie(asin TEXT NOT NULL REFERENCES product(asin),movie_id TEXT NOT NULL REFERENCES movie(movie_id),relation_type TEXT NOT NULL CHECK(relation_type IN ('single_work','collection_member')),member_no INTEGER NOT NULL,status TEXT NOT NULL,basis TEXT NOT NULL,PRIMARY KEY(asin,movie_id),UNIQUE(asin,member_no));
CREATE INDEX IF NOT EXISTS product_movie_work ON product_movie(movie_id,asin);
CREATE TABLE IF NOT EXISTS person(person_id TEXT PRIMARY KEY,representative_credit TEXT NOT NULL REFERENCES credit(cid),human_verified INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS person_group(cid TEXT PRIMARY KEY REFERENCES credit(cid),person_id TEXT REFERENCES person(person_id),status TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS person_alias(credit_id TEXT PRIMARY KEY REFERENCES credit(cid),person_id TEXT NOT NULL REFERENCES person(person_id),raw_name TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS movie_person(movie_id TEXT REFERENCES movie(movie_id),person_id TEXT REFERENCES person(person_id),role TEXT,PRIMARY KEY(movie_id,person_id,role));
CREATE TABLE IF NOT EXISTS relationship_evidence(credit_id TEXT PRIMARY KEY REFERENCES credit(cid),movie_id TEXT REFERENCES movie(movie_id),person_id TEXT REFERENCES person(person_id),role TEXT);
CREATE VIEW IF NOT EXISTS effective_decision AS SELECT kind,left_id,right_id,coalesce(cluster_decision,decision) AS decision,coalesce(cluster_reason,reason) AS reason,features,batch_no FROM decision;
-- Exactly one outcome row per product, even when it contains multiple movies.
CREATE VIEW IF NOT EXISTS product_outcome AS SELECT p.asin,p.seq,CASE WHEN cp.asin IS NOT NULL THEN 'collection_'||cp.status WHEN p.eligible=0 THEN 'unresolved_enrichment_or_inapplicable' ELSE coalesce(g.status,'pending') END AS status,g.movie_id,(SELECT count(*) FROM product_movie pm WHERE pm.asin=p.asin) mapped_movie_count FROM product p LEFT JOIN movie_group g ON g.asin=p.asin LEFT JOIN collection_product cp ON cp.asin=p.asin;
-- Review and rating data stay at ASIN grain upstream. Collections are explicitly
-- excluded from a one-work review projection; never join all product_movie rows
-- directly to reviews and treat the resulting rows as independent evaluations.
CREATE VIEW IF NOT EXISTS review_movie_attribution AS SELECT pm.asin,pm.movie_id FROM product_movie pm WHERE pm.relation_type='single_work' AND NOT EXISTS(SELECT 1 FROM collection_product cp WHERE cp.asin=pm.asin);
