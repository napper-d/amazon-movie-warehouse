"""Bounded one-host multiprocess coordinator reusing SessionBatchSpider."""
import argparse
import hashlib
from collections import Counter, deque
from dataclasses import asdict, dataclass, field
import json
import math
import os
from pathlib import Path
import signal
import shutil
import subprocess
import sys
import time
import uuid
from psycopg import sql

from amazon_pages import settings
from amazon_pages.utils import db
from amazon_pages.utils.live_capture import atomic_json, error_details
from amazon_pages.utils.navigation_gate import NavigationGate
from amazon_pages.utils.small_batch import utcnow
from amazon_pages.utils.stage2_db import ROOT, connect
from amazon_pages.utils.state_io import read_json, completed_chunk


@dataclass
class Config:
    backend: str = "selenium"
    workers: int = 2
    limit: int = 8
    chunk_size: int = 100
    global_interval: float = 10.0
    worker_interval: float = 0.0
    budget: float = 1200.0
    headless: bool = False
    images: bool = True
    download_timeout: float = 45.0
    retry_delay: float = 30.0
    transient_retries: int = 1
    robots_transient_retries: int = 1
    defer_unrecognized: bool = True
    deferred_limit: int = 5
    profiles_dir: str = "output/parallel_profiles"
    chrome_binary: str = ""
    chromedriver: str = ""
    user_agent: str = ""
    asins_file: str = ""
    observation_seconds: int = 0
    reviewed_pause_sha256: str = ""
    manual_wait_seconds: int = 0
    continue_automatic_click: bool = False
    defer_japan_redirect: bool = True
    defer_identity_mismatch: bool = False
    identity_mismatch_limit: int = 5
    stop_file: str = ""
    min_free_gb: float = 0.0
    long_running: bool = False
    source_health_enabled: bool = True
    long_running_policy: dict = field(default_factory=dict)
    amazoncaptcha: bool = False
    amazoncaptcha_max_operations_per_worker: int = 1
    execution_mode: str = "serial"

    def validate(self):
        if self.execution_mode not in ('serial', 'pipeline'):
            raise ValueError('invalid_execution_mode')
        if self.backend != "selenium":
            raise ValueError("only_selenium_backend_supported")
        for key, low, high in (("workers", 1, 32), ("limit", 1, 253059), ("chunk_size", 1, 200),
                              ("transient_retries", 0, 1), ("deferred_limit", 1, 200),
                              ("identity_mismatch_limit", 1, 200), ("robots_transient_retries", 0, 1),
                              ("amazoncaptcha_max_operations_per_worker", 1, 200)):
            value = getattr(self, key)
            if type(value) is not int or not low <= value <= high:
                raise ValueError("invalid_" + key)
        for key in ("global_interval", "budget", "download_timeout", "retry_delay", "worker_interval", "min_free_gb"):
            value = getattr(self, key)
            if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
                raise ValueError("invalid_" + key)
        if min(self.global_interval, self.budget, self.download_timeout) <= 0 or self.retry_delay < 15:
            raise ValueError("positive_interval_budget_timeout_and_retry_delay_at_least_15_required")
        for key in ("headless", "images", "defer_unrecognized", "defer_japan_redirect", "defer_identity_mismatch", "long_running", "source_health_enabled", "amazoncaptcha", "continue_automatic_click"):
            if type(getattr(self, key)) is not bool:
                raise ValueError("invalid_" + key)
        if self.amazoncaptcha and not self.images:
            raise ValueError('amazoncaptcha_requires_browser_images')
        if self.amazoncaptcha:
            from importlib.util import find_spec
            if find_spec('amazoncaptcha') is None:
                raise ValueError('install_requirements_captcha_before_starting')
        from amazon_pages.utils.long_running import HealthPolicy
        HealthPolicy.load(self.long_running_policy)
        for key in ("profiles_dir", "chrome_binary", "chromedriver", "user_agent", "asins_file", "stop_file"):
            if not isinstance(getattr(self, key), str):
                raise ValueError("invalid_" + key)
        if not self.profiles_dir:
            raise ValueError("profiles_dir_required")
        if type(self.observation_seconds) is not int or not 0 <= self.observation_seconds <= 600:
            raise ValueError("observation_seconds_requires_0_to_600")
        if self.observation_seconds and self.headless:
            raise ValueError("observation_requires_visible_browser")
        if type(self.manual_wait_seconds) is not int or not 0 <= self.manual_wait_seconds <= 300:
            raise ValueError("manual_wait_seconds_requires_0_to_300")
        if self.manual_wait_seconds and self.headless:
            raise ValueError("manual_wait_requires_visible_browser")
        if not isinstance(self.reviewed_pause_sha256, str) or (self.reviewed_pause_sha256 and
                (len(self.reviewed_pause_sha256) != 64 or any(c not in "0123456789abcdef" for c in self.reviewed_pause_sha256))):
            raise ValueError("reviewed_pause_requires_exact_sha256")
        return self


