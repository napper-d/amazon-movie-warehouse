"""Bounded serial products in one Selenium browser, using existing queue callbacks."""
import gzip
import json
import time
import os
from pathlib import Path

from protego import Protego
from scrapy.exceptions import CloseSpider
from scrapy import signals

from amazon_pages.spiders.product_spider import ProductSpider
from amazon_pages.utils.live_capture import atomic_json
from amazon_pages.utils.small_batch import should_continue, utcnow
from amazon_pages.utils.japan_redirect import can_defer_japan
from amazon_pages.utils.identity_mismatch import can_defer_identity_mismatch
from amazon_pages.utils.long_running import transient_result
from amazon_pages.utils.live_capture import error_details


def should_retry(result, retries_used, paused=False, limit=1):
    """One new acquisition attempt; no retry for restrictions or local write errors."""
    if paused or retries_used >= min(1, max(0, limit)) or result.get("database_committed") is not True:
        return False
    status = (result.get("exchanges") or [{}])[-1].get("http_status")
    return (result.get("outcome") in ("timeout", "network_error")
            or (result.get("outcome") == "page_error" and status in (408, 500, 502, 503, 504)))


def can_defer(result):
    """Keep an acquired, unrecognized page for later review without calling it success."""
    exchange = (result.get("exchanges") or [{}])[-1]
    return (result.get("database_committed") is True and result.get("evidence_id") is not None
            and result.get("outcome") == "parse_failed"
            and result.get("identity", {}).get("reason") == "main_product_structure_missing"
            and exchange.get("http_status") == 200 and bool(exchange.get("storage_path"))
            and exchange.get("browser_capture", {}).get("main_document_finished") is True)


def can_defer_region(result):
    exchange = (result.get('exchanges') or [{}])[-1]
    return (result.get('database_committed') is True and result.get('evidence_id') is not None
            and result.get('outcome') == 'service_region_unavailable'
            and result.get('identity', {}).get('reason') == 'prime_video_service_region_unavailable'
            and exchange.get('http_status') == 200 and bool(exchange.get('storage_path'))
            and exchange.get('browser_capture', {}).get('main_document_finished') is True)


def can_advance(result, paused=False, defer_unrecognized=False, defer_japan_redirect=False,
                defer_identity_mismatch=False):
    return (should_continue(result, paused) or (not paused and can_defer_region(result))
            or (not paused and defer_unrecognized and can_defer(result))
            or (not paused and defer_japan_redirect and can_defer_japan(result))
            or (not paused and defer_identity_mismatch and can_defer_identity_mismatch(result)))


