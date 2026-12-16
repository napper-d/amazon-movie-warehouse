"""PostgreSQL 访问层：crawl.crawl_queue / crawl_attempts / page_evidence。

连接通过 psycopg_pool 复用（进程级单例）。所有函数显式传 dsn，
由调用方（spider / pipeline）用 build_dsn(settings) 构造。

状态机约定（crawl_queue.crawl_status）：
  pending -> fetching -> success / http_404 / service_region_unavailable /
            redirect_out(manual_review) / robots_blocked / retries_exhausted
  可重试失败（http_error / timeout_error / rate_limited / error_recoverable）
  停在原状态并设置 next_retry_after，由下一轮 fetch 批次重新取走。
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import uuid
from urllib.parse import quote_plus

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

UTC = dt.timezone.utc

# 声明为可重试的队列状态（claim 查询的 IN 列表来源）
_RETRYABLE_STATUSES = (
    "pending",
    "http_error",
    "timeout_error",
    "rate_limited",
    "error_recoverable",
)

# 终态：claim 不再取走
_FINAL_STATUSES = (
    "success",
    "http_404",
    "service_region_unavailable",
    "robots_blocked",
    "manual_review",
    "retries_exhausted",
    "snapshot_found",
    "no_snapshot",
    "skipped",
    "error_storage",
    "error_dbwrite",
)

# 指数退避：第 1/2/3/≥4 次失败后，下次允许尝试的等待分钟数
_BACKOFF_MINUTES = [10, 60, 240, 1440]

_POOL: ConnectionPool | None = None


def get_pool(dsn: str) -> ConnectionPool:
    global _POOL
    if _POOL is None:
        _POOL = ConnectionPool(dsn, min_size=1, max_size=2, name="hw1-crawl", open=True)
    return _POOL


def close_pool() -> None:
    global _POOL
    if _POOL is not None:
        _POOL.close()
    _POOL = None


def build_dsn(settings) -> str:
    """由 settings 组装连接串；两者都没配时返回空串，由调用方报错。"""
    dsn = (settings.get("HW1_DB_DSN") or "").strip()
    if dsn:
        return dsn
    user = (settings.get("HW1_DB_USER") or "").strip()
    dbname = (settings.get("HW1_DB_NAME") or "").strip()
    if not (user and dbname):
        return ""
    password = str(settings.get("HW1_DB_PASSWORD") or "")
    host = (settings.get("HW1_DB_HOST") or "localhost").strip()
    port = int(settings.get("HW1_DB_PORT") or 5432)
    return f"postgresql://{quote_plus(user)}:{quote_plus(password)}@{host}:{port}/{dbname}"


# ---------------------------------------------------------------------------
# crawl_queue：批次认领 / 状态更新
# ---------------------------------------------------------------------------
def claim_batch(
    dsn: str, limit: int, max_attempts: int, source_route: str = "route_a_live"
) -> list[tuple[str, int]]:
    """从队列取一批可尝试的 ASIN 并置为 fetching（FOR UPDATE SKIP LOCKED 防并发重拿）。

    返回 [(product_id, attempt_count)]，attempt_count 是本次尝试前的已尝试次数。
    source_route 记录本条证据的来源路线（route_a_live / route_b_wayback / route_c_teacher）。
    """
    with get_pool(dsn).connection() as conn:
        rows = conn.execute(
            """
            UPDATE crawl.crawl_queue q
               SET crawl_status = 'fetching',
                   source_route = %s,
                   last_state_at = now()
             WHERE product_id IN (
                   SELECT product_id
                     FROM crawl.crawl_queue
                    WHERE crawl_status = ANY(%s)
                      AND attempt_count < %s
                      AND (next_retry_after IS NULL OR next_retry_after <= now())
                    ORDER BY attempt_count ASC, first_seen_at ASC
                    LIMIT %s
                    FOR UPDATE SKIP LOCKED
                   )
            RETURNING product_id, attempt_count
            """,
            (source_route, list(_RETRYABLE_STATUSES), max_attempts, limit),
        ).fetchall()
    return [(r[0], int(r[1])) for r in rows]


def claim_specific(
    dsn: str,
    asins: list[str],
    max_attempts: int,
    source_route: str = "route_a_live",
) -> list[tuple[str, int]]:
    """按给定 ASIN 列表认领（文件模式 / 单页模式）。已终态或超上限的会被跳过。"""
    with get_pool(dsn).connection() as conn:
        rows = conn.execute(
            """
            UPDATE crawl.crawl_queue
               SET crawl_status = 'fetching',
                   source_route = %s,
                   last_state_at = now()
             WHERE product_id = ANY(%s)
               AND crawl_status = ANY(%s)
               AND attempt_count < %s
               AND (next_retry_after IS NULL OR next_retry_after <= now())
            RETURNING product_id, attempt_count
            """,
            (source_route, asins, list(_RETRYABLE_STATUSES), max_attempts),
        ).fetchall()
    return [(r[0], int(r[1])) for r in rows]


def resume_stale(dsn: str, older_than_minutes: int) -> list[str]:
    """把 fetching 状态超过指定时间无进展的 ASIN 放回 pending（断点续跑兜底）。"""
    with get_pool(dsn).connection() as conn:
        rows = conn.execute(
            """
            UPDATE crawl.crawl_queue
               SET crawl_status = 'pending',
                   last_state_at = now()
             WHERE crawl_status = 'fetching'
               AND last_state_at < now() - (%s * interval '1 minute')
            RETURNING product_id
            """,
            (older_than_minutes,),
        ).fetchall()
    return [r[0] for r in rows]


def finish_queue(
    dsn: str,
    product_id: str,
    *,
    status: str,
    error: str | None = None,
    next_retry: dt.datetime | None = None,
    clear_retry: bool = False,
    note: str | None = None,
) -> None:
    """单次尝试结束后的队列状态落地；attempt_count 视为"已完成尝试次数"，固定 +1。"""
    with get_pool(dsn).connection() as conn:
        conn.execute(
            """
            UPDATE crawl.crawl_queue
               SET crawl_status     = %s,
                   attempt_count    = attempt_count + 1,
                   next_retry_after = CASE
                       WHEN %s THEN NULL
                       ELSE COALESCE(%s, next_retry_after) END,
                   last_error       = COALESCE(%s, last_error),
                   notes            = COALESCE(%s, notes),
                   last_state_at    = now(),
                   last_attempt_at  = now()
             WHERE product_id = %s
            """,
            (status, clear_retry, next_retry, error, note, product_id),
        )


def next_retry_after(retry_index: int) -> dt.datetime:
    """按已完成失败次数给下次可尝试时间；超出档位取最后一档（≤24h）。"""
    idx = min(int(retry_index), len(_BACKOFF_MINUTES) - 1)
    return dt.datetime.now(UTC) + dt.timedelta(minutes=_BACKOFF_MINUTES[idx])


# ---------------------------------------------------------------------------
# crawl_attempts：一次尝试证据
# ---------------------------------------------------------------------------
def open_attempt(
    dsn: str,
    *,
    product_id: str,
    run_id: str,
    url: str,
    resolver_version: str,
    started_at: dt.datetime,
) -> int:
    """尝试开始（outcome 先记 running，关闭时覆盖为最终结果）。"""
    with get_pool(dsn).connection() as conn:
        seq = conn.execute(
            """
            SELECT COALESCE(MAX(attempt_seq), 0) + 1
              FROM crawl.crawl_attempts
             WHERE product_id = %s
            """,
            (product_id,),
        ).fetchone()[0]
        row = conn.execute(
            """
            INSERT INTO crawl.crawl_attempts
                   (product_id, run_id, attempt_seq, requested_url,
                    resolver_version, started_at, outcome)
            VALUES (%s, %s, %s, %s, %s, %s, 'running')
            RETURNING attempt_id
            """,
            (product_id, run_id, seq, url, resolver_version, started_at),
        ).fetchone()
    return int(row[0])


def close_attempt(
    dsn: str,
    attempt_id: int,
    *,
    http_status: int | None,
    outcome: str,
    final_url: str | None,
    finished_at: dt.datetime,
    error_message: str | None,
) -> None:
    with get_pool(dsn).connection() as conn:
        conn.execute(
            """
            UPDATE crawl.crawl_attempts
               SET http_status = %s,
                   outcome = %s,
                   final_url = %s,
                   finished_at = %s,
                   error_message = %s
             WHERE attempt_id = %s
            """,
            (http_status, outcome, final_url, finished_at, error_message, attempt_id),
        )


# ---------------------------------------------------------------------------
# page_evidence：内容级去重与证据指针
# ---------------------------------------------------------------------------
def evidence_exists(dsn: str, content_sha256: bytes) -> bool:
    with get_pool(dsn).connection() as conn:
        row = conn.execute(
            "SELECT 1 FROM crawl.page_evidence WHERE content_sha256 = %s LIMIT 1",
            (content_sha256,),
        ).fetchone()
    return row is not None


def insert_evidence(
    dsn: str,
    *,
    product_id: str,
    attempt_id: int,
    url: str,
    final_url: str | None,
    fetched_at: dt.datetime,
    content_sha256: bytes,
    storage_path: str,
    content_bytes: int | None,
    http_status: int | None,
    content_type: str | None,
    snapshot_date: dt.date | None,
    fetched_by: str,
) -> int:
    with get_pool(dsn).connection() as conn:
        row = conn.execute(
            """
            INSERT INTO crawl.page_evidence
                   (product_id, attempt_id, url, final_url, fetched_at,
                    content_sha256, storage_path, content_bytes,
                    http_status, content_type, snapshot_date, fetched_by)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING evidence_id
            """,
            (
                product_id,
                attempt_id,
                url,
                final_url,
                fetched_at,
                content_sha256,
                storage_path,
                content_bytes,
                http_status,
                content_type,
                snapshot_date,
                fetched_by,
            ),
        ).fetchone()
    return int(row[0])


def register_local_import(conn, *, product_id, metadata, storage_path, body_sha256,
                          stored_bytes, storage_format, inspection, schema="crawl"):
    """Atomic local import, evidence and queue update; no network attempt increment.

    Caller owns the connection transaction. Queue row lock also serializes duplicate
    imports and prevents races with another owner claiming the same product.
    """
    q = sql.Identifier(schema, "crawl_queue")
    a = sql.Identifier(schema, "crawl_attempts")
    e = sql.Identifier(schema, "page_evidence")
    row = conn.execute(sql.SQL("SELECT crawl_status FROM {} WHERE product_id=%s FOR UPDATE").format(q),
                       (product_id,)).fetchone()
    if row is None:
        raise ValueError("product_not_in_existing_queue")
    if row[0] == "fetching":
        raise ValueError("product_owned_by_active_fetch")
    import_key = None
    if body_sha256 is not None and inspection["outcome"] == "success":
        identity = [product_id, "local_snapshot", metadata.get("source_record_id"), body_sha256.hex()]
        import_key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
        existing = conn.execute(sql.SQL(
            "SELECT a.attempt_id,a.outcome,e.evidence_id FROM {} a LEFT JOIN {} e USING(attempt_id) "
            "WHERE a.import_key=%s").format(a, e), (import_key,)).fetchone()
        if existing:
            return {"attempt_id": existing[0], "outcome": existing[1],
                    "evidence_id": existing[2], "reused": True}
    now = dt.datetime.now(UTC)
    seq = conn.execute(sql.SQL("SELECT COALESCE(max(attempt_seq),0)+1 FROM {} WHERE product_id=%s").format(a),
                       (product_id,)).fetchone()[0]
    attempt_id = conn.execute(sql.SQL(
        "INSERT INTO {} (product_id,run_id,attempt_seq,requested_url,final_url,http_status,"
        "resolver_version,started_at,finished_at,outcome,error_message,attempt_kind,import_key,import_metadata) "
        "VALUES (%s,%s,%s,%s,%s,%s,'local-import-v1',%s,%s,%s,%s,'local_import',%s,%s) RETURNING attempt_id"
    ).format(a), (product_id, "local_" + uuid.uuid4().hex, seq, metadata.get("requested_url"),
                  metadata.get("final_response_url"), metadata.get("http_status"), now, now,
                  inspection["outcome"], None if inspection["outcome"] == "success" else inspection["reason"],
                  import_key, Jsonb(metadata))).fetchone()[0]
    evidence_id = None
    if body_sha256 is not None:
        evidence_id = conn.execute(sql.SQL(
            "INSERT INTO {} (product_id,attempt_id,url,final_url,fetched_at,content_sha256,storage_path,"
            "content_bytes,http_status,content_type,fetched_by,page_kind,identity_check,source_metadata,"
            "storage_format,imported_at,snapshot_date) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,'text/html','local_snapshot',%s,%s,%s,%s,%s,%s) "
            "RETURNING evidence_id"
        ).format(e), (product_id, attempt_id, metadata.get("requested_url"), metadata.get("final_response_url"),
                      metadata.get("original_fetched_at"), body_sha256, str(storage_path), stored_bytes,
                      metadata.get("http_status"), inspection["page_kind"], Jsonb(inspection), Jsonb(metadata),
                      storage_format, now, metadata.get("source_snapshot_date"))).fetchone()[0]
    # Preserve existing success and terminal/history states. Only pending or local
    # review/storage failures are eligible for this import's state transition.
    if row[0] in ("pending", "manual_review", "error_storage", "no_snapshot"):
        conn.execute(sql.SQL(
            "UPDATE {} SET crawl_status=%s,last_state_at=%s,"
            "last_error=%s,notes=%s WHERE product_id=%s"
        ).format(q), (inspection["queue_status"], now,
                      None if inspection["outcome"] == "success" else inspection["reason"],
                      "local_snapshot import; network attempt_count unchanged", product_id))
    return {"attempt_id": attempt_id, "evidence_id": evidence_id,
            "outcome": inspection["outcome"], "reused": False}


def begin_live_pilot(conn, *, asin, run_id, url, metadata, schema="crawl"):
    """One explicitly selected pending product. No global claim/stale recovery."""
    q, a = (sql.Identifier(schema, table) for table in ("crawl_queue", "crawl_attempts"))
    row = conn.execute(sql.SQL("SELECT crawl_status,row_to_json(t) FROM {} t WHERE product_id=%s FOR UPDATE").format(q), (asin,)).fetchone()
    if row is None:
        return None
    reviewed = metadata.get("reviewed_retry_of_attempt", 0)
    if row[0] != "pending":
        latest = conn.execute(sql.SQL("SELECT attempt_id,outcome,import_metadata,error_message,http_status FROM {} WHERE product_id=%s ORDER BY attempt_id DESC LIMIT 1").format(a), (asin,)).fetchone()
        network_preflight = (row[0] == "manual_review" and latest and latest[1] == "robots_unavailable"
                             and not latest[2].get("product_request_dispatched"))
        local_interaction = (row[0] == "http_error" and latest and latest[3] == "NoSuchElementException")
        transient_retry = (latest and row[0] in ("timeout_error", "http_error")
                           and latest[1] in ("timeout", "network_error"))
        transient_http = (latest and row[0] == "manual_review" and latest[1] == "page_error"
                          and latest[4] in (408, 500, 502, 503, 504))
        reviewed_storage = (latest and row[0] == "error_storage" and latest[1] == "error_storage"
                            and metadata.get("storage_repair_reviewed") is True)
        reviewed_restriction = (row[0] == "manual_review" and latest and latest[1] == "restricted_access")
        if (not reviewed_restriction and not network_preflight and not local_interaction and not transient_retry and not transient_http and not reviewed_storage) or not reviewed or not latest or latest[0] != reviewed:
            return None
    metadata = {**metadata, "previous_queue": row[1]}
    seq = conn.execute(sql.SQL("SELECT COALESCE(max(attempt_seq),0)+1 FROM {} WHERE product_id=%s").format(a), (asin,)).fetchone()[0]
    now = dt.datetime.now(UTC)
    resolver = ("selenium-pilot-v1" if metadata.get("request_config", {}).get("HW1_SELENIUM_ENABLED")
                else "live-pilot-v1")
    if metadata.get("request_config", {}).get("HW1_CONTINUE_ONCE"):
        resolver = "continue-button-v1"
    if metadata.get("request_config", {}).get("HW1_BROWSER_PAGE_LOAD_STRATEGY") == "eager":
        resolver = "main-document-v2"
    if metadata.get("request_config", {}).get("HW1_ATOMIC_WRITE_VERSION") == "bounded-replace-v1":
        resolver = "storage-repair-v3"
    if metadata.get("request_config", {}).get("HW1_IDENTITY_VERSION") == "prime-video-v4":
        resolver = "prime-video-v4"
    if metadata.get('request_config', {}).get('HW1_PAGE_CONDITION_VERSION') == 'page-conditions-v1':
        resolver = 'page-conditions-v1'
    attempt_id = conn.execute(sql.SQL(
        "INSERT INTO {} (product_id,run_id,attempt_seq,requested_url,resolver_version,started_at,outcome,attempt_kind,import_metadata) "
        "VALUES (%s,%s,%s,%s,%s,%s,'running','network',%s) RETURNING attempt_id"
    ).format(a), (asin, run_id, seq, url, resolver, now, Jsonb(metadata))).fetchone()[0]
    conn.execute(sql.SQL("UPDATE {} SET crawl_status='fetching',source_route='route_a_live',last_state_at=%s WHERE product_id=%s").format(q), (now, asin))
    return attempt_id


def mark_pilot_dispatch(conn, attempt_id, *, schema="crawl"):
    """Count only the first product HTTP dispatch; redirects count in the journal."""
    q, a = (sql.Identifier(schema, table) for table in ("crawl_queue", "crawl_attempts"))
    row = conn.execute(sql.SQL("SELECT product_id,import_metadata FROM {} WHERE attempt_id=%s AND outcome='running' FOR UPDATE").format(a), (attempt_id,)).fetchone()
    if row is None:
        raise ValueError("attempt_not_running")
    if not row[1].get("product_request_dispatched"):
        now = dt.datetime.now(UTC)
        conn.execute(sql.SQL("UPDATE {} SET attempt_count=attempt_count+1,last_attempt_at=%s WHERE product_id=%s AND crawl_status='fetching'").format(q), (now, row[0]))
        conn.execute(sql.SQL("UPDATE {} SET import_metadata=import_metadata || %s WHERE attempt_id=%s").format(a),
                     (Jsonb({"product_request_dispatched": True, "first_dispatch_at": now.isoformat()}), attempt_id))


def append_live_pilot_evidence(conn, *, attempt_id, evidence, schema="crawl"):
    """Save an intermediate network response without closing its acquisition workflow."""
    a, e = (sql.Identifier(schema, table) for table in ("crawl_attempts", "page_evidence"))
    row = conn.execute(sql.SQL("SELECT product_id,outcome FROM {} WHERE attempt_id=%s FOR UPDATE").format(a), (attempt_id,)).fetchone()
    if row is None or row[1] != "running":
        raise ValueError("attempt_not_running")
    known = evidence.get("registered_evidence_id")
    if known is not None:
        existing = conn.execute(sql.SQL("SELECT attempt_id,encode(content_sha256,'hex') FROM {} WHERE evidence_id=%s").format(e), (known,)).fetchone()
        if existing != (attempt_id, evidence["body_sha256"]):
            raise ValueError("intermediate_evidence_reference_mismatch")
        return known
    return conn.execute(sql.SQL(
        "INSERT INTO {} (product_id,attempt_id,url,final_url,fetched_at,content_sha256,storage_path,content_bytes,"
        "http_status,content_type,fetched_by,page_kind,identity_check,source_metadata,storage_format) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'live',%s,%s,%s,'gzip') RETURNING evidence_id"
    ).format(e), (row[0], attempt_id, evidence["original_url"], evidence["url"], evidence["received_at"],
        bytes.fromhex(evidence["body_sha256"]), evidence["storage_path"], evidence["stored_bytes"],
        evidence["http_status"], evidence["content_type"][:128], evidence["identity"]["page_kind"],
        Jsonb(evidence["identity"]), Jsonb(evidence["source_metadata"]))).fetchone()[0]


def finish_live_pilot(conn, *, attempt_id, outcome, queue_status, reason, evidence=None, schema="crawl", http_status=None, final_url=None):
    """Evidence + attempt close + queue close in one transaction. No automatic retry."""
    q, a, e = (sql.Identifier(schema, table) for table in ("crawl_queue", "crawl_attempts", "page_evidence"))
    row = conn.execute(sql.SQL("SELECT product_id,outcome FROM {} WHERE attempt_id=%s FOR UPDATE").format(a), (attempt_id,)).fetchone()
    if row is None:
        raise ValueError("attempt_missing")
    if row[1] != "running":
        return None
    evidence_id = None
    if evidence is not None:
        evidence_id = append_live_pilot_evidence(conn, attempt_id=attempt_id, evidence=evidence, schema=schema)
    conn.execute(sql.SQL("UPDATE {} SET outcome=%s,finished_at=%s,http_status=%s,final_url=%s,error_message=%s WHERE attempt_id=%s").format(a),
                 (outcome, dt.datetime.now(UTC), evidence["http_status"] if evidence else http_status,
                  evidence["url"] if evidence else final_url, None if outcome == "success" else reason, attempt_id))
    conn.execute(sql.SQL("UPDATE {} SET crawl_status=%s,last_state_at=now(),next_retry_after=NULL,last_error=%s,notes=%s "
                         "WHERE product_id=%s AND crawl_status='fetching'").format(q),
                 (queue_status, None if outcome == "success" else reason,
                  "per-target attempt; Scrapy retries disabled; workflow retry policy in attempt metadata", row[0]))
    return evidence_id


def finish_commit_job(conn, job, digest, *, schema='crawl'):
    """Idempotent final evidence registration, serialized by the attempt row."""
    attempts = sql.Identifier(schema, 'crawl_attempts')
    evidence_table = sql.Identifier(schema, 'page_evidence')
    row = conn.execute(sql.SQL('SELECT product_id,run_id,outcome,import_metadata FROM {} WHERE attempt_id=%s FOR UPDATE').format(attempts),
                       (job['attempt_id'],)).fetchone()
    context = job['context']
    if (row is None or row[0] != context['asin'] or row[1] != context['run_id']
            or row[3].get('request_config', {}).get('HW1_BATCH_ID') != context['batch_id']
            or row[3].get('run_dir') != job['run_dir']):
        raise ValueError('commit_attempt_ownership_mismatch')
    evidence = job['evidence']
    if row[2] != 'running':
        if row[2] != job['identity']['outcome'] or row[3].get('commit_job_sha256') != digest:
            raise ValueError('commit_terminal_state_conflict')
        matches = conn.execute(sql.SQL('SELECT evidence_id,storage_path,encode(content_sha256,\'hex\'),identity_check,source_metadata '
            'FROM {} WHERE attempt_id=%s AND source_metadata->>\'commit_job_sha256\'=%s').format(evidence_table),
            (job['attempt_id'], digest)).fetchall()
        if (len(matches) != 1 or matches[0][1] != evidence['storage_path']
                or matches[0][2] != evidence['body_sha256'] or matches[0][3] != job['identity']
                or (matches[0][4].get('browser_capture') or {}).get('snapshot_kind') !=
                   (evidence['source_metadata'].get('browser_capture') or {}).get('snapshot_kind')):
            raise ValueError('commit_existing_evidence_conflict')
        return matches[0][0]
    queue = conn.execute(sql.SQL('SELECT crawl_status FROM {} WHERE product_id=%s FOR UPDATE').format(
        sql.Identifier(schema,'crawl_queue')), (context['asin'],)).fetchone()
    if queue is None or queue[0] != 'fetching':
        raise ValueError('commit_queue_ownership_state_changed')
    evidence = {**evidence, 'source_metadata': {**evidence['source_metadata'], 'commit_job_sha256': digest,
        'commit_role': 'terminal', 'commit_version': job['version']}}
    evidence_id = finish_live_pilot(conn, attempt_id=job['attempt_id'], outcome=job['identity']['outcome'],
        queue_status=job['identity']['queue_status'], reason=job['identity']['reason'], evidence=evidence, schema=schema)
    conn.execute(sql.SQL('UPDATE {} SET import_metadata=import_metadata || %s WHERE attempt_id=%s').format(attempts),
        (Jsonb({'commit_job_sha256': digest, 'commit_version': job['version']}), job['attempt_id']))
    return evidence_id