def load_config(path=None, overrides=None):
    values = json.loads(Path(path).read_text(encoding="utf-8-sig")) if path else {}
    if not isinstance(values, dict) or set(values) - set(Config.__dataclass_fields__):
        raise ValueError("unknown_configuration_keys")
    values.update({k: v for k, v in (overrides or {}).items() if v is not None})
    return Config(**values).validate()


def task2_path(value):
    path = Path(value).expanduser()
    return path.resolve() if path.is_absolute() else (ROOT / path).resolve()


def split_targets(asins, workers):
    """One frozen lane and one browser lifetime per worker, for the entire run."""
    return [deque([lane]) if lane else deque()
            for lane in (asins[w::workers] for w in range(workers))]


def operator_stop_reason(config):
    if config.stop_file and task2_path(config.stop_file).exists():
        return "operator_stop_file"
    if config.min_free_gb and shutil.disk_usage(ROOT).free < config.min_free_gb * 1024 ** 3:
        return "disk_space_reserve_reached"
    return None


def selected_targets(conn, config, batch):
    if config.asins_file:
        from amazon_pages.spiders.product_spider import ASIN_RE
        requested = [s.strip().upper() for s in task2_path(config.asins_file).read_text(encoding="utf-8-sig").splitlines()
                     if s.strip() and not s.lstrip().startswith("#")]
        if len(set(requested)) != len(requested) or any(not ASIN_RE.fullmatch(a) for a in requested):
            raise ValueError("manifest_requires_unique_valid_asins")
        eligible = {r[0] for r in conn.execute("SELECT product_id FROM crawl.crawl_queue WHERE product_id=ANY(%s) "
                    "AND crawl_status='pending'", (requested,))}
        return [a for a in requested if a in eligible][:config.limit]
    return [r[0] for r in conn.execute("SELECT product_id FROM crawl.crawl_queue WHERE crawl_status='pending' "
        "AND product_id~'^[A-Z0-9]{10}$' ORDER BY md5(product_id || %s),product_id LIMIT %s",
        (batch, config.limit))]


