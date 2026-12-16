-- Task 2：采集状态与证据表（见 task2_page_collection/Task2_操作指引.md 第 3.3 节）
-- 允重复执行（IF NOT EXISTS）。

CREATE SCHEMA IF NOT EXISTS crawl;

-- 采集清单与状态表：每个 ASIN 一行，全量 253,059 行
CREATE TABLE IF NOT EXISTS crawl.crawl_queue (
    product_id        text        PRIMARY KEY,
    crawl_status      text        NOT NULL DEFAULT 'pending'
        CHECK (crawl_status = ANY (ARRAY[
            'pending','fetching','success','http_404','http_error','timeout_error',
            'rate_limited','service_region_unavailable','robots_blocked','redirect_out',
            'manual_review','snapshot_found','no_snapshot','skipped',
            'error_recoverable','error_storage','error_dbwrite','retries_exhausted'
        ]::text[])),
    attempt_count     integer     NOT NULL DEFAULT 0,
    next_retry_after  timestamptz,
    last_error        text,
    first_seen_at     timestamptz NOT NULL DEFAULT now(),
    last_state_at     timestamptz NOT NULL DEFAULT now(),
    last_attempt_at   timestamptz,
    source_route      text        NOT NULL DEFAULT 'route_a_live'
        CHECK (source_route = ANY (ARRAY['route_a_live','route_b_wayback','route_c_teacher']::text[])),
    notes             text
);

CREATE INDEX IF NOT EXISTS idx_crawl_queue_status ON crawl.crawl_queue (crawl_status);

-- 每次抓取尝试一行（可多次尝试，不覆盖历史）
CREATE TABLE IF NOT EXISTS crawl.crawl_attempts (
    attempt_id       bigserial   PRIMARY KEY,
    product_id       text        NOT NULL REFERENCES crawl.crawl_queue (product_id),
    run_id           text        NOT NULL,
    attempt_seq      integer     NOT NULL,
    requested_url    text        NOT NULL,
    final_url        text,
    http_status      integer,
    resolver_version text        NOT NULL,
    started_at       timestamptz NOT NULL,
    finished_at      timestamptz,
    outcome          text        NOT NULL CHECK (outcome <> ''),
    error_message    text
);

CREATE INDEX IF NOT EXISTS idx_crawl_attempts_product
    ON crawl.crawl_attempts (product_id, attempt_seq);
CREATE INDEX IF NOT EXISTS idx_crawl_attempts_product_latest
    ON crawl.crawl_attempts (product_id, attempt_id DESC);

-- 页面证据指针（HTML 文件本体存 pages/raw/，DB 只存指针）
CREATE TABLE IF NOT EXISTS crawl.page_evidence (
    evidence_id     bigserial    PRIMARY KEY,
    product_id      text         NOT NULL REFERENCES crawl.crawl_queue (product_id),
    attempt_id      bigint       NOT NULL REFERENCES crawl.crawl_attempts (attempt_id),
    url             text         NOT NULL,
    final_url       text,
    fetched_at      timestamptz  NOT NULL,
    content_sha256  bytea        NOT NULL,
    storage_path    text         NOT NULL,
    content_bytes   bigint,      -- 落盘文件字节数（gzip 后）
    http_status     integer,
    content_type    varchar(128),
    snapshot_date   date,        -- 路线 B：快照对应的原始存档时间
    fetched_by      varchar(32)  NOT NULL DEFAULT 'live'
        CHECK (fetched_by = ANY (ARRAY['live','wayback_snapshot','commoncrawl_snapshot','local_snapshot','teacher_source']::text[])),
    notes           text
);

CREATE INDEX IF NOT EXISTS idx_page_evidence_product ON crawl.page_evidence (product_id);
CREATE INDEX IF NOT EXISTS idx_page_evidence_sha256 ON crawl.page_evidence (content_sha256);
CREATE INDEX IF NOT EXISTS idx_page_evidence_attempt_latest
    ON crawl.page_evidence (attempt_id, evidence_id DESC);

-- 页面字段断言（Task 3 及以后写，Task 2 只建表不填）
CREATE TABLE IF NOT EXISTS crawl.page_fields (
    field_id          bigserial     PRIMARY KEY,
    evidence_id       bigint        NOT NULL REFERENCES crawl.page_evidence (evidence_id),
    field_name        text          NOT NULL,
    raw_value         text,
    normalized_value  text,
    field_location    text          NOT NULL,
    parser_version    text          NOT NULL,
    parsed_at         timestamptz   NOT NULL DEFAULT now(),
    confidence        numeric(4,3),
    quality_flags     text
);

CREATE INDEX IF NOT EXISTS idx_page_fields_evidence
    ON crawl.page_fields (evidence_id, field_name);
