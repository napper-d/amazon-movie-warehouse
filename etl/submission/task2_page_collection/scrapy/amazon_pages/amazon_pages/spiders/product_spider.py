"""任务 2 产品页采集 spider。

用法（见 task2_page_collection/scrapy/README.md）：
  scrapy crawl product -a asin=B003AI2VGA
  scrapy crawl product -a asins_file=batches/phase2_50.txt
  product/live requires one explicit ASIN; session_batch is the separately
  guarded frozen-file entry for up to 200 serial products in one browser.
"""

from __future__ import annotations

import datetime as dt
import re
import os
import uuid
from urllib.parse import urlsplit
from pathlib import Path

import scrapy
from scrapy.exceptions import CloseSpider

from amazon_pages.utils import db, detect, urlforge
from amazon_pages.utils.local_snapshot_import import import_manifest
from amazon_pages.utils.live_capture import PilotCapture, atomic_json

UTC = dt.timezone.utc

# 标准 ASIN：10 位大写字母/数字
ASIN_RE = re.compile(r"^[A-Z0-9]{10}$")


class ProductSpider(scrapy.Spider):
    name = "product"

    def __init__(self, asin=None, asins_file=None, route="live", *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.asin = asin
        self.asins_file = asins_file
        self.route = (route or "live").strip().lower()
        self.dsn = ""
        self.run_id = ""
        self.resolver_version = ""
        self.base_url = ""
        self.max_attempts = 5
        self._processed = 0
        self.capture = None
        self.pilot_lock = None

    # ------------------------------------------------------------------
    # 批次认领
    # Scrapy 2.13+ 使用 async def start()；本地 DB 调用为同步短操作，直接内联。
    # ------------------------------------------------------------------
    async def start(self):
        settings = self.settings
        if settings.get('HW1_EXECUTION_MODE', 'serial') not in ('serial', 'pipeline'):
            raise CloseSpider('invalid_execution_mode')
        if settings.get('HW1_EXECUTION_MODE', 'serial') == 'pipeline' and self.name != 'session_batch':
            raise CloseSpider('pipeline_requires_session_batch')
        self.dsn = db.build_dsn(settings)
        if not self.dsn:
            self.logger.critical(
                "缺少数据库连接：复制 task2_page_collection/scrapy/.env.example 为 .env 并填 HW1_DB_*"
            )
            raise CloseSpider("missing_db_dsn")

        self.run_id = f"crawl_{dt.datetime.now(UTC):%Y%m%d_%H%M%S}"
        self.resolver_version = settings.get("HW1_RESOLVER_VERSION", "t2-r0.1")
        self.base_url = settings.get("HW1_BASE_URL", "https://www.amazon.com")
        self.max_attempts = settings.getint("HW1_MAX_ATTEMPTS", 5)
        self.snapshot_dir = Path(settings["HW1_SNAPSHOT_DIR"])

        # Local import never claims/fetches a network batch, resumes stale tasks,
        # synthesizes an HTTP 200, or runs the network item pipelines.
        if self.route == "snapshot":
            targets = ([self.asin.strip().upper()] if self.asin else
                       self._load_asins_file(Path(self.asins_file)) if self.asins_file else [])
            if not targets:
                raise CloseSpider("snapshot_requires_explicit_asin_or_file")
            for target in dict.fromkeys(targets):
                try:
                    with db.get_pool(self.dsn).connection() as conn:
                        result = import_manifest(conn, snapshot_dir=self.snapshot_dir, asin=target)
                except Exception as exc:
                    self.logger.error("local import failed asin=%s error_type=%s", target, type(exc).__name__)
                    raise CloseSpider("local_import_failed") from None
                self.logger.info("local import asin=%s result=%s", target, result)
                if result["outcome"] != "success":
                    raise CloseSpider("local_import_requires_review")
            return

        if not settings.getbool("HW1_SELENIUM_ENABLED"):
            raise CloseSpider("live_collection_requires_selenium")
        for request in self._start_pilot():
            yield request

    def _load_asins_file(self, path: Path) -> list[str]:
        out: list[str] = []
        for lineno, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            line = raw.strip().upper()
            if not line or line.startswith("#"):
                continue
            if not ASIN_RE.match(line):
                self.logger.warning("asins_file 第 %d 行不是合法 ASIN：%r", lineno, line)
                continue
            out.append(line)
        return out

    # ------------------------------------------------------------------
    # 路线映射与快照接入（路线 B）
    # ------------------------------------------------------------------
    @property
    def _source_route(self) -> str:
        return {
            "live": "route_a_live",
            "snapshot": "route_b_wayback",
            "teacher": "route_c_teacher",
        }.get(self.route, "route_a_live")

    def _start_pilot(self):
        if self.route != "live" or not self.asin or self.asins_file:
            raise CloseSpider("live_pilot_requires_one_explicit_asin")
        asin = self.asin.strip().upper()
        if not ASIN_RE.fullmatch(asin):
            raise CloseSpider("invalid_asin")
        if self.settings.getbool("RETRY_ENABLED") or not self.settings.getbool("ROBOTSTXT_OBEY"):
            raise CloseSpider("pilot_requires_no_retry_and_robots_obey")
        coordinated = bool(self.settings.get("HW1_NAVIGATION_GATE"))
        if self.settings.getint("CONCURRENT_REQUESTS") != 1 or (not coordinated and self.settings.getfloat("DOWNLOAD_DELAY") < 10):
            raise CloseSpider("pilot_requires_single_concurrency_and_conservative_delay")
        batch_lock = Path(self.settings["HW1_PILOT_DIR"]) / "small_batch.lock"
        if coordinated and (not self.settings.get("HW1_WORKER_ID") or not batch_lock.exists()
                or not Path(self.settings["HW1_NAVIGATION_GATE"]).is_file()):
            raise CloseSpider("parallel_worker_requires_coordinator")
        if batch_lock.exists() and batch_lock.read_text(encoding="utf-8").strip() != self.settings.get("HW1_BATCH_ID"):
            raise CloseSpider("another_small_batch_owns_source")
        self.run_id = "pilot_" + uuid.uuid4().hex
        url = urlforge.build_candidate_url(asin, self.base_url)
        self.capture = PilotCapture(self.settings.get("HW1_WORKER_CAPTURE_DIR") or self.settings["HW1_PILOT_DIR"],
                                    self.run_id, url, self.settings["USER_AGENT"])
        if self.settings.get("HW1_SOURCE_PAUSE_PATH"):
            self.capture.pause_path = Path(self.settings["HW1_SOURCE_PAUSE_PATH"])
        self.capture.navigation_gate = self.settings.get("HW1_NAVIGATION_GATE")
        self.capture.workflow_retry_limit = (min(1, self.settings.getint("HW1_TRANSIENT_RETRIES", 0))
            if getattr(self, "supports_workflow_retry", False) else 0)
        self.capture.retry_index = getattr(self, "retry_index", 0)
        try:
            self.capture.check_pause()
            lock = self.capture.root / "single_live.lock"
            descriptor = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            self.pilot_lock = lock
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                stream.write(self.run_id)
        except (ValueError, FileExistsError) as exc:
            self.capture.summary(outcome="not_started", error_type=type(exc).__name__)
            self.capture.closed = True
            raise CloseSpider("source_paused_or_pilot_already_running") from None
        keys = ("HW1_BACKEND", "HW1_EXECUTION_MODE", "LOG_VERSIONS", "DOWNLOAD_FAIL_ON_DATALOSS", "USER_AGENT", "HW1_UA_SOURCE", "DEFAULT_REQUEST_HEADERS", "ROBOTSTXT_OBEY",
                "ROBOTSTXT_PARSER", "CONCURRENT_REQUESTS", "CONCURRENT_REQUESTS_PER_DOMAIN",
                "DOWNLOAD_DELAY", "DOWNLOAD_DELAY_JITTER", "REMOTE_CONTROL_ENABLED", "AUTOTHROTTLE_ENABLED",
                "AUTOTHROTTLE_START_DELAY", "AUTOTHROTTLE_MAX_DELAY", "AUTOTHROTTLE_TARGET_CONCURRENCY",
                "DOWNLOAD_TIMEOUT", "RETRY_ENABLED", "HTTPCACHE_ENABLED", "COOKIES_ENABLED", "REDIRECT_MAX_TIMES", "HW1_BATCH_ID",
                "HW1_DEFER_UNRECOGNIZED", "HW1_DEFERRED_PAGE_LIMIT", "HW1_SESSION_BUDGET",
                "HW1_BROWSER_COMMAND_TIMEOUT", "HW1_BROWSER_SCRIPT_TIMEOUT",
                "HW1_ATOMIC_WRITE_VERSION", "HW1_STORAGE_REPAIR_REVIEWED", "HW1_IDENTITY_VERSION", "HW1_PAGE_CONDITION_VERSION",
                "HW1_SELENIUM_ENABLED", "HW1_BROWSER_HEADLESS", "HW1_CHROME_BINARY", "HW1_BROWSER_PROFILE",
                "HW1_CONTINUE_ONCE", "HW1_AMAZONCAPTCHA_ENABLED", "HW1_AMAZONCAPTCHA_MAX_OPERATIONS_PER_WORKER",
                "HW1_MANUAL_WAIT_SECONDS", "HW1_BROWSER_IMAGES", "HW1_REVIEWED_RETRY_ATTEMPT",
                "HW1_BROWSER_DISABLE_QUIC", "HW1_BROWSER_PAGE_LOAD_STRATEGY", "HW1_TRANSIENT_RETRIES", "HW1_RETRY_DELAY",
                "HW1_NAVIGATION_GATE", "HW1_WORKER_ID", "HW1_WORKER_INTERVAL", "HW1_GLOBAL_INTERVAL", "HW1_LONG_RUNNING",
                "HW1_BROWSER_OBSERVATION_SECONDS", "HW1_MANUAL_VERIFICATION_WAIT", "HW1_DEFER_JAPAN_REDIRECT")
        actual = {key: self.settings.get(key) for key in keys}
        actual["DEFAULT_REQUEST_HEADERS"] = self.settings.getdict("DEFAULT_REQUEST_HEADERS")
        actual.update(run_id=self.run_id, asin=asin, target_url=url, mode="single_page_no_automatic_retry")
        actual["HW1_CONTINUE_AUTOMATIC_CLICK"] = self.settings.getbool("HW1_CONTINUE_AUTOMATIC_CLICK", True)
        if self.settings.getbool("HW1_SELENIUM_ENABLED"):
            actual.update(browser_cookies="enabled_in_dedicated_profile", browser_http_cache=False,
                delay_scope="top_level_navigation; browser_subresources_not_individually_throttled",
                browser_throttle="explicit_navigation_delay; Scrapy AutoThrottle does not control browser transport",
                browser_no_sandbox=self.settings.getbool("HW1_BROWSER_NO_SANDBOX"))
        atomic_json(self.capture.run_dir / "effective_settings.json", actual)
        try:
            with db.get_pool(self.dsn).connection() as conn:
                self.capture.attempt_id = db.begin_live_pilot(conn, asin=asin, run_id=self.run_id, url=url,
                    metadata={"run_dir": str(self.capture.run_dir), "product_request_dispatched": False,
                              "reviewed_retry_of_attempt": getattr(self, "reviewed_retry_attempt", self.settings.getint("HW1_REVIEWED_RETRY_ATTEMPT", 0)),
                              "retry_index": getattr(self, "retry_index", 0),
                              "storage_repair_reviewed": self.settings.getbool("HW1_STORAGE_REPAIR_REVIEWED", False),
                              "request_config": actual})
        except Exception as exc:
            self.capture.summary(outcome="not_started", error_type=type(exc).__name__)
            self.capture.closed = True
            raise CloseSpider("db_preflight_failed") from None
        if self.capture.attempt_id is None:
            self.capture.summary(outcome="not_eligible", claimed=0)
            self.capture.closed = True
            return
        self.logger.info("single pilot asin=%s attempt_id=%s evidence_dir=%s", asin, self.capture.attempt_id, self.capture.run_dir)
        yield scrapy.Request(url, callback=self.parse_page, errback=self.on_error,
                             dont_filter=bool(getattr(self, "retry_index", 0)),
                             meta={"asin": asin, "dont_retry": True})

    def parse_page(self, response):
        self._finish(response, detect.inspect(response))

    def _finish(self, response, identity):
        if self.capture.closed:
            return
        from amazon_pages.utils.acquisition_commit import evidence_for, commit_result
        evidence = evidence_for(self.capture, response, identity)
        try:
            receipt = commit_result(self.dsn, self.capture.attempt_id, identity, evidence)
            evidence_id = receipt['evidence_id']
        except Exception as exc:
            self.capture.summary(outcome="error_dbwrite", database_committed=False,
                                 error_type=type(exc).__name__, response_evidence=evidence)
            # Keep the saved response and explanatory journal; no network retry.
            try:
                with db.get_pool(self.dsn).connection() as conn:
                    db.finish_live_pilot(conn, attempt_id=self.capture.attempt_id, outcome="error_dbwrite",
                                         queue_status="error_dbwrite", reason=type(exc).__name__)
                self.capture.closed = True
            except Exception:
                self.logger.error("database unavailable; inspect pending pilot journal %s", self.capture.run_dir)
            raise CloseSpider("dbwrite_failed") from None
        # Commit succeeded. A subsequent local journal failure must never
        # overwrite the committed success/404 as a database write failure.
        self.capture.closed = True
        self.capture.summary(outcome=identity["outcome"], queue_status=identity["queue_status"],
                             evidence_id=evidence_id, identity=identity, database_committed=True,
                             execution_mode=self.settings.get('HW1_EXECUTION_MODE','serial'), persistence=receipt)
        self.logger.info("pilot outcome=%s evidence_id=%s", identity["outcome"], evidence_id)

    def on_error(self, failure):
        response = getattr(failure.value, "response", None)
        if response is not None:
            identity = detect.inspect(response)
            reason = getattr(failure.value, "reason", "response_error")
            if reason == "restricted_or_login_response":
                identity.update(page_kind="blocked", outcome="restricted_access", queue_status="manual_review", reason=reason)
            elif reason == "redirect_outside_selected_source":
                identity.update(page_kind="identity_mismatch", outcome="identity_mismatch", queue_status="manual_review", reason=reason)
            elif reason == "japan_product_redirect_deferred":
                from amazon_pages.utils.japan_redirect import classify_japan_redirect
                reviewed = (classify_japan_redirect(response, self.capture.origin, identity)
                            if self.settings.getbool("HW1_DEFER_JAPAN_REDIRECT", False) else None)
                if reviewed:
                    identity = reviewed
                else:
                    self.capture.pause("unverified_japan_redirect")
                    identity.update(page_kind="identity_mismatch", outcome="identity_mismatch",
                                    queue_status="manual_review", reason="unverified_japan_redirect")
            self._finish(response, identity)
            return
        name = type(failure.value).__name__
        text = str(failure.value).lower()
        if name == "CaptchaEvidenceError":
            outcome, state, reason = "error_dbwrite", "error_dbwrite", "captcha_intermediate_evidence_commit_failed"
        elif name == "CaptchaStorageError":
            outcome, state, reason = "error_storage", "error_storage", "captcha_local_storage_failed"
        elif name == "ManualVerificationStopped":
            outcome, state, reason = "restricted_access", "manual_review", "manual_verification_not_completed"
        elif name == "SourcePausedError":
            dispatched = getattr(self.capture, "product_dispatched", False)
            outcome, state, reason = "interrupted", "manual_review" if dispatched else "pending", "shared_source_paused"
        elif self.capture.robots and self.capture.robots.get("allowed_for_target") is False:
            outcome, state, reason = "robots_forbidden", "robots_blocked", "current_robots_disallow_target"
        elif "timeout" in name.lower() or isinstance(failure.value, TimeoutError):
            outcome, state, reason = "timeout", "timeout_error", name
        elif name in ("NoSuchElementException", "ElementClickInterceptedException", "StaleElementReferenceException"):
            outcome, state, reason = "browser_interaction_error", "manual_review", name
        elif "robots" in text or self.capture.pause_path.exists():
            outcome, state, reason = "robots_unavailable", "manual_review", "robots_not_verified_or_source_paused"
        elif name == "BrowserStatusUnavailable":
            outcome, state, reason = "network_error", "http_error", name
        elif isinstance(failure.value, OSError):
            outcome, state, reason = "error_storage", "error_storage", name
        else:
            outcome, state, reason = "network_error", "http_error", name
        from amazon_pages.utils.live_capture import error_details
        self.capture.event(event="request_failed", outcome=outcome, error_type=name,
                           error_details=error_details(failure.value))
        failed_request = getattr(failure, 'request', None)
        browser = failed_request.meta.get('browser_capture', {}) if failed_request is not None else {}
        diagnostic = {'error_type': name, 'browser_error_code': browser.get('browser_error_code'),
            'document_network_errors': [entry.get('errorText', '').removeprefix('net::')
                for entry in browser.get('network_failures', [])
                if entry.get('type') == 'Document' and not entry.get('blockedReason') and not entry.get('canceled')]}
        self._finish(None, {"outcome": outcome, "queue_status": state, "reason": reason,
            "failure_diagnostic": diagnostic,
            "known_http_status": getattr(failure.value, "http_status", None),
            "known_final_url": getattr(failure.value, "final_url", None)})

    def closed(self, reason):
        try:
            if self.capture is not None and not self.capture.closed and not getattr(self.capture, "commit_pending", False) and self.capture.attempt_id:
                dispatched = (getattr(self.capture, "product_dispatched", False) if self.settings.get("HW1_NAVIGATION_GATE")
                              else any(r["kind"] == "product" for r in self.capture.exchanges))
                self._finish(None, {"outcome": "interrupted", "queue_status": "manual_review" if dispatched else "pending",
                                    "reason": "spider_closed:" + reason})
        finally:
            if self.pilot_lock is not None:
                self.pilot_lock.unlink(missing_ok=True)
            self.logger.info("run_id=%s closed reason=%s", self.run_id, reason)
