"""Run a frozen small batch in one browser using the existing product pipeline."""
import argparse
import gzip
import hashlib
import json
import os
import re
import subprocess
import sys
import uuid
from pathlib import Path

from amazon_pages import settings
from amazon_pages.utils.live_capture import atomic_json
from amazon_pages.utils.small_batch import database_state, utcnow
from amazon_pages.utils.stage2_db import ROOT, connect


def resume_plan(report_path, limit):
    report_path = Path(report_path).resolve()
    if not report_path.is_relative_to(ROOT / "output"):
        raise ValueError("resume_report_must_be_in_project_output")
    old = json.loads(report_path.read_text(encoding="utf-8"))
    if not old.get("finished_at") or not old.get("results"):
        raise ValueError("resume_requires_finished_report")
    failed = old["results"][-1]
    if failed["result"].get("outcome") != "error_storage" or failed["result"].get("database_committed") is not True:
        raise ValueError("resume_requires_committed_storage_failure")
    asins = [failed["asin"]] + old["unstarted_asins"]
    if (len(asins) != limit or len(set(asins)) != limit
            or asins != old["selected_asins"][old["selected_asins"].index(failed["asin"]):]
            or any(not re.fullmatch(r"[A-Z0-9]{10}", a) for a in asins)):
        raise ValueError("resume_must_preserve_remaining_frozen_manifest")
    return old, asins, failed["result"]["attempt_id"]


def remaining_plan(report_path, limit):
    """Continue only the untouched suffix of an already finished frozen manifest."""
    path = Path(report_path).resolve()
    if not path.is_relative_to(ROOT / "output"):
        raise ValueError("remaining_report_must_be_in_project_output")
    old = json.loads(path.read_text(encoding="utf-8"))
    completed = list(dict.fromkeys(entry["asin"] for entry in old.get("results", [])))
    remaining = old.get("unstarted_asins", [])
    selected = old.get("selected_asins", [])
    if (not old.get("finished_at") or not completed or not remaining
            or old.get("stop_reason") not in ("deferred_page_limit_reached", "wall_budget_exhausted")
            or selected != completed + remaining or len(remaining) != limit
            or len(set(selected)) != len(selected)
            or any(not re.fullmatch(r"[A-Z0-9]{10}", asin) for asin in selected)):
        raise ValueError("remaining_must_preserve_original_unstarted_suffix")
    return old, remaining