class SessionBatchSpider(ProductSpider):
    name = "session_batch"
    supports_workflow_retry = True

    @classmethod
    def from_crawler(cls, crawler, *args, **kwargs):
        spider = super().from_crawler(crawler, *args, **kwargs)
        crawler.signals.connect(spider.callback_failed, signal=signals.spider_error)
        return spider

    def __init__(self, asins_file=None, batch_dir=None, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.target_file = Path(asins_file) if asins_file else None
        self.batch_dir = Path(batch_dir) if batch_dir else None
        self.targets, self.results = [], []
        self.batch_robots = None
        self.batch_started = None
        self.completed_targets = 0
        self.retry_index = 0
        self.committer = None
        self.pending_context = None
        self.pipeline_started_count = 0
        self.worker_failure = None
        self.archived_chunks = 0
        self.archived_attempts = 0
        self.chunk_target_offset = 0

    def checkpoint_results(self):
        """Bound result rewrites without replacing the worker or its browser.

        The root collection publishes the archive count atomically. An archive
        written before a failed root publication remains unreferenced, so readers
        never count the same attempt twice. Full per-attempt results also remain
        in their capture directories for commit recovery.
        """
        if not self.settings.getbool('HW1_PERSISTENT_BROWSER', False) or not self.results:
            return
        if self.completed_targets - self.chunk_target_offset < self.settings.getint('HW1_RESULT_CHUNK_SIZE', 50):
            return
        from amazon_pages.utils.state_io import read_json
        previous = read_json(self.batch_dir/'collection.json')
        previous.update(stop_reason='selected_products_completed', pending_commits=0)
        atomic_json(self.batch_dir/'collections'/f'chunk_{self.archived_chunks+1:05d}.json', previous)
        self.archived_chunks += 1
        self.archived_attempts += len(self.results)
        self.chunk_target_offset = self.completed_targets
        self.results = []

    def record_worker_failure(self, error, phase):
        if self.worker_failure is not None:
            return
        reason = ('worker_result_publication_failed' if isinstance(error, OSError)
                  else 'worker_callback_failed')
        if isinstance(error, CloseSpider) and error.reason == 'pipeline_commit_requires_recovery':
            reason = error.reason
        self.worker_failure = {'at': utcnow(), 'reason': reason, 'phase': phase,
            'pid': os.getpid(), 'worker_id': self.settings.get('HW1_WORKER_ID'),
            'attempt_id': getattr(self.capture, 'attempt_id', None),
            'run_dir': str(self.capture.run_dir) if self.capture else None,
            'error': error_details(error)}
        # Gate and diagnostic publication are independent: a broken state
        # file must not prevent the source from being stopped immediately.
        gate = self.settings.get('HW1_NAVIGATION_GATE')
        if gate:
            try:
                from amazon_pages.utils.navigation_gate import NavigationGate
                NavigationGate(gate).stop(reason)
            except Exception as exc:
                self.worker_failure['gate_error_type'] = type(exc).__name__
        try:
            atomic_json(self.batch_dir/'worker_failure.json', self.worker_failure)
        except Exception as exc:
            self.logger.error('worker_failure_record_unavailable error_type=%s', type(exc).__name__)
        self.logger.error('worker_failed reason=%s phase=%s error_type=%s', reason, phase, type(error).__name__)

    def callback_failed(self, failure):
        self.record_worker_failure(failure.value, 'callback')
        # Scrapy otherwise may log a generator error and exit with "finished".
        engine = self.crawler.engine
        if hasattr(engine, 'close_spider_async'):
            from scrapy.utils.defer import deferred_from_coro
            deferred_from_coro(engine.close_spider_async(reason=self.worker_failure['reason']))
        else:
            engine.close_spider(self, reason=self.worker_failure['reason'])

    def _pipeline_failure(self, reason):
        from amazon_pages.utils.navigation_gate import NavigationGate
        gate = self.settings.get('HW1_NAVIGATION_GATE')
        if gate:
            NavigationGate(gate).stop(reason)
        pause = Path(self.settings.get('HW1_SOURCE_PAUSE_PATH') or self.capture.pause_path)
        if not pause.exists():
            atomic_json(pause, {'reason': reason, 'batch_id': self.settings.get('HW1_BATCH_ID'), 'paused_at': utcnow()})

    def _release_capture_lock(self):
        if self.pilot_lock:
            if self.pilot_lock.read_text('utf-8').strip() != self.run_id:
                raise CloseSpider('capture_lock_owner_changed')
            self.pilot_lock.unlink()
            self.pilot_lock = None

    def commit_barrier(self):
        if self.pending_context is None:
            return
        from amazon_pages.utils.acquisition_commit import publish_job
        context = self.pending_context
        try:
            job, receipt = self.committer.collect_ready(wait=True)
            publish_job(job, receipt)
            saved = self.capture, self.asin, self.run_id, self.retry_index
            self.capture, self.asin, self.run_id, self.retry_index = context
            self.capture.closed = True
            self.capture.commit_pending = False
            try:
                list(self.advance(schedule=False))
                atomic_json(self.capture.run_dir/'commit_published.json', {'job_sha256': job.digest, 'at': utcnow()})
            finally:
                self.capture, self.asin, self.run_id, self.retry_index = saved
            self.pending_context = None
        except Exception:
            self._pipeline_failure('pipeline_commit_requires_recovery')
            raise CloseSpider('pipeline_commit_requires_recovery') from None

    async def start(self):
        if not self.target_file or not self.batch_dir:
            raise CloseSpider("session_batch_requires_frozen_file_and_directory")
        if not self.settings.getbool("HW1_SELENIUM_ENABLED"):
            raise CloseSpider("session_batch_requires_selenium")
        token = self.settings.get("HW1_BATCH_ID")
        lock = Path(self.settings["HW1_PILOT_DIR"]) / "small_batch.lock"
        if not token or not lock.exists() or lock.read_text(encoding="utf-8").strip() != token:
            raise CloseSpider("session_batch_requires_owner_lock")
        self.targets = self._load_asins_file(self.target_file)
        target_limit = 200
        if self.settings.getbool('HW1_PERSISTENT_BROWSER', False):
            if not self.settings.get('HW1_NAVIGATION_GATE') or not self.settings.get('HW1_WORKER_ID'):
                raise CloseSpider('persistent_browser_requires_coordinator')
            target_limit = min(253059, self.settings.getint('HW1_SESSION_TARGET_LIMIT', 200))
        if not 1 <= len(self.targets) <= target_limit or len(set(self.targets)) != len(self.targets):
            raise CloseSpider('session_batch_requires_bounded_unique_asins')
        self.batch_started = time.monotonic()
        self.asin = self.targets[0]
        async for request in super().start():
            yield request

    def _start_pilot(self):
        for request in super()._start_pilot():
            if self.settings.get('HW1_EXECUTION_MODE','serial') == 'pipeline':
                self.pipeline_started_count = max(self.pipeline_started_count,self.targets.index(self.asin)+1)
            if self.batch_robots:
                text = gzip.decompress(Path(self.batch_robots["storage_path"]).read_bytes()).decode("utf-8")
                allowed = Protego.parse(text).can_fetch(request.url, self.capture.ua)
                self.capture.robots = {**self.batch_robots, "target_url": request.url,
                    "allowed_for_target": allowed, "reused_within_current_batch": True,
                    "reused_within_current_browser_batch": self.settings.getbool("HW1_SELENIUM_ENABLED")}
                atomic_json(self.capture.run_dir / "robots_decision.json", self.capture.robots)
                if not allowed:
                    self.capture.pause("current_batch_robots_disallow_next_target")
                    self._finish(None, {"outcome": "robots_forbidden", "queue_status": "robots_blocked",
                                        "reason": "current_batch_robots_disallow_next_target"})
                    return
            yield request

    def parse_page(self, response):
        if self.settings.get('HW1_EXECUTION_MODE', 'serial') == 'pipeline':
            from amazon_pages.utils import detect
            from amazon_pages.utils.acquisition_commit import CommitJob, evidence_for
            from amazon_pages.utils.commit_queue import BoundedCommitter
            identity = detect.inspect(response)
            # Persist B before waiting for A; B must survive a failure of A.
            if identity['outcome'] in ('success', 'page_not_found'):
                evidence = evidence_for(self.capture, response, identity)
                if identity['outcome'] in ('success', 'page_not_found'):
                    index = self.targets.index(self.asin)
                    self.pipeline_started_count = max(self.pipeline_started_count,index+1)
                    entry = {'sequence': self.archived_attempts+len(self.results)+(1 if self.pending_context else 0)+1,
                        'asin': self.asin, 'run_id': self.run_id, 'run_dir': str(self.capture.run_dir),
                        'retry_index': self.retry_index}
                    job = CommitJob.create(self.capture, identity, evidence,
                        {'asin': self.asin, 'run_id': self.run_id, 'batch_id': self.settings.get('HW1_BATCH_ID'),
                         'worker_id': self.settings.get('HW1_WORKER_ID'), 'chunk_dir': str(self.batch_dir.resolve()), 'entry': entry,
                         'owner_pid': os.getpid()})
                    job.save()
                    self.capture.commit_pending = True
                    atomic_json(self.batch_dir/'persistence.json', {'execution_mode': 'pipeline',
                        'pending_commits': int(self.pending_context is not None), 'captured_targets': index+1,
                        'current_capture_ready': True, 'committed_targets': self.completed_targets, 'updated_at': utcnow()})
                    self.commit_barrier()
                    if self.committer is None:
                        self.committer = BoundedCommitter(self.dsn, self._pipeline_failure)
                    self.committer.submit(job)
                    self.pending_context = self.capture, self.asin, self.run_id, self.retry_index
                    self.batch_robots = self.capture.robots
                    atomic_json(self.batch_dir/'persistence.json', {'execution_mode': 'pipeline',
                        'pending_commits': 1, 'captured_targets': index+1, 'committed_targets': self.completed_targets,
                        'high_watermark': self.committer.high_watermark, 'updated_at': utcnow()})
                    budget_ok = time.monotonic()-self.batch_started < self.settings.getfloat('HW1_SESSION_BUDGET', 900)
                    if index+1 < len(self.targets) and budget_ok and not self.capture.pause_path.exists():
                        self._release_capture_lock()
                        self.asin = self.targets[index+1]
                        self.retry_index = 0
                        self.reviewed_retry_attempt = 0
                        yield from self._start_pilot()
                    else:
                        self.commit_barrier()
                    return
            self.commit_barrier()
        super().parse_page(response)
        yield from self.advance()

    def on_error(self, failure):
        self.commit_barrier()
        super().on_error(failure)
        yield from self.advance()

    def advance(self, schedule=True):
        result = json.loads((self.capture.run_dir / "result.json").read_text(encoding="utf-8"))
        self.checkpoint_results()
        self.results.append({"sequence": self.archived_attempts + len(self.results) + 1, "asin": self.asin,
            "run_id": self.run_id, "run_dir": str(self.capture.run_dir), "retry_index": self.retry_index, "result": result})
        self.batch_robots = self.capture.robots
        long_running = self.settings.getbool('HW1_LONG_RUNNING', False)
        if long_running and not self.settings.get('HW1_NAVIGATION_GATE'):
            raise RuntimeError('long_running_requires_shared_navigation_gate')
        transient = transient_result(result)
        retry = should_retry(result, self.retry_index, self.capture.pause_path.exists(),
                             self.settings.getint("HW1_TRANSIENT_RETRIES", 0))
        if long_running and not transient:
            retry = False
        if not retry:
            self.completed_targets += 1
        reason = "selected_products_completed"
        defer_enabled = self.settings.getbool("HW1_DEFER_UNRECOGNIZED", False)
        identity_enabled = self.settings.getbool("HW1_DEFER_IDENTITY_MISMATCH", False)
        can_continue = can_advance(result, self.capture.pause_path.exists(), defer_enabled,
                                  self.settings.getbool("HW1_DEFER_JAPAN_REDIRECT", False), identity_enabled)
        if long_running and transient and not self.capture.pause_path.exists():
            can_continue = True
        deferred = [entry for entry in self.results if defer_enabled and can_defer(entry["result"])]
        japan = [entry for entry in self.results if can_defer_japan(entry["result"])]
        identity_reviews = [entry for entry in self.results
                            if identity_enabled and can_defer_identity_mismatch(entry["result"])]
        review_count = len(identity_reviews)
        identity_limit = self.settings.getint("HW1_IDENTITY_MISMATCH_LIMIT", 5)
        if not long_running and identity_enabled and can_defer_identity_mismatch(result) and self.settings.get("HW1_NAVIGATION_GATE"):
            from amazon_pages.utils.navigation_gate import NavigationGate
            review_count = NavigationGate(self.settings["HW1_NAVIGATION_GATE"]).record_identity_review(
                result["attempt_id"], self.settings.get("HW1_WORKER_ID", "single"), self.asin, identity_limit)
        if can_continue and self.completed_targets < len(self.targets):
            reason = "running"
        if not can_continue:
            reason = "review_required:" + result["outcome"]
        if not long_running and deferred and len(deferred) >= self.settings.getint("HW1_DEFERRED_PAGE_LIMIT", 5):
            can_continue, retry, reason = False, False, "deferred_page_limit_reached"
        if not long_running and identity_reviews and review_count >= identity_limit:
            can_continue, retry, reason = False, False, "identity_mismatch_review_limit_reached"
        health = None
        health_enabled = long_running and self.settings.getbool('HW1_SOURCE_HEALTH_ENABLED', True)
        if health_enabled and can_continue and not retry:
            from amazon_pages.utils.navigation_gate import NavigationGate
            category = ('unavailable' if can_defer_region(result) else 'transient' if transient else ('normal' if result['outcome'] in
                        ('success', 'page_not_found') else 'review'))
            health = NavigationGate(self.settings['HW1_NAVIGATION_GATE']).record_target(
                self.asin, result['attempt_id'], self.settings.get('HW1_WORKER_ID', 'single'), category)
            if health['stopped']:
                can_continue, reason = False, health['stopped']
        if time.monotonic() - self.batch_started >= self.settings.getfloat("HW1_SESSION_BUDGET", 900):
            if retry:
                self.completed_targets += 1
            can_continue, retry, reason = False, False, "wall_budget_exhausted"
        if retry:
            reason = "one_transient_retry_pending"
        if long_running and transient:
            action = 'retry_same_target' if retry else ('defer_target' if can_continue else 'stop_batch')
            recovery = {'policy': 'single-target-recovery-v1',
                'action': action, 'retry_index': self.retry_index,
                'reason': ('transient_retry_exhausted' if self.retry_index else 'transient_retry_disabled')
                          if action == 'defer_target' else reason,
                'failure_reason': (result.get('identity') or {}).get('reason'),
                'outcome': result['outcome'],
                'known_final_url': (result.get('identity') or {}).get('known_final_url')}
            self.results[-1]['recovery'] = recovery
            print(json.dumps({'event': 'single_target_recovery', 'asin': self.asin,
                              'attempt_id': result['attempt_id'], **recovery}), flush=True)
        if self.settings.get("HW1_NAVIGATION_GATE") and not can_continue and not retry:
            from amazon_pages.utils.navigation_gate import NavigationGate
            if not self.capture.pause_path.exists():
                self.capture.pause(reason)
            NavigationGate(self.settings["HW1_NAVIGATION_GATE"]).stop(reason)
        atomic_json(self.batch_dir / "collection.json", {"updated_at": utcnow(), "results": self.results,
            "archived_chunks": self.archived_chunks,
            "archived_attempts": self.archived_attempts,
            "completed_attempts": self.archived_attempts + len(self.results),
            "execution_mode": self.settings.get('HW1_EXECUTION_MODE','serial'),
            "source_health_enabled": health_enabled,
            "pending_commits": int(self.committer is not None and self.committer.pending is not None),
            "stop_reason": reason, "unstarted_asins": self.targets[max(self.completed_targets + (1 if retry else 0),
                self.pipeline_started_count if self.settings.get('HW1_EXECUTION_MODE','serial') == 'pipeline' else 0):],
            "deferred_asins": [entry["asin"] for entry in deferred],
            "japan_redirect_asins": [entry["asin"] for entry in japan],
            "identity_mismatch_asins": [entry["asin"] for entry in identity_reviews]})
        if health:
            atomic_json(self.batch_dir / 'source_health.json', health)
            print(json.dumps({'event': 'source_health', 'asin': self.asin, **health}), flush=True)
        atomic_json(self.batch_dir / "identity_mismatch_pages.json", [{"asin": entry["asin"],
            "attempt_id": entry["result"]["attempt_id"], "evidence_id": entry["result"]["evidence_id"],
            "alternate_product": entry["result"]["identity"]["alternate_product"],
            "canonical": entry["result"]["identity"]["canonical"], "run_dir": entry["run_dir"]}
            for entry in identity_reviews])
        if can_defer_japan(result):
            atomic_json(self.batch_dir / "japan_redirect_pages.json", [{"asin": entry["asin"],
                "attempt_id": entry["result"]["attempt_id"], "evidence_id": entry["result"]["evidence_id"],
                "final_url": entry["result"]["exchanges"][-1]["url"],
                "policy": entry["result"]["identity"]["redirect_policy_version"]} for entry in japan])
        atomic_json(self.batch_dir / "deferred_pages.json", [{"asin": entry["asin"],
            "attempt_id": entry["result"]["attempt_id"], "evidence_id": entry["result"]["evidence_id"],
            "run_dir": entry["run_dir"], "reason": entry["result"]["identity"]["reason"]} for entry in deferred])
        print(json.dumps({"event": "session_product_done", "sequence": self.archived_attempts + len(self.results), "asin": self.asin,
                          "outcome": result["outcome"], "evidence_id": result.get("evidence_id")}), flush=True)
        if schedule and (retry or (can_continue and self.completed_targets < len(self.targets))):
            if self.pilot_lock:
                self.pilot_lock.unlink(missing_ok=True)
                self.pilot_lock = None
            if retry:
                self.retry_index += 1
                self.reviewed_retry_attempt = result["attempt_id"]
                wait = max(15.0, self.settings.getfloat("HW1_RETRY_DELAY", 30))
                print(json.dumps({"event": "one_transient_retry", "asin": self.asin,
                                  "previous_attempt": self.reviewed_retry_attempt, "wait_seconds": wait}), flush=True)
                time.sleep(wait)
            else:
                self.asin = self.targets[self.completed_targets]
                self.retry_index = 0
                self.reviewed_retry_attempt = 0
            yield from self._start_pilot()

    def closed(self, reason):
        try:
            self.commit_barrier()
            super().closed(reason)
        except Exception as exc:
            self.record_worker_failure(exc, 'closed')
            raise
        finally:
            if self.committer:
                try:
                    atomic_json(self.batch_dir/'persistence.json', {'execution_mode': 'pipeline',
                        'pending_commits': int(self.pending_context is not None),
                        'committed_targets': self.completed_targets, 'updated_at': utcnow(),
                        'high_watermark': self.committer.high_watermark, 'backpressure_seconds': self.committer.wait_seconds})
                except Exception as exc:
                    self.record_worker_failure(exc, 'persistence_publication')
                    raise
                finally:
                    self.committer.close()

