"""Append an offline acquisition classification without rewriting capture history."""
from psycopg import sql
from psycopg.types.json import Jsonb


def record_review(conn, *, evidence_id, input_sha256, version, identity, schema="crawl"):
    e, a, q, r = [sql.Identifier(schema, name) for name in
        ("page_evidence", "crawl_attempts", "crawl_queue", "page_classification_reviews")]
    row = conn.execute(sql.SQL(
        "SELECT e.product_id,e.attempt_id,e.content_sha256,e.identity_check,a.outcome,q.crawl_status,"
        "e.http_status,e.source_metadata FROM {} e JOIN {} a USING(attempt_id) JOIN {} q ON q.product_id=e.product_id "
        "WHERE e.evidence_id=%s FOR UPDATE OF e,a,q").format(e, a, q), (evidence_id,)).fetchone()
    if not row or bytes(row[2]) != input_sha256:
        raise ValueError("review_input_hash_mismatch")
    if (row[4] != "parse_failed" or row[6] != 200 or identity.get("outcome") != "success"
            or identity.get("observed_asins") != [row[0]]
            or identity.get("template") != "prime_video_detail"
            or row[7].get("browser_capture", {}).get("main_document_finished") is not True):
        raise ValueError("review_requires_completed_verified_video_capture")
    original = {"identity_check": row[3], "attempt_outcome": row[4]}
    inserted = conn.execute(sql.SQL(
        "INSERT INTO {} (evidence_id,classifier_version,input_sha256,outcome,identity_check,original_classification) "
        "VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT(evidence_id,classifier_version) DO NOTHING RETURNING review_id"
    ).format(r), (evidence_id, version, input_sha256, identity["outcome"], Jsonb(identity), Jsonb(original))).fetchone()
    stored = conn.execute(sql.SQL("SELECT review_id,input_sha256,identity_check FROM {} "
        "WHERE evidence_id=%s AND classifier_version=%s").format(r), (evidence_id, version)).fetchone()
    if bytes(stored[1]) != input_sha256 or stored[2] != identity:
        raise ValueError("existing_version_is_immutable")
    latest = conn.execute(sql.SQL("SELECT max(attempt_id) FROM {} WHERE product_id=%s").format(a), (row[0],)).fetchone()[0]
    updated = False
    if latest == row[1]:
        if row[5] not in ("manual_review", "success"):
            raise ValueError("queue_changed_requires_review")
        if row[5] == "manual_review":
            conn.execute(sql.SQL("UPDATE {} SET crawl_status='success',last_error=NULL,last_state_at=now(),"
                "notes=%s WHERE product_id=%s").format(q),
                (f"offline acquisition review {version}; original attempt/evidence unchanged; review_id={stored[0]}", row[0]))
            updated = True
    return {"evidence_id": evidence_id, "review_id": stored[0], "inserted": inserted is not None,
            "queue_updated": updated, "asin": row[0], "attempt_id": row[1]}