def run(limit=10, asin=None, reviewed_attempt=0, defer_unrecognized=False, resume_report=None, remaining_report=None):
    if not 1 <= limit <= 200:
        raise ValueError("requires_1_to_200_products")
    if asin and (limit != 1 or not re.fullmatch(r"[A-Z0-9]{10}", asin) or not reviewed_attempt):
        raise ValueError("explicit_refetch_requires_one_valid_asin_and_reviewed_attempt")
    if resume_report and (asin or reviewed_attempt or not defer_unrecognized):
        raise ValueError("storage_resume_requires_defer_without_explicit_asin")
    if remaining_report and (asin or reviewed_attempt or resume_report or not defer_unrecognized):
        raise ValueError("remaining_requires_defer_and_no_other_resume_mode")
    plan = resume_plan(resume_report, limit) if resume_report else None
    remaining = remaining_plan(remaining_report, limit) if remaining_report else None
    acceptance = json.loads((ROOT / "output/stage7/local_acceptance.json").read_text(encoding="utf-8"))
    if not acceptance.get("passed"):
        raise ValueError("session_batch_local_acceptance_required")
    if plan:
        storage = json.loads((ROOT / "output/stage13/storage_acceptance.json").read_text(encoding="utf-8"))
        core = json.loads((ROOT / "output/stage13/core_acceptance.json").read_text(encoding="utf-8"))
        if not (storage.get("passed") and core.get("passed") and acceptance.get("controller_tests", 0) >= 15
                and acceptance.get("browser_tests", 0) >= 15):
            raise ValueError("storage_resume_acceptance_required")
    live = Path(settings.HW1_PILOT_DIR)
    if (live / "single_live.lock").exists():
        raise ValueError("single_pilot_running")
    batch = "session_" + uuid.uuid4().hex
    stage = "stage16" if remaining else ("stage13" if plan else ("stage17" if limit > 100 else ("stage14" if limit > 50 else ("stage8" if asin else ("stage11" if limit > 20 or defer_unrecognized else "stage7")))))
    out = ROOT / "output" / stage / batch
    out.mkdir(parents=True)
    lock = live / "small_batch.lock"
    with os.fdopen(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY), "w", encoding="utf-8") as stream:
        stream.write(batch)
    pause = live / "source_pause.json"
    budget = 10800 if limit > 100 else (3600 if limit > 50 else (1800 if limit > 20 else 900))
    manual_wait = 0 if limit > 20 else 300
    report = {"batch_id": batch, "started_at": utcnow(), "planned_limit": limit,
        "browser_lifetime": "one_process_for_entire_spider", "navigation_delay_seconds": 15,
        "automatic_continue_click": False, "manual_wait_seconds": manual_wait,
        "session_budget_seconds": budget, "defer_unrecognized": defer_unrecognized,
        "deferred_page_limit": 5, "deferred_asins": [],
        "transient_retry_limit": 1, "retry_delay_seconds": 30, "page_load_strategy": "eager",
        "authorization": ("User authorized main-document completion fix and at most one transient retry" if asin
                          else ("User authorized a larger batch; retain unrecognized pages for later review"
                                if stage in ("stage11", "stage14", "stage17") else "User requested a small batch using the manually verified session method")),
        "reviewed_retry_of_attempt": reviewed_attempt,
        "selection_seed": batch, "results": []}
    if plan:
        report.update(resumed_from_batch=plan[0]["batch_id"], source_report=str(Path(resume_report).resolve()),
                      reviewed_retry_of_attempt=plan[2], selection_seed=None,
                      authorization="User authorized storage repair, retry failed target and continue original frozen remainder")
        reviewed_attempt = plan[2]
    if remaining:
        report.update(continued_from_batch=remaining[0]["batch_id"],
                      continuation_source_report=str(Path(remaining_report).resolve()), selection_seed=None,
                      authorization="User authorized continuation of the original unstarted manifest after offline Prime Video review")
    before, asins = None, []
    try:
        with connect(options="-c default_transaction_read_only=on -c statement_timeout=60000") as conn:
            if remaining:
                asins = remaining[1]
                previous = {entry["asin"]: entry["result"] for entry in remaining[0]["results"]}
                checked = conn.execute("SELECT asin,attempt_id,processing_status,queue_status FROM crawl.page_acquisition_current "
                    "WHERE asin=ANY(%s)", (list(previous),)).fetchall()
                if len(checked) != len(previous) or any(
                        row[1] != previous[row[0]]["attempt_id"]
                        or (row[2], row[3]) not in (("success", "success"), ("page_not_found", "http_404")) for row in checked):
                    raise ValueError("prior_completed_pages_require_review")
                untouched = conn.execute("SELECT count(*) FROM crawl.crawl_queue WHERE product_id=ANY(%s) "
                    "AND crawl_status='pending' AND attempt_count=0", (asins,)).fetchone()[0]
                if untouched != len(asins):
                    raise ValueError("remaining_targets_are_not_all_untouched")
            elif plan:
                asins = plan[1]
                latest = conn.execute("SELECT a.attempt_id,a.outcome,q.crawl_status FROM crawl.crawl_attempts a "
                    "JOIN crawl.crawl_queue q USING(product_id) WHERE a.product_id=%s ORDER BY a.attempt_id DESC LIMIT 1", (asins[0],)).fetchone()
                if latest != (reviewed_attempt, "error_storage", "error_storage"):
                    raise ValueError("reviewed_storage_failure_state_changed")
                untouched = conn.execute("SELECT count(*) FROM crawl.crawl_queue WHERE product_id=ANY(%s) "
                    "AND crawl_status='pending' AND attempt_count=0", (asins[1:],)).fetchone()[0]
                if untouched != len(asins) - 1:
                    raise ValueError("frozen_remainder_state_changed")
            elif asin:
                latest = conn.execute("SELECT a.attempt_id,a.outcome,q.crawl_status FROM crawl.crawl_attempts a "
                    "JOIN crawl.crawl_queue q USING(product_id) WHERE a.product_id=%s ORDER BY a.attempt_id DESC LIMIT 1", (asin,)).fetchone()
                if not latest or latest[0] != reviewed_attempt or latest[1] not in ("timeout", "network_error") or latest[2] not in ("timeout_error", "http_error"):
                    raise ValueError("reviewed_refetch_state_changed")
                asins = [asin]
            else:
                asins = [r[0] for r in conn.execute("SELECT product_id FROM crawl.crawl_queue WHERE crawl_status='pending' "
                    "AND product_id~'^[A-Z0-9]{10}$' ORDER BY md5(product_id || %s),product_id LIMIT %s", (batch, limit))]
            if not asins:
                raise ValueError("no_fresh_pending_targets")
            before = database_state(conn, asins)
            if remaining or stage == "stage17":
                before["classification_reviews_sha256"] = hashlib.sha256(conn.execute(
                    "SELECT coalesce(jsonb_agg(to_jsonb(r) ORDER BY review_id),'[]'::jsonb)::text FROM crawl.page_classification_reviews r"
                ).fetchone()[0].encode()).hexdigest()
        report["selected_asins"] = asins
        atomic_json(out / "before.json", before)
        atomic_json(out / "manifest.json", [{"sequence": i, "asin": a, "url": "https://www.amazon.com/dp/" + a + "/"}
                                           for i, a in enumerate(asins, 1)])
        (out / "asins.txt").write_text("\n".join(asins) + "\n", encoding="utf-8")
        if pause.exists():
            if not plan and json.loads(pause.read_text(encoding="utf-8")).get("reason") != "bounded_session_batch_finished_requires_review":
                raise ValueError("restricted_source_requires_specific_review")
            if plan or remaining:
                previous_pause = json.loads(pause.read_text(encoding="utf-8"))
                if previous_pause.get("batch_id") != (plan or remaining)[0]["batch_id"] or previous_pause.get("reason") != "bounded_session_batch_finished_requires_review":
                    raise ValueError("source_pause_changed_requires_review")
            (out / "previous_source_pause.json").write_bytes(pause.read_bytes())
            atomic_json(out / "reviewed_resume.json", {"authorization": report["authorization"], "reviewed_at": utcnow()})
            pause.unlink()
        atomic_json(out / "report.json", report)
        atomic_json(ROOT / "output" / stage / "latest.json", {"batch_id": batch, "report": str(out / "report.json")})
        config = {"HW1_BATCH_ID": batch, "LOG_FILE": str(out / "spider.log"), "HW1_SELENIUM_ENABLED": True,
            "HW1_CONTINUE_ONCE": True, "HW1_CONTINUE_AUTOMATIC_CLICK": False,
            "HW1_BROWSER_HEADLESS": False, "HW1_BROWSER_NO_SANDBOX": False, "HW1_BROWSER_DISABLE_QUIC": True,
            "HW1_BROWSER_IMAGES": True, "HW1_MANUAL_WAIT_SECONDS": manual_wait,
            "DOWNLOAD_DELAY": 15, "HW1_SESSION_BUDGET": budget,
            "HW1_DEFER_UNRECOGNIZED": defer_unrecognized, "HW1_DEFERRED_PAGE_LIMIT": 5,
            "HW1_TRANSIENT_RETRIES": 1, "HW1_RETRY_DELAY": 30,
            "HW1_REVIEWED_RETRY_ATTEMPT": reviewed_attempt,
            "HW1_STORAGE_REPAIR_REVIEWED": bool(plan), "HW1_ATOMIC_WRITE_VERSION": "bounded-replace-v1",
            "HW1_BROWSER_COMMAND_TIMEOUT": 60, "HW1_BROWSER_SCRIPT_TIMEOUT": 15,
            "HW1_BROWSER_PROFILE": str(ROOT / "output/stage4/batch_e95afa27db364eb38e3f1617b5cd2cf5/browser_profile")}
        command = [sys.executable, "-m", "scrapy", "crawl", "session_batch", "-a", "asins_file=" + str(out / "asins.txt"),
                   "-a", "batch_dir=" + str(out)]
        for key, value in config.items():
            command += ["-s", f"{key}={value}"]
        print(json.dumps({"event": "session_batch_start", "batch_id": batch, "asins": asins}), flush=True)
        report["subprocess_exit_code"] = subprocess.run(command, cwd=ROOT / "scrapy/amazon_pages", check=False).returncode
        collection = out / "collection.json"
        if collection.exists():
            report.update(json.loads(collection.read_text(encoding="utf-8")))
        else:
            report["error_type"] = "MissingCollectionRequiresReview"
    except Exception as exc:
        report.update(error_type=type(exc).__name__, stop_reason="local_failure")
    finally:
        if before is not None:
            try:
                with connect(options="-c default_transaction_read_only=on -c statement_timeout=60000") as conn:
                    after = database_state(conn, asins)
                    if remaining or stage == "stage17":
                        after["classification_reviews_sha256"] = hashlib.sha256(conn.execute(
                            "SELECT coalesce(jsonb_agg(to_jsonb(r) ORDER BY review_id),'[]'::jsonb)::text FROM crawl.page_classification_reviews r"
                        ).fetchone()[0].encode()).hexdigest()
                        report["prior_classification_reviews_unchanged"] = before["classification_reviews_sha256"] == after["classification_reviews_sha256"]
                    evidence = [r[0] for r in conn.execute("SELECT row_to_json(e) FROM (SELECT e.evidence_id,e.product_id,e.attempt_id,"
                        "e.http_status,e.page_kind,e.storage_path,encode(e.content_sha256,'hex') AS sha256,e.source_metadata "
                        "FROM crawl.page_evidence e JOIN crawl.crawl_attempts a USING(attempt_id) "
                        "WHERE a.import_metadata->'request_config'->>'HW1_BATCH_ID'=%s ORDER BY e.evidence_id) e", (batch,))]
                for ev in evidence:
                    ev["hash_verified"] = hashlib.sha256(gzip.decompress(Path(ev["storage_path"]).read_bytes())).hexdigest() == ev["sha256"]
                old = {r["attempt_id"]: r for r in after["attempts"]}
                report.update(before_counts=before["counts"], after_counts=after["counts"], target_states=after["targets"],
                    queue_statuses=after["queue_statuses"], evidence=evidence,
                    outside_queue_unchanged=before["outside_queue_sha256"] == after["outside_queue_sha256"],
                    staging_unchanged=before["staging_stats"] == after["staging_stats"],
                    history_unchanged=all(old.get(r["attempt_id"]) == r for r in before["attempts"]))
                atomic_json(out / "after.json", after)
            except Exception as exc:
                report["postcheck_error_type"] = type(exc).__name__
        if not pause.exists():
            atomic_json(pause, {"origin": "www.amazon.com", "reason": "bounded_session_batch_finished_requires_review",
                "paused_at": utcnow(), "batch_id": batch, "resume": "explicit_review_required"})
        report.update(finished_at=utcnow(), attempted_products=len({r["asin"] for r in report["results"]}),
                      attempts_in_run=len(report["results"]))
        atomic_json(out / "report.json", report)
        lock.unlink(missing_ok=True)
    print(json.dumps({"event": "session_batch_finished", "batch_id": batch, "attempted": report["attempted_products"],
                      "outcomes": [r["result"]["outcome"] for r in report["results"]], "error_type": report.get("error_type")}), flush=True)
    if report.get("error_type") or report.get("postcheck_error_type"):
        raise SystemExit(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=10)
    parser.add_argument("--asin")
    parser.add_argument("--reviewed-attempt", type=int, default=0)
    parser.add_argument("--defer-unrecognized", action="store_true")
    parser.add_argument("--resume-report")
    parser.add_argument("--remaining-report")
    args = parser.parse_args()
    run(args.limit, args.asin, args.reviewed_attempt, args.defer_unrecognized, args.resume_report, args.remaining_report)
