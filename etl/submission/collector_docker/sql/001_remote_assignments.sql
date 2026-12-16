-- Run transactionally, once, using tools/remote_assignments.py.
ALTER TABLE crawl.crawl_queue DROP CONSTRAINT crawl_queue_crawl_status_check;
ALTER TABLE crawl.crawl_queue ADD CONSTRAINT crawl_queue_crawl_status_check
CHECK (crawl_status = ANY (ARRAY[
 'pending','fetching','success','http_404','http_error','timeout_error',
 'rate_limited','service_region_unavailable','robots_blocked','redirect_out',
 'manual_review','snapshot_found','no_snapshot','skipped',
 'error_recoverable','error_storage','error_dbwrite','retries_exhausted',
 'assigned_remote'
]::text[]));

CREATE TABLE crawl.remote_assignments (
 node_id text NOT NULL,
 assignment_id text NOT NULL,
 server_ip inet NOT NULL,
 ssh_user text NOT NULL,
 ssh_port integer NOT NULL CHECK (ssh_port BETWEEN 1 AND 65535),
 remote_directory text NOT NULL,
 item_count integer NOT NULL CHECK (item_count > 0),
 asins_sha256 text NOT NULL,
 payload jsonb NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now(),
 uploaded_at timestamptz,
 PRIMARY KEY (node_id,assignment_id)
);

CREATE TABLE crawl.remote_assignment_items (
 node_id text NOT NULL,
 assignment_id text NOT NULL,
 product_id text NOT NULL REFERENCES crawl.crawl_queue(product_id),
 ordinal integer NOT NULL CHECK (ordinal > 0),
 state text NOT NULL DEFAULT 'reserved' CHECK (state IN ('reserved','imported','released')),
 previous_notes text,
 changed_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY (node_id,assignment_id,product_id),
 UNIQUE (node_id,assignment_id,ordinal),
 FOREIGN KEY (node_id,assignment_id) REFERENCES crawl.remote_assignments(node_id,assignment_id)
);

CREATE UNIQUE INDEX remote_assignment_one_active_owner
 ON crawl.remote_assignment_items(product_id) WHERE state='reserved';

-- All-state ownership checks also need an index after an item is imported/released.
CREATE INDEX idx_remote_assignment_items_product
 ON crawl.remote_assignment_items(product_id);