def worker_settings(config, batch, worker, out, gate_path, pause_path):
    profile = task2_path(config.profiles_dir) / worker / "profile"
    values = {"HW1_BATCH_ID": batch, "HW1_WORKER_ID": worker,
        "LOG_VERSIONS": [name for name in settings.LOG_VERSIONS if name.lower() != 'platform'],
        "HW1_EXECUTION_MODE": config.execution_mode,
        "HW1_PERSISTENT_BROWSER": True,
        "HW1_SESSION_TARGET_LIMIT": config.limit,
        "HW1_RESULT_CHUNK_SIZE": config.chunk_size,
        "HW1_NAVIGATION_GATE": str(gate_path), "HW1_SOURCE_PAUSE_PATH": str(pause_path),
        "HW1_WORKER_CAPTURE_DIR": str(out / worker / "captures"),
        "HW1_BROWSER_MONITOR_DIR": str(out / worker),
        "HW1_GLOBAL_INTERVAL": config.global_interval, "HW1_WORKER_INTERVAL": config.worker_interval,
        "HW1_BROWSER_OBSERVATION_SECONDS": config.observation_seconds,
        "HW1_BACKEND": config.backend,
        "HW1_SELENIUM_ENABLED": True, "HW1_BROWSER_HEADLESS": config.headless,
        "HW1_BROWSER_NO_SANDBOX": False, "HW1_BROWSER_DISABLE_QUIC": True,
        "HW1_BROWSER_IMAGES": config.images, "HW1_BROWSER_PROFILE": str(profile),
        "HW1_CHROME_BINARY": config.chrome_binary or settings.HW1_CHROME_BINARY,
        "HW1_CHROMEDRIVER": config.chromedriver or settings.HW1_CHROMEDRIVER,
        "HW1_CONTINUE_ONCE": config.continue_automatic_click,
        "HW1_CONTINUE_AUTOMATIC_CLICK": config.continue_automatic_click,
        "HW1_MANUAL_VERIFICATION_WAIT": bool(config.manual_wait_seconds), "HW1_MANUAL_WAIT_SECONDS": config.manual_wait_seconds,
        "CONCURRENT_REQUESTS": 1, "CONCURRENT_REQUESTS_PER_DOMAIN": 1,
        "DOWNLOAD_DELAY": 0, "AUTOTHROTTLE_ENABLED": False, "RETRY_ENABLED": False,
        "DOWNLOAD_FAIL_ON_DATALOSS": True, "COOKIES_ENABLED": False,
        "HW1_AMAZONCAPTCHA_ENABLED": config.amazoncaptcha,
        "HW1_AMAZONCAPTCHA_MAX_OPERATIONS_PER_WORKER": config.amazoncaptcha_max_operations_per_worker,
        "DOWNLOAD_TIMEOUT": config.download_timeout, "HW1_SESSION_BUDGET": config.budget,
        "HW1_DEFER_UNRECOGNIZED": config.defer_unrecognized, "HW1_DEFERRED_PAGE_LIMIT": config.deferred_limit,
        "HW1_DEFER_JAPAN_REDIRECT": config.defer_japan_redirect,
        "HW1_DEFER_IDENTITY_MISMATCH": config.defer_identity_mismatch,
        "HW1_IDENTITY_MISMATCH_LIMIT": config.identity_mismatch_limit,
        "HW1_TRANSIENT_RETRIES": config.transient_retries, "HW1_RETRY_DELAY": config.retry_delay,
        "HW1_LONG_RUNNING": config.long_running,
        "HW1_SOURCE_HEALTH_ENABLED": config.source_health_enabled,
        "HW1_ROBOTS_TRANSIENT_RETRIES": config.robots_transient_retries,
        "HW1_IDENTITY_VERSION": "prime-video-v4", "HW1_ATOMIC_WRITE_VERSION": "bounded-replace-win-shared-v2",
        "HW1_PAGE_CONDITION_VERSION": "page-conditions-v1",
        "USER_AGENT": config.user_agent or settings.USER_AGENT,
        "HW1_UA_SOURCE": "fixed configured UA; actual navigator UA sampled once at session start and cached; missing observation recorded explicitly"}
    return values


def worker_cli_settings(values):
    """Match Scrapy's CLI readers: dictionaries use JSON, lists use commas."""
    arguments = []
    for key, value in values.items():
        if isinstance(value, dict):
            encoded = json.dumps(value)
        elif isinstance(value, (list, tuple)):
            encoded = ','.join(str(item) for item in value)
        else:
            encoded = str(value)
        arguments.extend(['-s', f'{key}={encoded}'])
    return arguments


