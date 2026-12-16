-- Incremental classification history; never rewrites original attempts/evidence.
CREATE TABLE IF NOT EXISTS crawl.page_classification_reviews (
    review_id bigserial PRIMARY KEY,
    evidence_id bigint NOT NULL REFERENCES crawl.page_evidence(evidence_id),
    classifier_version text NOT NULL,
    input_sha256 bytea NOT NULL,
    outcome text NOT NULL,
    identity_check jsonb NOT NULL,
    original_classification jsonb NOT NULL,
    reviewed_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE(evidence_id,classifier_version)
);

CREATE OR REPLACE VIEW crawl.page_acquisition_current AS
SELECT q.product_id AS asin,a.requested_url AS original_url,a.final_url,
       coalesce(r.outcome,a.outcome,'pending') AS processing_status,a.http_status,q.attempt_count,
       e.fetched_at,e.storage_path AS snapshot_path,encode(e.content_sha256,'hex') AS content_sha256,
       a.attempt_id,e.evidence_id,a.outcome AS original_outcome,
       coalesce(r.classifier_version,a.resolver_version) AS classifier_version,
       r.review_id,q.crawl_status AS queue_status
FROM crawl.crawl_queue q
LEFT JOIN LATERAL (SELECT * FROM crawl.crawl_attempts a0 WHERE a0.product_id=q.product_id
                   ORDER BY a0.attempt_id DESC LIMIT 1) a ON true
LEFT JOIN LATERAL (SELECT * FROM crawl.page_evidence e0 WHERE e0.attempt_id=a.attempt_id
                   ORDER BY e0.evidence_id DESC LIMIT 1) e ON true
LEFT JOIN LATERAL (SELECT * FROM crawl.page_classification_reviews r0
                   WHERE r0.evidence_id=e.evidence_id AND r0.input_sha256=e.content_sha256
                   ORDER BY r0.review_id DESC LIMIT 1) r ON true;
