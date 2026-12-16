"""Verify the existing manual snapshot and reports; never fetch or write to DB.

Run from the Scrapy project directory:
    python -m amazon_pages.utils.snapshot_audit [--database]
The fixture pins the existing input, rather than creating another extraction demo.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import json
from pathlib import Path

from parsel import Selector

ROOT = Path(__file__).resolve().parents[4]


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def clean(value: str) -> str:
    return " ".join(value.replace("\u200e", "").replace("\u200f", "").split()).strip(" :")


def audit(fixture: dict, database: bool) -> dict:
    source = ROOT / fixture["file"]
    actual_hash = sha256(source)
    selector = Selector(text=source.read_text(encoding="utf-8"))
    checks = [{"check": "fixed_input_sha256", "passed": actual_hash == fixture["sha256"]}]
    nodes = []
    for expected in fixture["dom_checks"]:
        matches = selector.xpath(expected["xpath"])
        values = [clean(node.get() if isinstance(node.root, str) else node.xpath("string(.)").get())
                  for node in matches]
        checks.append({"check": expected["name"], "passed": bool(values) and all(
            value == expected["expected"] for value in values
        )})
        nodes.append({"name": expected["name"], "xpath": expected["xpath"], "values": values,
                      "raw_nodes": matches.getall()})

    reports = []
    for entry in fixture["existing_reports"]:
        path = ROOT / entry["file"]
        report = json.loads(path.read_text(encoding="utf-8"))
        checks.append({"check": entry["file"] + ":sha256", "passed": sha256(path) == entry["sha256"]})
        checks.append({"check": entry["file"] + ":existing_correct_fields", "passed": all(
            report["fields"][key]["normalized_value"] == value
            for key, value in fixture["reusable_normalized_values"].items()
        )})
        reports.append({"file": entry["file"], "sha256": sha256(path),
                        "extracted_at": report["extracted_at"], "field_count": report["field_count"],
                        "asin_locator": report["fields"]["asin"]["field_location"]})

    with (ROOT / "snapshots/manifest.csv").open(encoding="utf-8-sig", newline="") as stream:
        manifest = list(csv.DictReader(stream))
    result = {"audited_at": dt.datetime.now(dt.timezone.utc).isoformat(),
              "scope": "stage_1_existing_snapshot_audit", "website_requests": 0,
              "database_writes": 0, "source_record": fixture["source_record"],
              "file": fixture["file"], "sha256": actual_hash, "bytes": source.stat().st_size,
              "checks": checks, "dom_evidence": nodes, "existing_reports": reports,
              "manifest_rows": len(manifest),
              "manifest_target_rows": sum(row.get("asin") == fixture["asin"] for row in manifest),
              "known_gaps": fixture["known_gaps"],
              "parser_code_sha256": sha256(Path(__file__).with_name("offline_extract.py"))}
    result["database"] = {"status": "not_checked"}
    if database:
        import psycopg
        from amazon_pages import settings
        from amazon_pages.utils.db import build_dsn

        try:
            # Server-enforced read-only transaction. Do not expose DSN or exception text.
            with psycopg.connect(build_dsn(vars(settings)), connect_timeout=8,
                                  options="-c default_transaction_read_only=on -c statement_timeout=30000") as conn:
                queries = {
                    "read_only": ("SHOW transaction_read_only", None),
                    "queue_statuses": ("SELECT crawl_status,count(*) FROM crawl.crawl_queue GROUP BY crawl_status ORDER BY crawl_status", None),
                    "table_counts": ("SELECT (SELECT count(*) FROM crawl.crawl_queue) queue_rows, (SELECT count(*) FROM crawl.crawl_attempts) attempt_rows, (SELECT count(*) FROM crawl.page_evidence) evidence_rows, (SELECT count(*) FROM crawl.page_fields) field_rows", None),
                    "target_queue": ("SELECT product_id,crawl_status,attempt_count,source_route FROM crawl.crawl_queue WHERE product_id=%s", (fixture["asin"],)),
                    "target_attempts": ("SELECT attempt_id,outcome,http_status,started_at,finished_at FROM crawl.crawl_attempts WHERE product_id=%s ORDER BY attempt_id", (fixture["asin"],)),
                    "target_or_hash_evidence": ("SELECT evidence_id,product_id,attempt_id,fetched_by,http_status,encode(content_sha256,'hex') body_sha256,storage_path,snapshot_date FROM crawl.page_evidence WHERE product_id=%s OR content_sha256=%s", (fixture["asin"], bytes.fromhex(actual_hash))),
                    "target_field_count": ("SELECT count(*) FROM crawl.page_fields f JOIN crawl.page_evidence e USING (evidence_id) WHERE e.product_id=%s", (fixture["asin"],)),
                }
                records = {}
                for key, (sql, params) in queries.items():
                    cursor = conn.execute(sql, params)
                    records[key] = {"columns": [col.name for col in cursor.description], "rows": cursor.fetchall()}
                result["database"] = {"status": "verified_read_only", "queries": records}
        except Exception as exc:
            result["database"] = {"status": "failed", "error_type": type(exc).__name__}
    result["fixed_sample_passed"] = all(check["passed"] for check in checks)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", action="store_true", help="Also run server-enforced read-only checks")
    parser.add_argument("--fixture", type=Path, default=ROOT / "tests/fixtures/manual_iron_man.json")
    parser.add_argument("--output", type=Path, default=ROOT / "output/stage1/snapshot_audit.json")
    args = parser.parse_args()
    result = audit(json.loads(args.fixture.read_text(encoding="utf-8")), args.database)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")
    print(json.dumps({"fixed_sample_passed": result["fixed_sample_passed"],
                      "checks": len(result["checks"]), "database": result["database"]["status"]}))
    if not result["fixed_sample_passed"] or (args.database and result["database"]["status"] != "verified_read_only"):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