def reconcile_running(conn, batch, schema="crawl"):
    """Only after all owned children exit. Preserve failed attempt history, never refetch."""
    rows = conn.execute(sql.SQL("SELECT attempt_id,import_metadata FROM {} WHERE outcome='running' "
                        "AND import_metadata->'request_config'->>'HW1_BATCH_ID'=%s FOR UPDATE").format(
                            sql.Identifier(schema, "crawl_attempts")), (batch,)).fetchall()
    repaired = []
    for attempt_id, meta in rows:
        if meta.get('request_config', {}).get('HW1_EXECUTION_MODE') == 'pipeline' and meta.get('run_dir'):
            job_path = Path(meta['run_dir'])/'commit_job.json'
            if job_path.exists():
                repaired.append({'attempt_id': attempt_id, 'pending_recovery': True, 'run_dir': meta['run_dir']})
                continue
        dispatched = meta.get("product_request_dispatched") is True
        known = {}
        # Recover only recorded HTTP metadata, never fabricate an empty page.
        # Saved but unregistered bodies remain in run_dir for explicit review.
        if meta.get("run_dir"):
            try:
                journals = list(Path(meta["run_dir"]).glob("*_browser.json")) + list(Path(meta["run_dir"]).glob("*_http.json"))
                for file in sorted(journals, reverse=True):
                    browser = json.loads(file.read_text(encoding="utf-8"))
                    candidate = browser.get("final_document", {})
                    if candidate.get("status") is not None and "/robots.txt" not in candidate.get("url", ""):
                        known = candidate
                        break
            except (OSError, ValueError):
                known = {}
        db.finish_live_pilot(conn, attempt_id=attempt_id, outcome="interrupted",
            queue_status="manual_review" if dispatched else meta.get("previous_queue", {}).get("crawl_status", "pending"),
            reason="parallel_child_exited_before_commit; inspect run_dir=" + meta.get("run_dir", ""), schema=schema,
            http_status=known.get("status"), final_url=known.get("url"))
        repaired.append({"attempt_id": attempt_id, "dispatched": dispatched, "run_dir": meta.get("run_dir"),
                         "known_http_status": known.get("status"), "unregistered_files_require_review": bool(meta.get("run_dir"))})
    return repaired


def terminate_tree(process):
    """Only the owned worker tree; includes Windows venv Python launchers."""
    if process.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
    else:
        os.killpg(process.pid, signal.SIGTERM)
    try:
        process.wait(timeout=15)
    except subprocess.TimeoutExpired:
        if os.name != "nt":
            os.killpg(process.pid, signal.SIGKILL)
        process.wait(timeout=15)


