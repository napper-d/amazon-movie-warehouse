"""Bounded serial pilot: at most 20 fresh products, no automatic retry.

Uses the existing product spider unchanged per product and waits between child
processes. Each child fetches current robots itself; all exchanges are counted.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import gzip
import hashlib
import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

from amazon_pages import settings
from amazon_pages.utils.live_capture import atomic_json
from amazon_pages.utils.stage2_db import ROOT, connect

UTC = dt.timezone.utc


def utcnow():
    return dt.datetime.now(UTC).isoformat()


def should_continue(result, pause_exists=False):
    return (not pause_exists and result.get("database_committed") is True
            and result.get("outcome") in ("success", "page_not_found"))


def remaining_gap(last_finished, gap, current=None):
    return max(0.0, last_finished + gap - (time.monotonic() if current is None else current))


def database_state(conn, asins):
    digest = hashlib.sha256()
    with conn.cursor(name="outside_small_batch") as cursor:
        cursor.execute("SELECT row_to_json(q)::text FROM crawl.crawl_queue q "
                       "WHERE NOT (product_id=ANY(%s)) ORDER BY product_id", (asins,))
        for row in cursor:
            digest.update(row[0].encode("utf-8") + b"\n")
    counts = conn.execute("SELECT (SELECT count(*) FROM crawl.crawl_queue),"
                          "(SELECT count(*) FROM crawl.crawl_attempts),"
                          "(SELECT count(*) FROM crawl.page_evidence),"
                          "(SELECT count(*) FROM crawl.page_fields)").fetchone()
    return {"counts": dict(zip(("queue", "attempts", "evidence", "fields"), counts)),
            "outside_queue_sha256": digest.hexdigest(),
            "targets": [r[0] for r in conn.execute("SELECT row_to_json(q) FROM crawl.crawl_queue q WHERE product_id=ANY(%s) ORDER BY product_id", (asins,))],
            "attempts": [r[0] for r in conn.execute("SELECT row_to_json(a) FROM crawl.crawl_attempts a ORDER BY attempt_id")],
            "staging_stats": conn.execute("SELECT relname,pg_relation_filenode(relid),pg_total_relation_size(relid),n_tup_ins,n_tup_upd,n_tup_del "
                                          "FROM pg_stat_user_tables WHERE schemaname='staging' ORDER BY relname").fetchall(),
            "queue_statuses": conn.execute("SELECT crawl_status,count(*) FROM crawl.crawl_queue GROUP BY crawl_status ORDER BY crawl_status").fetchall()}


def run_batch(limit=10, gap=10.0, budget=900.0, backend="selenium", reviewed_resume=None):
    if not 1 <= limit <= 20 or gap < 10 or budget <= 0:
        raise ValueError("requires_1_to_20_products_gap_at_least_10_and_positive_budget")
    live_root = Path(settings.HW1_PILOT_DIR)
    live_root.mkdir(parents=True, exist_ok=True)
    if backend != "selenium":
        raise ValueError("unknown_backend")
    if backend == "selenium":
        acceptance = ROOT / "output/stage5/browser_acceptance.json"
        if not acceptance.exists() or not json.loads(acceptance.read_text(encoding="utf-8")).get("passed"):
            raise ValueError("local_browser_acceptance_required")
    if ((live_root / "source_pause.json").exists() and not (reviewed_resume and backend == "selenium")) or (live_root / "single_live.lock").exists():
        raise ValueError("source_paused_or_single_pilot_running")
    batch_id = "batch_" + uuid.uuid4().hex
    batch_dir = ROOT / "output/stage4" / batch_id
    batch_dir.mkdir(parents=True)
    lock = live_root / "small_batch.lock"
    descriptor = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        stream.write(batch_id)
    resumed_pause = None
    pause = live_root / "source_pause.json"
    report = {"batch_id": batch_id, "started_at": utcnow(), "planned_limit": limit,
              "inter_process_gap_seconds": gap, "wall_budget_seconds": budget,
              "selection": "deterministic_hash_order_over_pending_zero_attempt_valid_asins",
              "selection_seed": batch_id, "automatic_retry": False, "results": []}
    report.update(backend=backend, reviewed_resume=reviewed_resume, previous_pause=resumed_pause)
    started = time.monotonic()
    asins = []
    before = None
    last_finished = None
    try:
        if pause.exists():
            resumed_pause = json.loads(pause.read_text(encoding="utf-8"))
            report["previous_pause"] = resumed_pause
            atomic_json(batch_dir / "reviewed_resume.json", {"previous_pause": resumed_pause,
                "reason": reviewed_resume, "reviewed_at": utcnow(), "new_backend": backend})
            # Persist both audit and original bytes before releasing the reviewed pause.
            (batch_dir / "previous_source_pause.json").write_bytes(pause.read_bytes())
            pause.unlink()
        with connect(options="-c default_transaction_read_only=on -c statement_timeout=60000") as conn:
            asins = [r[0] for r in conn.execute("SELECT product_id FROM crawl.crawl_queue "
                "WHERE crawl_status='pending' AND product_id~'^[A-Z0-9]{10}$' "
                "ORDER BY md5(product_id || %s),product_id LIMIT %s", (batch_id, limit))]
            if not asins:
                raise ValueError("no_fresh_pending_products")
            before = database_state(conn, asins)
        report["selected_asins"] = asins
        atomic_json(batch_dir / "before.json", before)
        (batch_dir / "asins.txt").write_text("\n".join(asins) + "\n", encoding="utf-8")
        with (batch_dir / "manifest.csv").open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(("sequence", "asin", "candidate_url"))
            writer.writerows((i, asin, "https://www.amazon.com/dp/" + asin + "/") for i, asin in enumerate(asins, 1))
        atomic_json(batch_dir / "report.json", report)
        print(json.dumps({"event": "batch_selected", "batch_id": batch_id, "asins": asins}), flush=True)
        for index, asin in enumerate(asins, 1):
            if (live_root / "source_pause.json").exists():
                report["stop_reason"] = "source_paused"
                break
            if last_finished is not None:
                wait = remaining_gap(last_finished, gap)
                if time.monotonic() + wait - started >= budget:
                    report["stop_reason"] = "wall_budget_exhausted"
                    break
                if wait:
                    time.sleep(wait)  # at most the explicitly configured inter-child gap
            if time.monotonic() - started >= budget:
                report["stop_reason"] = "wall_budget_exhausted"
                break
            previous = set(live_root.glob("pilot_*"))
            entry = {"sequence": index, "asin": asin, "started_at": utcnow()}
            log = batch_dir / f"{index:02d}_{asin}.log"
            command = [sys.executable, "-m", "scrapy", "crawl", "product", "-a", "route=live", "-a", "asin=" + asin,
                       "-s", "HW1_BATCH_ID=" + batch_id, "-s", "LOG_FILE=" + str(log)]
            if backend == "selenium":
                command += ["-s", "HW1_SELENIUM_ENABLED=True", "-s", "DOWNLOAD_DELAY=15",
                            "-s", "HW1_BROWSER_PROFILE=" + str(batch_dir / "browser_profile")]
            print(json.dumps({"event": "product_start", "sequence": index, "asin": asin}), flush=True)
            try:
                process = subprocess.run(command, cwd=ROOT / "scrapy/amazon_pages", check=False,
                                         timeout=min(240.0, max(1.0, budget - (time.monotonic() - started))))
                entry["subprocess_exit_code"] = process.returncode
            except subprocess.TimeoutExpired:
                entry["subprocess_exit_code"] = None
                entry["error_type"] = "TimeoutExpired"
            last_finished = time.monotonic()
            created = [p for p in set(live_root.glob("pilot_*")) - previous if p.is_dir()]
            result_file = created[0] / "result.json" if len(created) == 1 else None
            result = (json.loads(result_file.read_text(encoding="utf-8")) if result_file and result_file.exists()
                      else {"outcome": "missing_result_requires_review", "database_committed": False})
            entry.update(finished_at=utcnow(), log=str(log), run_dir=str(created[0]) if len(created) == 1 else None,
                         result=result)
            report["results"].append(entry)
            atomic_json(batch_dir / "report.json", report)
            print(json.dumps({"event": "product_done", "sequence": index, "asin": asin,
                              "outcome": result["outcome"], "evidence_id": result.get("evidence_id")}), flush=True)
            if entry.get("error_type") or process.returncode != 0 or not should_continue(result, (live_root / "source_pause.json").exists()):
                report["stop_reason"] = "review_required:" + result["outcome"]
                break
        else:
            report["stop_reason"] = "selected_products_completed"
    except Exception as exc:
        report.update(stop_reason="local_failure", error_type=type(exc).__name__)
    finally:
        if before is not None:
            try:
                with connect(options="-c default_transaction_read_only=on -c statement_timeout=60000") as conn:
                    after = database_state(conn, asins)
                    evidence = conn.execute("SELECT e.evidence_id,e.product_id,e.attempt_id,e.http_status,e.page_kind,e.fetched_by,"
                        "e.storage_path,encode(e.content_sha256,'hex'),e.identity_check FROM crawl.page_evidence e "
                        "JOIN crawl.crawl_attempts a ON a.attempt_id=e.attempt_id WHERE e.product_id=ANY(%s) ORDER BY e.evidence_id", (asins,)).fetchall()
                verified = []
                for row in evidence:
                    verified.append({"evidence_id": row[0], "asin": row[1], "attempt_id": row[2], "http_status": row[3],
                        "page_kind": row[4], "fetched_by": row[5], "storage_path": row[6], "body_sha256": row[7],
                        "body_hash_verified": hashlib.sha256(gzip.decompress(Path(row[6]).read_bytes())).hexdigest() == row[7],
                        "identity": row[8]})
                old_history = {r["attempt_id"]: r for r in after["attempts"]}
                report.update(before_counts=before["counts"], after_counts=after["counts"],
                    outside_queue_rows_unchanged=before["outside_queue_sha256"] == after["outside_queue_sha256"],
                    staging_unchanged=before["staging_stats"] == after["staging_stats"],
                    historical_attempts_unchanged=all(old_history.get(r["attempt_id"]) == r for r in before["attempts"]),
                    evidence=verified, target_states=after["targets"], queue_statuses=after["queue_statuses"])
                atomic_json(batch_dir / "after.json", after)
            except Exception as exc:
                report["postcheck_error_type"] = type(exc).__name__
        report.update(finished_at=utcnow(), elapsed_seconds=round(time.monotonic() - started, 3),
                      attempted_products=len(report["results"]), unstarted_asins=asins[len(report["results"]):])
        exchanges = [x for entry in report["results"] for x in entry["result"].get("exchanges", [])]
        if resumed_pause and not exchanges and not pause.exists():
            atomic_json(pause, resumed_pause)
            report["previous_pause_restored_after_local_failure"] = True
        report["exchange_counts"] = {"robots": sum(x["kind"] == "robots" for x in exchanges),
                                     "product": sum(x["kind"] == "product" for x in exchanges),
                                     "responses": sum("http_status" in x for x in exchanges)}
        report["exchange_count_scope"] = "top_level_navigations; browser subresources counted separately"
        resources = {}
        for exchange in exchanges:
            for kind, count in exchange.get("browser_capture", {}).get("resource_request_counts", {}).items():
                resources[kind] = resources.get(kind, 0) + count
        report["browser_resource_request_counts"] = resources
        atomic_json(batch_dir / "report.json", report)
        atomic_json(ROOT / "output/stage4/latest.json", {"batch_id": batch_id, "report": str(batch_dir / "report.json")})
        lock.unlink(missing_ok=True)
    print(json.dumps({"event": "batch_finished", "batch_id": batch_id, "attempted": report["attempted_products"],
                      "stop_reason": report["stop_reason"], "exchange_counts": report["exchange_counts"]}), flush=True)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=10)
    parser.add_argument("--gap", type=float, default=10)
    parser.add_argument("--budget", type=float, default=900)
    parser.add_argument("--backend", choices=("selenium",), default="selenium")
    parser.add_argument("--reviewed-resume", help="Explicit review reason; archives one prior pause; Selenium only")
    args = parser.parse_args()
    report = run_batch(args.limit, args.gap, args.budget, args.backend, args.reviewed_resume)
    if "error_type" in report or "postcheck_error_type" in report:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
