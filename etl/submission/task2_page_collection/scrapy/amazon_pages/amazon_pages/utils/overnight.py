"""Manual unattended run: one existing coordinator, no restart loop or pause bypass."""
import argparse
from dataclasses import asdict
from datetime import datetime, timedelta
import json
import math
from pathlib import Path
import uuid

from amazon_pages import settings
from amazon_pages.utils.live_capture import atomic_json
from amazon_pages.utils.parallel_batch import load_config, operator_stop_reason, run
from amazon_pages.utils.stage2_db import ROOT, connect


NORMAL_PAUSES = {"bounded_session_batch_finished_requires_review",
                 "bounded_parallel_batch_finished_requires_review"}


def planned_budget(hours, until=None, now=None):
    now = now or datetime.now().astimezone()
    if until:
        end = datetime.fromisoformat(until)
        if end.tzinfo is None:
            end = end.replace(tzinfo=now.tzinfo)
        seconds = (end - now).total_seconds()
    else:
        if not math.isfinite(hours):
            raise ValueError("invalid_hours")
        seconds = hours * 3600
        end = now + timedelta(seconds=seconds)
    if not 60 <= seconds <= 24 * 3600:
        raise ValueError("duration_requires_1_minute_to_24_hours")
    return seconds, end.isoformat()


def build_config(path, hours, until, max_products, reserve_gb, now=None):
    seconds, end = planned_budget(hours, until, now)
    config = load_config(path, {"budget": seconds, "limit": max_products, "min_free_gb": reserve_gb})
    # The unattended entry never grants permission to bypass an old restriction.
    if config.reviewed_pause_sha256 or config.asins_file or config.observation_seconds:
        raise ValueError("overnight_requires_fresh_targets_no_pause_bypass_or_observation")
    return config, end


def preflight(config):
    from amazon_pages.utils.commit_queue import require_no_pending_jobs
    require_no_pending_jobs(ROOT/'output/stage18')
    reason = operator_stop_reason(config)
    if reason:
        raise ValueError(reason)
    live = Path(settings.HW1_PILOT_DIR)
    if any((live / name).exists() for name in ("single_live.lock", "small_batch.lock")):
        raise ValueError("collector_lock_exists_do_not_delete")
    pause = live / "source_pause.json"
    if pause.exists() and json.loads(pause.read_text(encoding="utf-8")).get("reason") not in NORMAL_PAUSES:
        raise ValueError("restricted_source_requires_manual_review")
    with connect(options="-c default_transaction_read_only=on -c statement_timeout=60000") as conn:
        running, fetching, pending = conn.execute(
            "SELECT (SELECT count(*) FROM crawl.crawl_attempts WHERE outcome='running'),"
            "(SELECT count(*) FROM crawl.crawl_queue WHERE crawl_status='fetching'),"
            "(SELECT count(*) FROM crawl.crawl_queue WHERE crawl_status='pending' "
            "AND product_id~'^[A-Z0-9]{10}$')").fetchone()
    if running or fetching:
        raise ValueError("unfinished_acquisition_requires_review")
    if not pending:
        raise ValueError("no_fresh_pending_targets")
    return {"running": running, "fetching": fetching, "fresh_pending": pending,
            "database": "read_only_preflight_passed", "website_requests": 0}


def read_latest():
    path = ROOT / "output/stage18/latest.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def execute(config, planned_end):
    folder = ROOT / "output/overnight" / (datetime.now().strftime("%Y%m%d_%H%M%S_") + uuid.uuid4().hex[:8])
    folder.mkdir(parents=True)
    config.stop_file = str(folder / "STOP")
    record = {"run_dir": str(folder), "started_at": datetime.now().astimezone().isoformat(),
              "execution_mode": config.execution_mode,
              "planned_end": planned_end, "stop_file": config.stop_file, "state": "preflight"}
    atomic_json(folder / "effective_config.json", asdict(config))
    atomic_json(folder / "summary.json", record)
    print(json.dumps({"event": "overnight_start", **record}), flush=True)
    published = False
    try:
        record["preflight"] = preflight(config)
        remaining = (datetime.fromisoformat(planned_end) - datetime.now().astimezone()).total_seconds()
        if remaining <= 0:
            raise ValueError("planned_end_already_reached")
        config.budget = min(config.budget, remaining)
        atomic_json(folder / "effective_config.json", asdict(config))
        before = read_latest().get("batch_id")
        record["state"] = "running"
        atomic_json(folder / "summary.json", record)
        atomic_json(ROOT / "output/overnight/latest.json", record)
        published = True
        code = run(config)
        latest = read_latest()
        if latest.get("batch_id") and latest["batch_id"] != before:
            report = json.loads(Path(latest["report"]).read_text(encoding="utf-8"))
            record.update(batch_id=latest["batch_id"], report=latest["report"],
                stop_reason=report["stop_reason"], outcome_counts=report.get("outcome_counts", {}),
                acquired_products=report.get("acquired_products"),
                selected_products=report.get("selected_products"),
                cleanup_ok=not report.get("cleanup_error_type"),
                interrupted_attempts_closed=report.get("interrupted_attempts_closed", []))
            record['pending_recovery'] = report.get('pending_recovery', [])
            if 'attempt_summary' in report:
                requested = {row["asin"] for row in report['attempt_summary'] if row.get("dispatched")}
                record.update(requested_products=len(requested),
                              unrequested_products=report.get("selected_products", 0) - len(requested))
            else:
                record.update(requested_products=None, unrequested_products=None,
                              database_summary_available=False)
        record.update(state="finished", exit_code=code)
    except Exception as exc:
        # No DB/driver exception text: it could contain private connection data.
        record.update(state="failed", error_type=type(exc).__name__, exit_code=1)
        if isinstance(exc, ValueError):
            # Only our explicit, fixed preflight messages are exposed.
            record["preflight_failed"] = str(exc) if str(exc) in {
                'pipeline_commits_require_explicit_recovery',
                "operator_stop_file", "disk_space_reserve_reached", "collector_lock_exists_do_not_delete",
                "restricted_source_requires_manual_review", "unfinished_acquisition_requires_review",
                "no_fresh_pending_targets", "planned_end_already_reached"} else "invalid_configuration_or_state"
    finally:
        record["finished_at"] = datetime.now().astimezone().isoformat()
        atomic_json(folder / "summary.json", record)
        if published:
            atomic_json(ROOT / "output/overnight/latest.json", record)
    print(json.dumps({"event": "overnight_finished", **record}), flush=True)
    return record["exit_code"]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=ROOT / "scrapy/config/parallel.overnight.json")
    parser.add_argument("--hours", type=float, default=6.0)
    parser.add_argument("--until", help="Local ISO date/time, e.g. 2026-10-24T08:00")
    parser.add_argument("--max-products", type=int)
    parser.add_argument("--reserve-gb", type=float)
    parser.add_argument("--check-config", action="store_true")
    parser.add_argument("--preflight", action="store_true", help="Read-only DB check, no website or browser")
    args = parser.parse_args(argv)
    try:
        config, end = build_config(args.config, args.hours, args.until, args.max_products, args.reserve_gb)
        if args.check_config or args.preflight:
            result = {"valid": True, "planned_end": end, "config": asdict(config)}
            if args.preflight:
                result["preflight"] = preflight(config)
            print(json.dumps(result, ensure_ascii=False), flush=True)
            return 0
        return execute(config, end)
    except Exception as exc:
        print(json.dumps({"failed": type(exc).__name__, "stage": "configuration_or_preflight"}), flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
