PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS run(id INTEGER PRIMARY KEY CHECK(id=1),signature TEXT NOT NULL,total INTEGER NOT NULL,processed INTEGER NOT NULL DEFAULT 0,last_source INTEGER NOT NULL DEFAULT 0,batch_no INTEGER NOT NULL DEFAULT 0,stage TEXT NOT NULL DEFAULT 'clean',map_last INTEGER NOT NULL DEFAULT 0,mapped INTEGER NOT NULL DEFAULT 0,logical_count INTEGER NOT NULL DEFAULT 0,changed INTEGER NOT NULL DEFAULT 0,quality_rows INTEGER NOT NULL DEFAULT 0,complete INTEGER NOT NULL DEFAULT 0);
-- Lossless zlib JSON of all selected source fields; cleaned strings only when changed.
CREATE TABLE IF NOT EXISTS review(source_row_num INTEGER PRIMARY KEY,asin TEXT NOT NULL,raw_z BLOB NOT NULL,clean_z BLOB,quality TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS review_asin ON review(asin);
CREATE TABLE IF NOT EXISTS component(source_row_num INTEGER PRIMARY KEY REFERENCES review(source_row_num),parent INTEGER NOT NULL,size INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS root_only ON component(source_row_num) WHERE parent=source_row_num;
CREATE TABLE IF NOT EXISTS key_bucket(kind TEXT,digest BLOB,variant INTEGER,representative INTEGER NOT NULL REFERENCES review(source_row_num),PRIMARY KEY(kind,digest,variant)) WITHOUT ROWID;
-- A spanning forest, not all O(k^2) pairs. One edge for each successful component union.
CREATE TABLE IF NOT EXISTS duplicate_evidence(left_row INTEGER NOT NULL REFERENCES review(source_row_num),right_row INTEGER NOT NULL REFERENCES review(source_row_num),case_name TEXT NOT NULL,batch_no INTEGER NOT NULL,PRIMARY KEY(left_row,right_row,case_name)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS review_mapping(source_row_num INTEGER PRIMARY KEY REFERENCES review(source_row_num),representative_row INTEGER NOT NULL REFERENCES review(source_row_num));
CREATE TABLE IF NOT EXISTS batch(batch_no INTEGER PRIMARY KEY,stage TEXT NOT NULL,first_source INTEGER,last_source INTEGER,input_rows INTEGER,changed INTEGER,quality_rows INTEGER,unions INTEGER,data_sha256 TEXT NOT NULL,committed_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS storage_baseline(id INTEGER PRIMARY KEY CHECK(id=1),bytes INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS runtime_revision(id INTEGER PRIMARY KEY,created_at TEXT NOT NULL,limits TEXT NOT NULL);
CREATE VIEW IF NOT EXISTS logical_review AS SELECT 'lr:'||source_row_num AS logical_id,source_row_num AS representative_row,size AS member_count FROM component WHERE parent=source_row_num;
CREATE VIEW IF NOT EXISTS source_logical_mapping AS SELECT m.source_row_num,'lr:'||m.representative_row AS logical_id,r.asin FROM review_mapping m JOIN review r USING(source_row_num);
-- Which product pages a logical review appears on. Product/work attribution is
-- joined from the entity-merge database at query time, not frozen here.
CREATE VIEW IF NOT EXISTS logical_review_product AS SELECT DISTINCT 'lr:'||m.representative_row AS logical_id,r.asin FROM review_mapping m JOIN review r USING(source_row_num);
