"""Isolated PostgreSQL-schema acceptance tests using fixed local responses only.

No production crawl writes; the database role cannot CREATE DATABASE, so an
explicit test schema with its own queue, sequences and evidence is used instead.
Kept for inspection; never drops an existing database or schema.
"""
from __future__ import annotations

import asyncio
import contextlib
import gzip
import hashlib
import json
import uuid
from pathlib import Path
from unittest.mock import patch

from psycopg import sql
from scrapy.settings import Settings

from amazon_pages.utils.local_snapshot_import import import_file, import_manifest
from amazon_pages.utils.snapshot import load_manifest
from amazon_pages.utils.stage2_db import ROOT, baseline, connect


def migration_text(schema="crawl"):
    return (ROOT / "sql/12_local_snapshot_import.sql").read_text(encoding="utf-8").replace("crawl.", schema + ".")


def main():
    schema = "task2_stage2_test_" + uuid.uuid4().hex[:12]
    out_dir = ROOT / "output/stage2"
    fixture_dir = out_dir / schema
    fixture_dir.mkdir(parents=True)
    fixture = json.loads((ROOT / "tests/fixtures/manual_iron_man.json").read_text(encoding="utf-8"))
    source = ROOT / fixture["file"]
    asin = fixture["asin"]
    checks = []

    def check(name, passed):
        checks.append({"name": name, "passed": bool(passed)})
        if not passed:
            raise AssertionError(name)

    report = {"test_schema": schema, "isolation": "separate_schema_same_database",
              "website_requests": 0, "production_crawl_writes": 0, "checks": checks}
    try:
        with connect(options="-c statement_timeout=60000") as conn:
            before = baseline(conn)
            report["production_before"] = before["counts"]
            original = (ROOT / "sql/10_create_task2_tables.sql").read_text(encoding="utf-8")
            original = original.replace("CREATE SCHEMA IF NOT EXISTS crawl;", "CREATE SCHEMA " + schema + ";")
            conn.execute(original.replace("crawl.", schema + "."))
            conn.execute(migration_text(schema))
            conn.execute(migration_text(schema))
            check("migration_can_run_twice", True)
            q = sql.Identifier(schema, "crawl_queue")
            a = sql.Identifier(schema, "crawl_attempts")
            e = sql.Identifier(schema, "page_evidence")
            conn.execute(sql.SQL("INSERT INTO {} (product_id) VALUES (%s),(%s),(%s)").format(q),
                         (asin, "B000000000", "B000000001"))
            conn.commit()

            def counts():
                return conn.execute(sql.SQL("SELECT (SELECT count(*) FROM {}),"
                                            "(SELECT count(*) FROM {})").format(a, e)).fetchone()

            def run(path=source, target=asin, metadata=None, expected=None):
                with conn.transaction():
                    return import_file(conn, asin=target, path=path,
                                       metadata=metadata or fixture["source_record"],
                                       expected_sha256=expected, schema=schema)

            first = run(expected=fixture["sha256"])
            second = run(expected=fixture["sha256"])
            check("same_input_import_is_idempotent", not first["reused"] and second["reused"] and counts() == (1, 1))
            row = conn.execute(sql.SQL("SELECT url,final_url,fetched_at,http_status,storage_format,"
                                       "imported_at IS NOT NULL FROM {} WHERE evidence_id=%s").format(e),
                               (first["evidence_id"],)).fetchone()
            check("unknown_capture_metadata_stays_null", row == (None, None, None, None, "html", True))
            check("local_import_does_not_increment_network_attempts", conn.execute(
                sql.SQL("SELECT attempt_count,last_attempt_at FROM {} WHERE product_id=%s").format(q), (asin,)).fetchone() == (0, None))
            check("local_kind_is_explicit", conn.execute(sql.SQL("SELECT attempt_kind FROM {} WHERE attempt_id=%s").format(a),
                                                       (first["attempt_id"],)).fetchone()[0] == "local_import")
            wrong = run(target="B000000000")
            check("same_hash_other_asin_not_success", wrong["outcome"] == "identity_mismatch" and wrong["evidence_id"] is not None)
            check("failed_identity_keeps_body_evidence", conn.execute(
                sql.SQL("SELECT page_kind FROM {} WHERE evidence_id=%s").format(e), (wrong["evidence_id"],)).fetchone()[0] == "identity_mismatch")

            changed = fixture_dir / "changed.html"
            changed.write_bytes(source.read_bytes() + b"\n<!-- fixed local version test -->")
            newer = run(changed)
            check("changed_content_retains_old_evidence", newer["evidence_id"] != first["evidence_id"] and conn.execute(
                sql.SQL("SELECT count(DISTINCT content_sha256) FROM {} WHERE product_id=%s AND page_kind='product'").format(e), (asin,)).fetchone()[0] == 2)
            zipped = fixture_dir / "same.html.gz"
            zipped.write_bytes(gzip.compress(source.read_bytes()))
            check("gzip_same_body_reuses_evidence", run(zipped)["evidence_id"] == first["evidence_id"])

            cases = {
                "verification.html": (b"<html><title>Robot Check</title>enter the characters you see below</html>", "restricted_access", None),
                "login.html": (b'<html><form action="/ap/signin"><input id="ap_password"></form></html>', "restricted_access", None),
                "error200.html": (b"<html>Sorry! we couldn't find that page</html>", "page_error", 200),
                "notfound.html": (b"<html>missing</html>", "page_not_found", 404),
                "unknown.html": (b"not a product page", "parse_failed", None),
                "recommendations.html": (b'<html><span id="productTitle">Other</span><div data-asin="B00005JPS8"></div></html>', "parse_failed", None),
                "broken.html.gz": (b"invalid gzip", "error_storage", None),
            }
            for name, (body, outcome, http_status) in cases.items():
                path = fixture_dir / name
                path.write_bytes(body)
                metadata = {**fixture["source_record"], "http_status": http_status}
                result = run(path, target="B000000001", metadata=metadata)
                check(name + ":classified", result["outcome"] == outcome)
                if outcome == "error_storage":
                    saved = conn.execute(sql.SQL("SELECT import_metadata FROM {} WHERE attempt_id=%s").format(a),
                                         (result["attempt_id"],)).fetchone()[0]
                    check(name + ":unreadable_body_keeps_file_locator_and_file_hash",
                          saved["local_file_path"] == str(path.resolve()) and
                          saved["stored_file_sha256"] == hashlib.sha256(body).hexdigest())
                if result["evidence_id"]:
                    actual_status = conn.execute(sql.SQL("SELECT http_status FROM {} WHERE evidence_id=%s").format(e),
                                                 (result["evidence_id"],)).fetchone()[0]
                    check(name + ":real_status_preserved", actual_status == http_status)
            check("missing_file_is_local_storage_error", run(fixture_dir / "missing.html", target="B000000001")["outcome"] == "error_storage")
            bad_pin = run(expected="0" * 64)
            check("wrong_pinned_hash_rejected", bad_pin["outcome"] == "hash_mismatch")
            check("later_failures_do_not_erase_existing_success", conn.execute(
                sql.SQL("SELECT crawl_status FROM {} WHERE product_id=%s").format(q), (asin,)).fetchone()[0] == "success")

            # Real SQL writes followed by an injected fault before queue update.
            fault_input = fixture_dir / "transaction_failure.html"
            fault_input.write_bytes(changed.read_bytes() + b"\n<!-- rollback -->")
            before_fault = counts()
            class FaultConnection:
                def execute(self, query, params=None):
                    rendered = query.as_string(conn)
                    if rendered.lstrip().startswith("UPDATE"):
                        raise RuntimeError("injected_queue_update_failure")
                    return conn.execute(query, params)
            # A pending target is required to exercise the update branch.
            conn.execute(sql.SQL("UPDATE {} SET crawl_status='pending' WHERE product_id=%s").format(q), (asin,))
            try:
                with conn.transaction():
                    import_file(FaultConnection(), asin=asin, path=fault_input, schema=schema)
            except RuntimeError:
                pass
            else:
                raise AssertionError("fault_not_exercised")
            check("transaction_failure_rolls_back_attempt_and_evidence", counts() == before_fault)
            recovered = run(fault_input)
            check("recovery_reuses_local_file_without_network", recovered["outcome"] == "success")

            manifest_dir = fixture_dir / "manifest_cases"
            manifest_dir.mkdir()
            manifest = manifest_dir / "manifest.csv"
            header = "asin,url,snapshot_date,fetched_by,file\n"
            manifest.write_text(header + f"{asin},,,local_snapshot,page.html\n" * 2, encoding="utf-8")
            try:
                load_manifest(manifest_dir)
            except ValueError:
                check("duplicate_manifest_rejected", True)
            else:
                check("duplicate_manifest_rejected", False)
            manifest.write_text(header + f"{asin},,,local_snapshot,../changed.html\n", encoding="utf-8")
            try:
                import_manifest(conn, snapshot_dir=manifest_dir, asin=asin, schema=schema)
            except ValueError:
                check("outside_manifest_directory_rejected", True)
            else:
                check("outside_manifest_directory_rejected", False)
            (manifest_dir / "page.html").write_bytes(source.read_bytes())
            manifest.write_text(header + f"{asin},,,local_snapshot,page.html\n", encoding="utf-8")
            (manifest_dir / "manifest.metadata.json").write_text(json.dumps({asin: {
                "expected_sha256": fixture["sha256"], "source_record": fixture["source_record"]}}), encoding="utf-8")
            check("manifest_sidecar_import_reuses_verified_evidence", import_manifest(
                conn, snapshot_dir=manifest_dir, asin=asin, schema=schema)["evidence_id"] == first["evidence_id"])

            # Exercise the existing Scrapy entry point while prohibiting live
            # claims, stale recovery and any generated network Request.
            from amazon_pages.spiders.product_spider import ProductSpider
            from amazon_pages import settings
            from amazon_pages.utils import db
            @contextlib.contextmanager
            def local_connection():
                with conn.transaction():
                    yield conn
            class TestPool:
                connection = staticmethod(local_connection)
            def test_import(connection, **kwargs):
                return import_manifest(connection, **kwargs, schema=schema)
            spider = ProductSpider(asin=asin, route="snapshot")
            values = {key: value for key, value in vars(settings).items() if key.isupper()}
            values["HW1_SNAPSHOT_DIR"] = str(manifest_dir)
            spider.settings = Settings(values)
            async def collect():
                return [item async for item in spider.start()]
            with patch.object(db, "get_pool", return_value=TestPool()), \
                    patch.object(db, "resume_stale", side_effect=AssertionError("network_stale_called")), \
                    patch.object(db, "claim_specific", side_effect=AssertionError("network_claim_called")), \
                    patch.object(db, "claim_batch", side_effect=AssertionError("network_claim_called")), \
                    patch("amazon_pages.spiders.product_spider.import_manifest", side_effect=test_import):
                check("scrapy_snapshot_route_yields_no_network_and_skips_live_claims", asyncio.run(collect()) == [])
            check("no_fetching_or_running_left", conn.execute(sql.SQL(
                "SELECT (SELECT count(*) FROM {} WHERE crawl_status='fetching')+"
                "(SELECT count(*) FROM {} WHERE outcome='running')").format(q, a)).fetchone()[0] == 0)
            after = baseline(conn)
            check("production_queue_and_counts_unchanged", before["counts"] == after["counts"] and
                  before["other_queue_sha256"] == after["other_queue_sha256"] and before["target"] == after["target"])
            check("production_history_unchanged", before["attempts"] == after["attempts"])
            report["production_after"] = after["counts"]
            report["isolated_counts"] = counts()
        report["passed"] = True
    except Exception as exc:
        report.update(passed=False, error_type=type(exc).__name__)
    path = out_dir / "acceptance.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")
    print(json.dumps({"passed": report["passed"], "checks": len(checks), "test_schema": schema,
                      "error_type": report.get("error_type")}))
    if not report["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