def run(config, *, report_out=None):
    config.validate()
    from amazon_pages.utils.commit_queue import require_no_pending_jobs, recovery_required
    require_no_pending_jobs(ROOT/'output/stage18')
    control_reason = operator_stop_reason(config)
    if control_reason:
        raise ValueError(control_reason)
    live = Path(settings.HW1_PILOT_DIR)
    live.mkdir(parents=True, exist_ok=True)
    if (live / "single_live.lock").exists():
        raise ValueError("single_pilot_running")
    batch = "parallel_" + uuid.uuid4().hex
    out = ROOT / "output/stage18" / batch
    out.mkdir(parents=True)
    lock, pause = live / "small_batch.lock", live / "source_pause.json"
    with os.fdopen(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY), "w", encoding="utf-8") as stream:
        stream.write(batch)
    report = {"batch_id": batch, "started_at": utcnow(), "config": asdict(config), "chunks": [],
              "dom_audit": "skipped_by_user_request", "completed_attempts": 0, "stop_reason": "starting"}
    if config.execution_mode == 'pipeline':
        from amazon_pages.utils.windows_support import process_identity
        report['process_registry'] = [process_identity(os.getpid())]
    gate, guard, active, lanes = None, None, {}, []
    started = time.monotonic()
    signal_stop = []
    old_handlers = {}
    def request_stop(signum, frame):
        signal_stop.append(signum)
    cleanup_ok = False
    try:
        # This database-wide coordinator lock also prevents two separate project
        # copies from silently multiplying the source rate. No schema migration.
        guard = connect(autocommit=True)
        if not guard.execute("SELECT pg_try_advisory_lock(204182,18)").fetchone()[0]:
            raise ValueError("another_parallel_coordinator_owns_database")
        if pause.exists():
            previous = read_json(pause)
            pause_hash = hashlib.sha256(pause.read_bytes()).hexdigest()
            reviewed = bool(config.reviewed_pause_sha256 and config.reviewed_pause_sha256 == pause_hash)
            if config.reviewed_pause_sha256 and not reviewed:
                raise ValueError("reviewed_pause_changed")
            if not reviewed and previous.get("reason") not in ("bounded_session_batch_finished_requires_review", "bounded_parallel_batch_finished_requires_review"):
                raise ValueError("restricted_source_requires_review_do_not_delete_pause")
            atomic_json(out / "previous_source_pause.json", previous)
            if reviewed:
                atomic_json(out / "pause_review.json", {"reviewed_pause_sha256": pause_hash,
                    "reviewed_at": utcnow(), "authorization": "operator explicitly supplied hash of reviewed pause for this bounded run"})
        with connect(options="-c default_transaction_read_only=on -c statement_timeout=60000") as conn:
            if conn.execute("SELECT count(*) FROM crawl.crawl_attempts WHERE outcome='running'").fetchone()[0]:
                raise ValueError("existing_running_attempt_requires_review")
            asins = selected_targets(conn, config, batch)
            if not asins:
                raise ValueError("no_fresh_pending_targets")
            report["before_counts"] = dict(zip(("queue", "attempts", "evidence", "fields"), conn.execute(
                "SELECT (SELECT count(*) FROM crawl.crawl_queue),(SELECT count(*) FROM crawl.crawl_attempts),"
                "(SELECT count(*) FROM crawl.page_evidence),(SELECT count(*) FROM crawl.page_fields)").fetchone()))
        lanes = split_targets(asins, config.workers)
        report.update(selected_asins=asins, selected_products=len(asins), stop_reason="running")
        atomic_json(out / "manifest.json", {"batch_id": batch, "asins": asins,
            "worker_chunks": {f"worker_{i+1:02d}": list(lane) for i, lane in enumerate(lanes)}})
        atomic_json(out / "effective_config.json", asdict(config))
        gate = NavigationGate.create(out / "navigation.sqlite3", config.global_interval, config.budget)
        if config.long_running:
            gate.configure_long_running(config.long_running_policy,
                                        str(task2_path(config.stop_file)) if config.stop_file else '',
                                        enabled=config.source_health_enabled)
        pause.unlink(missing_ok=True)
        atomic_json(ROOT / "output/stage18/latest.json", {"batch_id": batch, "report": str(out / "report.json")})
        atomic_json(out / "report.json", report)
        for sig in (signal.SIGINT, signal.SIGTERM):
            old_handlers[sig] = signal.signal(sig, request_stop)
        print(json.dumps({"event": "parallel_start", "batch_id": batch, "backend": config.backend, "workers": config.workers,
                          "execution_mode": config.execution_mode,
                          "selected": len(asins), "global_interval": config.global_interval}), flush=True)
        sequence = [0] * config.workers
        stopping_since = None
        last_guard_check = 0
        last_health_check = 0
        control_reason = None
        while active or any(lanes):
            if time.monotonic() - last_health_check >= 15:
                control_reason = operator_stop_reason(config)
                source_health = gate.health() if config.long_running and config.source_health_enabled else None
                atomic_json(out / "status.json", {"batch_id": batch, "updated_at": utcnow(),
                    "execution_mode": config.execution_mode,
                    "state": "stopping" if stopping_since or control_reason else (
                        source_health['state'] if source_health else "running"),
                    "elapsed_seconds": time.monotonic() - started,
                    "selected_products": len(asins), "finished_chunks": len(report["chunks"]),
                    "attempts_in_finished_chunks": report["completed_attempts"],
                    "active_chunks": [str(value[2]) for value in active.values()],
                    "stop_reason": control_reason or report["stop_reason"], "source_health": source_health})
                last_health_check = time.monotonic()
            # Stop files are cheap to check and should not wait for a health tick.
            if config.stop_file and task2_path(config.stop_file).exists():
                control_reason = "operator_stop_file"
            # A lost database guard must stop dispatch rather than run uncoordinated.
            if time.monotonic() - last_guard_check >= 30:
                guard.execute("SELECT 1")
                last_guard_check = time.monotonic()
            health_stopped = gate.health()['stopped'] if config.long_running and config.source_health_enabled else None
            if signal_stop or control_reason or health_stopped or time.monotonic() - started >= config.budget or pause.exists():
                reason = "user_signal" if signal_stop else (control_reason or health_stopped or ("source_paused" if pause.exists() else "wall_budget_exhausted"))
                gate.stop(reason)
                if not stopping_since:
                    report["stop_reason"] = (read_json(pause).get("reason", reason)
                                             if pause.exists() else reason)
                if not pause.exists():
                    atomic_json(pause, {"origin": "www.amazon.com", "reason": reason, "batch_id": batch, "paused_at": utcnow()})
                stopping_since = stopping_since or time.monotonic()
            if not stopping_since:
                for i, lane in enumerate(lanes):
                    if i in active or not lane:
                        continue
                    if config.stop_file and task2_path(config.stop_file).exists():
                        break
                    sequence[i] += 1
                    worker = f"worker_{i+1:02d}"
                    chunk = out / worker / f"chunk_{sequence[i]:05d}"
                    chunk.mkdir(parents=True)
                    targets = lane.popleft()
                    (chunk / "asins.txt").write_text("\n".join(targets) + "\n", encoding="utf-8")
                    values = worker_settings(config, batch, worker, out, Path(gate.path), pause)
                    values["LOG_FILE"] = str(chunk / "spider.log")
                    from amazon_pages.utils.python_runtime import child_python
                    command = [child_python(), "-m", "scrapy", "crawl", "session_batch", "-a",
                        "asins_file=" + str(chunk / "asins.txt"), "-a", "batch_dir=" + str(chunk)]
                    command.extend(worker_cli_settings(values))
                    stream = (chunk / "console.txt").open("w", encoding="utf-8")
                    if config.execution_mode == 'pipeline':
                        atomic_json(chunk/'launch_intent.json', {'at':utcnow(), 'batch_id':batch})
                    try:
                        process = subprocess.Popen(command, cwd=ROOT / "scrapy/amazon_pages", stdout=stream,
                            stderr=subprocess.STDOUT, start_new_session=(os.name != "nt"),
                            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
                        active[i] = (process, stream, chunk, targets)
                        if config.execution_mode == 'pipeline':
                            identity = process_identity(process.pid)
                            atomic_json(chunk/'process.json', {'identity':identity, 'observed_exited':identity is None})
                            if identity is not None:
                                report['process_registry'].append(identity)
                            atomic_json(out/'report.json', report)
                    except BaseException:
                        stream.close()
                        raise
                    active[i] = (process, stream, chunk, targets)
            changed = False
            for i, (process, stream, chunk, targets) in list(active.items()):
                if process.poll() is None:
                    if stopping_since and time.monotonic() - stopping_since > max(120, config.download_timeout + 75) + config.observation_seconds + config.manual_wait_seconds:
                        terminate_tree(process)
                    continue
                stream.close()
                del active[i]
                collection, reason, worker_failure = completed_chunk(chunk, process.returncode, targets)
                results = collection.get("results", [])
                # Results are checkpointed inside the persistent worker;
                # the coordinator reads the complete lane only at exit.
                report["completed_attempts"] += len(results)
                report.setdefault("japan_redirect_asins", []).extend(collection.get("japan_redirect_asins", []))
                report.setdefault("identity_mismatch_asins", []).extend(collection.get("identity_mismatch_asins", []))
                report["chunks"].append({"worker_id": f"worker_{i+1:02d}", "directory": str(chunk),
                    "pid": process.pid, "returncode": process.returncode, "stop_reason": reason,
                    "reported_stop_reason": collection.get('stop_reason'), "worker_failure": worker_failure,
                    "target_count": len(targets), "attempt_count": len(results)})
                print(json.dumps({"event": "parallel_chunk_finished", "worker": i + 1, "attempts": len(results),
                                  "returncode": process.returncode, "reason": reason}), flush=True)
                if process.returncode or reason != "selected_products_completed":
                    gate.stop(reason)
                    if not pause.exists():
                        atomic_json(pause, {"origin": "www.amazon.com", "reason": reason, "batch_id": batch, "paused_at": utcnow()})
                    if not stopping_since:
                        report["stop_reason"] = reason
                    stopping_since = stopping_since or time.monotonic()
                changed = True
            if changed:
                atomic_json(out / "report.json", report)
            if stopping_since and not active:
                break
            time.sleep(0.2)
        if not stopping_since:
            report["stop_reason"] = "selected_products_completed"
    except BaseException as exc:
        report.update(error_type=type(exc).__name__, error_details=error_details(exc), stop_reason="coordinator_failure")
        if gate:
            gate.stop("coordinator_failure")
    finally:
        try:
            # Signal the gate first; allow in-flight requests to save evidence.
            if gate:
                gate.stop("coordinator_closing")
            if active:
                atomic_json(pause, {"origin": "www.amazon.com", "reason": "coordinator_interrupted", "batch_id": batch, "paused_at": utcnow()})
            for process, stream, chunk, targets in active.values():
                try:
                    process.wait(timeout=max(120, config.download_timeout + 75) + config.observation_seconds + config.manual_wait_seconds)
                except subprocess.TimeoutExpired:
                    terminate_tree(process)
                finally:
                    stream.close()
            with connect() as conn:
                report["interrupted_attempts_closed"] = reconcile_running(conn, batch)
                rows = conn.execute("SELECT a.attempt_id,a.product_id,a.outcome,a.http_status,a.import_metadata "
                    "FROM crawl.crawl_attempts a WHERE import_metadata->'request_config'->>'HW1_BATCH_ID'=%s "
                    "ORDER BY attempt_id", (batch,)).fetchall()
                report["attempt_summary"] = [{"attempt_id": a, "asin": b, "outcome": c, "http_status": d,
                    "dispatched": e.get("product_request_dispatched", False)} for a, b, c, d, e in rows]
                report['attempts_reported_by_chunks'] = report['completed_attempts']
                report['completed_attempts'] = len(rows)
                report['chunk_attempt_count_matches_database'] = report['attempts_reported_by_chunks'] == len(rows)
                report["target_states"] = [r[0] for r in conn.execute("SELECT row_to_json(q) FROM crawl.crawl_queue q "
                    "WHERE product_id=ANY(%s) ORDER BY product_id", (report.get("selected_asins", []),))]
                report["evidence"] = [r[0] for r in conn.execute("SELECT row_to_json(e) FROM (SELECT e.evidence_id,e.attempt_id,"
                    "e.product_id,e.http_status,e.storage_path,encode(e.content_sha256,'hex') AS content_sha256 "
                    "FROM crawl.page_evidence e JOIN crawl.crawl_attempts a USING(attempt_id) "
                    "WHERE a.import_metadata->'request_config'->>'HW1_BATCH_ID'=%s ORDER BY e.evidence_id) e", (batch,))]
                report["after_counts"] = dict(zip(("queue", "attempts", "evidence", "fields"), conn.execute(
                    "SELECT (SELECT count(*) FROM crawl.crawl_queue),(SELECT count(*) FROM crawl.crawl_attempts),"
                    "(SELECT count(*) FROM crawl.page_evidence),(SELECT count(*) FROM crawl.page_fields)").fetchone()))
            report['pending_recovery'] = [str(p) for p in recovery_required(out)]
            for item in report['interrupted_attempts_closed']:
                if item.get('pending_recovery'):
                    path = str(Path(item['run_dir'])/'commit_job.json')
                    if path not in report['pending_recovery']:
                        report['pending_recovery'].append(path)
            cleanup_ok = not report['pending_recovery']
            if report['pending_recovery']:
                report['cleanup_error_type'] = 'PipelineRecoveryRequired'
            if gate:
                report["navigation_gate"] = gate.summary()
            if not pause.exists() and gate:
                atomic_json(pause, {"origin": "www.amazon.com", "reason": "bounded_parallel_batch_finished_requires_review",
                    "batch_id": batch, "paused_at": utcnow()})
        except BaseException as exc:
            report["cleanup_error_type"] = type(exc).__name__
            report["cleanup_error_details"] = error_details(exc)
        finally:
            if guard:
                guard.close()
            for sig, handler in old_handlers.items():
                signal.signal(sig, handler)
            report.update(finished_at=utcnow(), duration_seconds=time.monotonic() - started,
                database_summary_available=('attempt_summary' in report and 'evidence' in report),
                acquired_products=(len({e["product_id"] for e in report['evidence']}) if 'evidence' in report else None),
                outcome_counts=(dict(Counter(r["outcome"] for r in report['attempt_summary'])) if 'attempt_summary' in report else None))
            atomic_json(out / "report.json", report)
            atomic_json(out / "status.json", {"batch_id": batch, "updated_at": utcnow(), "state": "finished",
                "stop_reason": report["stop_reason"], "duration_seconds": report["duration_seconds"],
                "outcome_counts": report["outcome_counts"], "report": str(out / "report.json"),
                "cleanup_ok": cleanup_ok,
                "execution_mode": config.execution_mode, "pending_recovery": report.get('pending_recovery', []),
                "source_health": report.get('navigation_gate', {}).get('source_health')})
            if cleanup_ok:
                lock.unlink(missing_ok=True)
    if report_out is not None:
        report_out.update(report)
    print(json.dumps({k: report.get(k) for k in ("batch_id", "stop_reason", "duration_seconds", "outcome_counts", "error_type", "cleanup_error_type")}), flush=True)
    if report.get("error_type") or report.get("cleanup_error_type") or report["stop_reason"] != "selected_products_completed":
        return 1
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--check-config", action="store_true", help="validate only; no browser, network or database")
    parser.add_argument("--backend", choices=("selenium",))
    parser.add_argument('--execution-mode', choices=('serial','pipeline'))
    for key, kind in (("workers", int), ("limit", int), ("chunk_size", int), ("global_interval", float),
                      ("worker_interval", float), ("budget", float), ("chrome_binary", str), ("chromedriver", str),
                      ("profiles_dir", str), ("asins_file", str)):
        parser.add_argument("--" + key.replace("_", "-"), type=kind)
    parser.add_argument("--observation-seconds", type=int)
    parser.add_argument("--reviewed-pause-sha256")
    parser.add_argument("--manual-wait-seconds", type=int)
    parser.add_argument("--continue-automatic-click", action=argparse.BooleanOptionalAction, default=None)
    parser.add_argument("--headless", action=argparse.BooleanOptionalAction, default=None)
    parser.add_argument("--amazoncaptcha", action=argparse.BooleanOptionalAction, default=None)
    parser.add_argument("--defer-identity-mismatch", action=argparse.BooleanOptionalAction, default=None)
    parser.add_argument("--identity-mismatch-limit", type=int)
    parser.add_argument("--robots-transient-retries", type=int)
    args = vars(parser.parse_args())
    config_path, check = args.pop("config"), args.pop("check_config")
    try:
        config = load_config(config_path, args)
        if check:
            print(json.dumps({"valid": True, "config": asdict(config)}, ensure_ascii=False))
            return 0
        return run(config)
    except Exception as exc:
        # Never print exception messages: drivers/DB exceptions may contain secrets.
        print(json.dumps({"failed": type(exc).__name__}), flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
