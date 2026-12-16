"""Apply the tested additive migration and import exactly the fixed manual sample.

This is a bounded stage-2 execution/verification entry point, not a live crawler.
All invariants are verified before committing production changes.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json

from amazon_pages.utils.local_snapshot_import import import_manifest
from amazon_pages.utils.stage2_acceptance import migration_text
from amazon_pages.utils.stage2_db import ROOT, baseline, connect


def main():
    out = ROOT / "output/stage2"
    out.mkdir(parents=True, exist_ok=True)
    result = {"started_at": dt.datetime.now(dt.timezone.utc).isoformat(),
              "website_requests": 0, "committed": False, "checks": []}
    def check(name, passed):
        result["checks"].append({"name": name, "passed": bool(passed)})
        if not passed:
            raise AssertionError(name)
    try:
        acceptance = json.loads((out / "acceptance.json").read_text(encoding="utf-8"))
        check("isolated_acceptance_passed", acceptance.get("passed") and all(c["passed"] for c in acceptance["checks"]))
        fixture = json.loads((ROOT / "tests/fixtures/manual_iron_man.json").read_text(encoding="utf-8"))
        asin = fixture["asin"]
        pinned_files = {ROOT / fixture["file"]: fixture["sha256"],
                        **{ROOT / r["file"]: r["sha256"] for r in fixture["existing_reports"]}}
        check("original_html_and_reports_unchanged", all(hashlib.sha256(p.read_bytes()).hexdigest() == h for p, h in pinned_files.items()))
        with connect(options="-c statement_timeout=60000 -c lock_timeout=10000") as conn:
            # Bound the operation: only the already identified sample is imported.
            conn.execute("LOCK TABLE crawl.crawl_queue IN SHARE ROW EXCLUSIVE MODE")
            before = baseline(conn, asin)
            (out / "formal_before.json").write_text(json.dumps(before, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")
            check("queue_has_full_existing_inventory", before["counts"]["queue"] == 253059)
            conn.execute(migration_text())
            first = import_manifest(conn, snapshot_dir=ROOT / "snapshots", asin=asin)
            again = import_manifest(conn, snapshot_dir=ROOT / "snapshots", asin=asin)
            check("snapshot_registered_successfully", first["outcome"] == "success")
            check("repeat_import_reuses_attempt_and_evidence", again["reused"] and again["evidence_id"] == first["evidence_id"] and again["attempt_id"] == first["attempt_id"])
            after = baseline(conn, asin)
            check("other_253058_queue_rows_unchanged", before["other_queue_sha256"] == after["other_queue_sha256"])
            check("queue_and_field_counts_unchanged", before["counts"]["queue"] == after["counts"]["queue"] and before["counts"]["fields"] == after["counts"]["fields"])
            check("only_expected_import_and_evidence_added", after["counts"]["attempts"] == before["counts"]["attempts"] + (not first["reused"]) and after["counts"]["evidence"] == before["counts"]["evidence"] + (not first["reused"]))
            historical = {r["attempt_id"]: r for r in after["attempts"]}
            check("historical_attempt_values_preserved", all(all(historical[row["attempt_id"]][k] == v for k, v in row.items()) for row in before["attempts"]))
            check("staging_storage_and_write_counters_unchanged", before["staging_storage_and_write_stats"] == after["staging_storage_and_write_stats"])
            check("network_attempt_counter_unchanged", before["target"]["attempt_count"] == after["target"]["attempt_count"] and before["target"]["last_attempt_at"] == after["target"]["last_attempt_at"])
            record = conn.execute("SELECT e.evidence_id,e.product_id,e.url,e.final_url,q.crawl_status,e.http_status,"
                                  "q.attempt_count,e.fetched_at,e.storage_path,encode(e.content_sha256,'hex') body_sha256,"
                                  "e.fetched_by,e.imported_at,e.storage_format,e.page_kind,a.attempt_kind,e.source_metadata "
                                  "FROM crawl.page_evidence e JOIN crawl.crawl_queue q USING(product_id) "
                                  "JOIN crawl.crawl_attempts a ON a.attempt_id=e.attempt_id WHERE e.evidence_id=%s",
                                  (first["evidence_id"],))
            details = dict(zip([col.name for col in record.description], record.fetchone()))
            check("unknown_original_metadata_preserved", all(details[k] is None for k in ("url", "final_url", "http_status", "fetched_at")))
            check("hash_and_local_source_verified", details["body_sha256"] == fixture["sha256"] and details["fetched_by"] == "local_snapshot" and details["attempt_kind"] == "local_import" and details["page_kind"] == "product")
            result.update(first_import=first, repeat_import=again, acquisition_record=details,
                          before_counts=before["counts"], after_counts=after["counts"],
                          other_queue_sha256=after["other_queue_sha256"],
                          migration_sha256=hashlib.sha256(migration_text().encode()).hexdigest())
            (out / "formal_after_precommit.json").write_text(json.dumps(after, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")
        result["committed"] = True
    except Exception as exc:
        result["error_type"] = type(exc).__name__
    result["finished_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
    (out / "formal_result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")
    print(json.dumps({"committed": result["committed"], "checks": len(result["checks"]),
                      "first_import": result.get("first_import"), "error_type": result.get("error_type")}))
    if not result["committed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
