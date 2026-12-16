"""Register existing local HTML/gzip snapshots. Never makes website requests.

Uses the existing manifest, snapshot reader and database layer, with optional
manifest.metadata.json keyed by ASIN for capture metadata and a pinned body hash.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import re
import zlib
from pathlib import Path

from amazon_pages.utils import db, snapshot
from amazon_pages.utils.stage2_db import ROOT, connect

METADATA_KEYS = {
    "source_record_id", "provider", "acquisition_method", "requested_url", "final_response_url",
    "original_fetched_at", "http_status", "time_missing_reason", "url_missing_reason",
    "http_status_missing_reason", "hash_scope", "source_snapshot_date",
}


def import_file(conn, *, asin, path, metadata=None, expected_sha256=None, schema="crawl"):
    if not re.fullmatch(r"[A-Z0-9]{10}", asin):
        raise ValueError("invalid_asin")
    if path.name.lower().endswith((".warc", ".warc.gz", ".mht", ".mhtml")):
        raise ValueError("stage2_supports_html_and_html_gzip_only")
    metadata = {key: value for key, value in (metadata or {}).items() if key in METADATA_KEYS}
    metadata.setdefault("acquisition_method", "local_html_import")
    metadata.setdefault("hash_scope", "Local HTML bytes after optional gzip decompression, not proven original HTTP response bytes")
    for key, reason in (("requested_url", "Original request URL was not recorded"),
                        ("final_response_url", "Original final response URL was not recorded"),
                        ("original_fetched_at", "Original capture time was not recorded"),
                        ("http_status", "Original HTTP status was not recorded")):
        if not metadata.get(key):
            metadata[key] = None
            metadata.setdefault("missing_reasons", {})[key] = reason
    status = metadata.get("http_status")
    if status is not None and (type(status) is not int or not 100 <= status <= 599):
        raise ValueError("invalid_recorded_http_status")
    stored_bytes = None
    body_sha = None
    storage_format = "gzip" if path.suffix.lower() == ".gz" else "html"
    metadata.update(local_file_path=str(path.resolve()), storage_format=storage_format,
                    expected_body_sha256=expected_sha256)
    try:
        raw = path.read_bytes()
        stored_bytes = len(raw)
        metadata["stored_file_sha256"] = hashlib.sha256(raw).hexdigest()
        body = snapshot._read_html_file(path, raw=raw)
        body_sha = hashlib.sha256(body).digest()
        inspection = snapshot.inspect_local_html(body, asin, status)
        if expected_sha256 and body_sha.hex() != expected_sha256:
            inspection.update(page_kind="hash_mismatch", outcome="hash_mismatch",
                              queue_status="manual_review", reason="pinned_body_hash_mismatch")
        metadata["observed_canonical_url"] = inspection.get("canonical")
        metadata["candidate_url"] = "https://www.amazon.com/dp/" + asin
        metadata["candidate_url_basis"] = "constructed_from_asin_not_observed_request"
    except (OSError, EOFError, zlib.error) as exc:
        inspection = {"page_kind": "unreadable", "outcome": "error_storage",
                      "queue_status": "error_storage", "reason": type(exc).__name__}
    return db.register_local_import(conn, product_id=asin, metadata=metadata, storage_path=path.resolve(),
                                    body_sha256=body_sha, stored_bytes=stored_bytes,
                                    storage_format=storage_format, inspection=inspection, schema=schema)


def import_manifest(conn, *, snapshot_dir, asin, schema="crawl"):
    entries = snapshot.load_manifest(snapshot_dir)  # rejects duplicate ASIN rows
    if asin not in entries:
        raise ValueError("asin_missing_from_manifest")
    entry = entries[asin]
    if entry["fetched_by"] != "local_snapshot":
        raise ValueError("this_entrypoint_only_imports_local_snapshots")
    base = snapshot_dir.resolve()
    path = (base / entry["file"]).resolve()
    if not entry["file"] or not path.is_relative_to(base):
        raise ValueError("snapshot_file_must_be_within_snapshot_directory")
    sidecar = base / "manifest.metadata.json"
    data = json.loads(sidecar.read_text(encoding="utf-8")) if sidecar.exists() else {}
    details = data.get(asin, {})
    metadata = dict(details.get("source_record", {}))
    if entry["url"]:
        if metadata.get("requested_url") not in (None, entry["url"]):
            raise ValueError("conflicting_manifest_and_source_url")
        metadata["requested_url"] = entry["url"]
    if entry["snapshot_date"]:
        # A date does not establish a timestamp; retain source precision separately.
        metadata["source_snapshot_date"] = dt.date.fromisoformat(entry["snapshot_date"]).isoformat()
        metadata["source_record_id"] = metadata.get("source_record_id") or "manifest:" + asin
    return import_file(conn, asin=asin, path=path, metadata=metadata,
                       expected_sha256=details.get("expected_sha256"), schema=schema)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--asin", required=True)
    parser.add_argument("--snapshot-dir", type=Path, default=ROOT / "snapshots")
    parser.add_argument("--output", type=Path, default=ROOT / "output/stage2/import_result.json")
    args = parser.parse_args()
    result = {"started_at": dt.datetime.now(dt.timezone.utc).isoformat(), "website_requests": 0}
    try:
        with connect() as conn:
            result.update(import_manifest(conn, snapshot_dir=args.snapshot_dir, asin=args.asin.upper()))
    except Exception as exc:
        # Never log exception strings which may embed connection details.
        result.update(outcome="local_failure", error_type=type(exc).__name__)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result))
    if result["outcome"] != "success":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
