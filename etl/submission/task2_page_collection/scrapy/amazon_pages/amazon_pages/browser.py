"""Optional Selenium transport for the existing evidence/queue pipeline.

Save one selected snapshot: raw response first, rendered DOM only when needed.
Never infer a network status from page_source or retry a navigation here.
"""
from __future__ import annotations

import base64
import gzip
import hashlib
import json
import os
import time
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from scrapy import signals
from scrapy.http import HtmlResponse
from scrapy.http import Request
from parsel import Selector

from amazon_pages.utils.live_capture import atomic_bytes, atomic_json, now, error_details
from amazon_pages.utils.telemetry import BrowserStages, observed_stage


def configure_command_timeout(driver, seconds):
    """Pinned Selenium transport: bound local driver HTTP calls, without HTTP retries."""
    driver.command_executor._client_config.timeout = seconds
    driver.command_executor._conn.connection_pool_kw["retries"] = False
    # Chrome session creation may already have cached a pool with old retries.
    driver.command_executor._conn.clear()


def continue_button_gate(response):
    from amazon_pages.utils.page_conditions import continue_form
    return continue_form(response.body, response.url, response.status) is not None


def manual_verification_gate(response):
    """Only a visible HTTP200 check; login/403/429 are never an invitation to wait."""
    from amazon_pages.utils import detect
    if response.status != 200 or detect.inspect(response)["page_kind"] != "blocked":
        return False
    tree = Selector(text=response.text)
    from amazon_pages.utils.page_conditions import checkpoint_marker
    return bool(continue_button_gate(response) or checkpoint_marker(tree, response.url)
                or tree.css("#captchacharacters, form[action*='validateCaptcha']"))


class ManualVerificationStopped(ValueError):
    def __init__(self, status, url):
        super().__init__("manual_verification_not_completed")
        self.http_status, self.final_url = status, url


class BrowserStatusUnavailable(OSError):
    pass


class BrowserDocumentTimeout(TimeoutError):
    def __init__(self, status, url):
        super().__init__("main_document_body_unavailable")
        self.http_status, self.final_url = status, url


def document_events(logs, frame_id):
    """Keep only top-frame Document metadata, excluding cookies/auth headers."""
    documents, redirects, requests = [], [], []
    resources = {}
    for entry in logs:
        message = json.loads(entry["message"])["message"]
        method, p = message["method"], message.get("params", {})
        if method == "Network.requestWillBeSent":
            kind = p.get("type", "Other")
            resources[kind] = resources.get(kind, 0) + 1
            if kind == "Document" and p.get("frameId") == frame_id:
                requests.append({"url": p["request"]["url"], "timestamp": p.get("timestamp")})
                if p.get("redirectResponse"):
                    response = p["redirectResponse"]
                    redirects.append({"url": response["url"], "status": response["status"]})
        if (method == "Network.responseReceived" and p.get("type") == "Document"
                and p.get("frameId") == frame_id):
            response = p["response"]
            headers = response.get("headers", {})
            documents.append({"request_id": p["requestId"], "url": response["url"],
                "status": int(response["status"]), "mime_type": response.get("mimeType"),
                "from_disk_cache": response.get("fromDiskCache", False),
                "from_service_worker": response.get("fromServiceWorker", False),
                "headers": {k: v for k, v in headers.items()
                            if k.lower() in ("content-type", "location", "retry-after")}})
    finished, failed = {}, {}
    for entry in logs:
        message = json.loads(entry["message"])["message"]
        p = message.get("params", {})
        if message["method"] == "Network.loadingFinished":
            finished[p["requestId"]] = {"timestamp": p.get("timestamp"), "encoded_bytes": p.get("encodedDataLength")}
        elif message["method"] == "Network.loadingFailed":
            failed[p["requestId"]] = {k: p.get(k) for k in ("errorText", "canceled", "blockedReason")}
    for document in documents:
        document["loading_finished"] = finished.get(document["request_id"])
        document["loading_failed"] = failed.get(document["request_id"])
    return documents, redirects, requests, resources


class SeleniumTransport:
    @classmethod
    def from_crawler(cls, crawler):
        obj = cls(crawler)
        crawler.signals.connect(obj.close, signal=signals.spider_closed)
        return obj

    def __init__(self, crawler):
        self.crawler = crawler
        self.enabled = crawler.settings.getbool("HW1_SELENIUM_ENABLED")
        if crawler.settings.getbool("HW1_AMAZONCAPTCHA_ENABLED"):
            from importlib.util import find_spec
            if find_spec("amazoncaptcha") is None:
                raise ValueError("install_requirements_captcha_before_starting")
            if not crawler.settings.getbool("HW1_BROWSER_IMAGES"):
                raise ValueError("amazoncaptcha_requires_browser_images")
        self.driver = None
        self.telemetry = BrowserStages(crawler.settings.get('HW1_BROWSER_MONITOR_DIR'),
                                       crawler.settings.get('HW1_WORKER_ID'))
        self.last_finished = None
        self._ua_session_id = None
        self.ua_observation = self.empty_ua_observation()

    def empty_ua_observation(self):
        return {'value': None, 'status': 'not_sampled', 'error_type': None, 'sampled_at': None,
                'scope': 'browser_session_start', 'version': 'session-ua-cache-v1',
                'configured_user_agent': self.crawler.settings.get('USER_AGENT')}

    @observed_stage('session_user_agent')
    def cache_session_user_agent(self):
        """Optional observation, attempted once per session including failed attempts."""
        session_id = self.driver.session_id
        if self._ua_session_id == session_id:
            return
        self._ua_session_id = session_id
        self.ua_observation = {**self.empty_ua_observation(), 'sampled_at': now()}
        try:
            value = self.driver.execute_script('return navigator.userAgent')
            if isinstance(value, str) and value.strip():
                self.ua_observation.update(value=value, status='available')
            else:
                self.ua_observation.update(status='unavailable', error_type='InvalidUserAgentValue')
        except Exception as exc:
            # Never turn missing optional metadata into a failed product request.
            self.ua_observation.update(status='unavailable', error_type=type(exc).__name__)

    def stage(self, name, request=None):
        capture = getattr(getattr(self.crawler, 'spider', None), 'capture', None)
        return self.telemetry.stage(name, request, capture)

    @observed_stage('browser_start')
    def open(self):
        from selenium import webdriver
        from selenium.webdriver.chrome.service import Service
        s = self.crawler.settings
        options = webdriver.ChromeOptions()
        options.binary_location = s["HW1_CHROME_BINARY"]
        options.page_load_strategy = s.get("HW1_BROWSER_PAGE_LOAD_STRATEGY", "none")
        profile = Path(s["HW1_BROWSER_PROFILE"]).resolve()
        profile.mkdir(parents=True, exist_ok=True)
        options.add_argument("--user-data-dir=" + str(profile))
        if s.getbool("HW1_BROWSER_HEADLESS"):
            options.add_argument("--headless=new")
        options.add_argument("--window-size=1365,900")
        options.add_argument("--lang=en-US")
        options.add_argument("--user-agent=" + s["USER_AGENT"])
        options.add_argument("--disable-background-networking")
        if s.getbool("HW1_BROWSER_DISABLE_QUIC"):
            options.add_argument("--disable-quic")
        # This automation host runs child processes inside a Windows sandbox.
        # Chrome's nested OS sandbox otherwise crashes before DevTools starts.
        if s.getbool("HW1_BROWSER_NO_SANDBOX"):
            options.add_argument("--no-sandbox")
        options.add_argument("--disable-gpu")
        options.add_argument("--disable-breakpad")
        options.add_argument("--no-first-run")
        options.add_experimental_option("prefs", {"profile.managed_default_content_settings.images":
                                                   1 if s.getbool("HW1_BROWSER_IMAGES") else 2,
                                                   "intl.accept_languages": "en-US,en"})
        options.set_capability("goog:loggingPrefs", {"performance": "ALL"})
        driver_path = s.get("HW1_CHROMEDRIVER", "")
        if not driver_path and os.name == "nt":
            # Reuse a driver already downloaded for the installed Chrome build;
            # avoid online Manager metadata lookup for every product process.
            import subprocess
            installed = subprocess.run(["powershell.exe", "-NoProfile", "-Command",
                "(Get-Item -LiteralPath '" + options.binary_location.replace("'", "''") +
                "').VersionInfo.ProductVersion"], capture_output=True, text=True, check=True).stdout.strip()
            cached = Path(s["HW1_SELENIUM_CACHE"]) / "chromedriver/win64" / installed / "chromedriver.exe"
            if cached.is_file():
                driver_path = str(cached)
        service = Service(executable_path=driver_path or None, service_args=["--log-level=SEVERE"],
                          log_output=str(profile.parent / "chromedriver.log"))
        # Selenium Manager cache and temporary files stay inside this project.
        os.environ["SE_CACHE_PATH"] = s["HW1_SELENIUM_CACHE"]
        os.environ["SE_AVOID_STATS"] = "true"
        self.driver = webdriver.Chrome(options=options, service=service)
        self._ua_session_id = None
        self.ua_observation = self.empty_ua_observation()
        configure_command_timeout(self.driver, s.getfloat("HW1_BROWSER_COMMAND_TIMEOUT", 60))
        self.driver.set_page_load_timeout(s.getfloat("DOWNLOAD_TIMEOUT", 45))
        self.driver.set_script_timeout(s.getfloat("HW1_BROWSER_SCRIPT_TIMEOUT", 15))
        self.driver.execute_cdp_cmd("Network.enable", {"maxTotalBufferSize": 50000000,
                                                       "maxResourceBufferSize": 20000000})
        self.driver.execute_cdp_cmd("Network.setCacheDisabled", {"cacheDisabled": True})
        self.driver.execute_cdp_cmd("Network.setBypassServiceWorker", {"bypass": True})
        self.driver.execute_cdp_cmd("Network.setExtraHTTPHeaders", {
            "headers": {"Accept-Language": "en-US,en;q=0.9"}})
        self.blocked_urls = ["*.woff*", "*.mp4", "*://*/ap/signin*", "*://*/errors_page/validateCaptcha*",
                             "*://*/errors/validateCaptcha*", "*://*/checkpoint/validate*"]
        if not s.getbool("HW1_BROWSER_IMAGES"):
            self.blocked_urls += ["*.png", "*.jpg", "*.jpeg", "*.gif", "*.webp"]
        self.driver.execute_cdp_cmd("Network.setBlockedURLs", {"urls": self.blocked_urls})
        self.cache_session_user_agent()

    @observed_stage('request')
    def process_request(self, request):
        if not self.enabled:
            return None
        if self.driver is None:
            self.open()
        try:
            response = self.navigate(request)
            barrier = getattr(getattr(self.crawler, 'spider', None), 'commit_barrier', None)
            if barrier and getattr(self.crawler.spider, 'pending_context', None) is not None:
                from amazon_pages.utils import detect
                if detect.inspect(response)['outcome'] not in ('success', 'page_not_found'):
                    # The preceding commit may fail at the barrier. Preserve
                    # the already received current response before propagating it.
                    self.crawler.spider.capture.response_received(request, response)
                    barrier()
            if (self.crawler.settings.getbool("HW1_CONTINUE_ONCE")
                    and not request.meta.get("dont_obey_robotstxt")):
                response = self.continue_once(request, response)
            if (self.crawler.settings.getbool("HW1_AMAZONCAPTCHA_ENABLED")
                    and not request.meta.get("dont_obey_robotstxt")):
                from amazon_pages.captcha import handle
                with self.stage('captcha_handling', request):
                    response = handle(self, request, response)
            if (self.crawler.settings.getint("HW1_MANUAL_WAIT_SECONDS", 0) > 0
                    and not request.meta.get("dont_obey_robotstxt") and manual_verification_gate(response)):
                response = self.wait_for_human_verification(request, response)
            return response
        except Exception as exc:
            if getattr(exc, "http_status", None) is None:
                exc.http_status = request.meta.get("known_http_status")
                exc.final_url = request.meta.get("known_final_url")
            raise

    @observed_stage('navigate')
    def navigate(self, request, action=None):
        # Clear the previous navigation before waiting, so user navigation
        # during the conservative delay is retained in the following capture.
        with self.stage('clear_performance_log', request):
            self.driver.get_log("performance")
        gate_path = self.crawler.settings.get("HW1_NAVIGATION_GATE")
        if gate_path:
            from amazon_pages.utils.navigation_gate import NavigationGate
            capture = self.crawler.spider.capture
            with self.stage('navigation_gate_wait', request):
                admission = NavigationGate(gate_path).acquire(
                    self.crawler.settings["HW1_WORKER_ID"], request.url, capture.pause_path,
                    self.crawler.settings.getfloat("HW1_WORKER_INTERVAL", 0))
            capture.check_pause()
            request.meta["navigation_admission"] = admission
            if not request.meta.get("dont_obey_robotstxt"):
                from amazon_pages.utils import db
                with self.stage('dispatch_database', request):
                    with db.get_pool(self.crawler.spider.dsn).connection() as conn:
                        db.mark_pilot_dispatch(conn, capture.attempt_id)
                capture.product_dispatched = True
            capture.event(event="navigation_admitted", url=request.url, **admission)
        else:
            delay = self.crawler.settings.getfloat("DOWNLOAD_DELAY")
            if self.last_finished is not None:
                time.sleep(max(0.0, self.last_finished + delay - time.monotonic()))
        started_at, error = now(), None
        request.meta["document_deadline_monotonic"] = time.monotonic() + self.crawler.settings.getfloat("DOWNLOAD_TIMEOUT", 45)
        try:
            with self.stage('navigation_action' if action else 'driver_get', request):
                action() if action else self.driver.get(request.url)
        except Exception as exc:
            error = exc
            if action and type(exc).__name__ == "NoSuchElementException":
                # A person may have clicked while we were waiting. Observe the
                # new document instead of trying another click or losing it.
                request.meta["action_not_performed"] = "button_missing_after_delay"
        self.last_finished = time.monotonic()
        return self.collect(request, started_at, error)

    @observed_stage('collect')
    def collect(self, request, started_at, error=None):
        capture = self.crawler.spider.capture
        with self.stage('frame_tree', request):
            frame_id = self.driver.execute_cdp_cmd("Page.getFrameTree", {})["frameTree"]["frame"]["id"]
        with self.stage('read_performance_log', request):
            logs = self.driver.get_log("performance")
        documents, redirects, requests, resources = document_events(logs, frame_id)
        deadline = request.meta.setdefault("document_deadline_monotonic",
            time.monotonic() + self.crawler.settings.getfloat("DOWNLOAD_TIMEOUT", 45))
        with self.stage('main_document_wait', request):
            while time.monotonic() < deadline:
                if documents and (documents[-1]["loading_finished"] or documents[-1]["loading_failed"]):
                    break
                if error and not documents:
                    break
                time.sleep(0.1)
                logs.extend(self.driver.get_log("performance"))
                documents, redirects, requests, resources = document_events(logs, frame_id)
        sequence = request.meta["pilot_exchange_index"] + 1
        if documents:
            request.meta.update(known_http_status=documents[-1]["status"], known_final_url=documents[-1]["url"])
        metadata = {"transport": "selenium_chrome", "navigation_started_at": started_at,
            "navigation_admission": request.meta.get("navigation_admission"),
            "stage_timings": request.meta.setdefault('browser_stage_timings', []),
            "browser_session_sha256": hashlib.sha256(self.driver.session_id.encode()).hexdigest(),
            "browser_process_scope": "spider_lifetime", "workflow_stage": request.meta.get("workflow_stage", "initial_navigation"),
            "navigation_finished_at": now(), "navigator_user_agent": self.ua_observation['value'],
            "user_agent_observation": dict(self.ua_observation),
            "browser_version": self.driver.capabilities.get("browserVersion"),
            "driver_version": self.driver.capabilities.get("chrome", {}).get("chromedriverVersion", "").split(" ")[0],
            "profile_reused_within_batch": True, "rendered_dom_path": None,
            "rendered_dom_sha256": None, "redirects": redirects,
            "document_requests": requests, "resource_request_counts": resources,
            "navigation_error_type": type(error).__name__ if error else None,
            "navigation_error_details": error_details(error) if error else None,
            "command_timeout_seconds": self.crawler.settings.getfloat("HW1_BROWSER_COMMAND_TIMEOUT", 60),
            "script_timeout_seconds": self.crawler.settings.getfloat("HW1_BROWSER_SCRIPT_TIMEOUT", 15),
            "page_load_strategy": self.driver.capabilities.get("pageLoadStrategy"),
            "document_ready_state": None, "ready_state_observation": "not_sampled_raw_first",
            "snapshot_policy_version": "raw-first-dom-fallback-v1",
            "snapshot_kind": "raw_response_html", "dom_fallback": {"status": "not_needed"},
            "captcha_action": "classify_save_and_pause; no automatic submission"}
        metadata["network_failures"] = [
            {k: message["params"].get(k) for k in ("requestId", "type", "errorText", "blockedReason", "canceled")}
            for entry in logs for message in [json.loads(entry["message"])["message"]]
            if message["method"] == "Network.loadingFailed"]
        metadata["browser_error_code"] = None
        request.meta["browser_capture"] = metadata
        if not documents:
            # Chrome's local DNS/network error page is diagnostic only. There
            # is no HTTP response to which we could legitimately attach it.
            try:
                with self.stage('diagnostic_dom', request):
                    dom = self.driver.page_source.encode("utf-8")
                dom_path = capture.run_dir / f"{sequence:03d}_rendered_dom.html"
                atomic_bytes(dom_path, dom)
                metadata.update(rendered_dom_path=str(dom_path),
                    rendered_dom_sha256=hashlib.sha256(dom).hexdigest(),
                    browser_error_code=Selector(body=dom).css(".error-code::text").get(),
                    snapshot_kind="diagnostic_dom_only")
            except Exception as diagnostic_error:
                metadata["diagnostic_dom_error_type"] = type(diagnostic_error).__name__
            atomic_json(capture.run_dir / f"{sequence:03d}_browser.json", metadata)
            if error:
                raise error
            raise BrowserStatusUnavailable("no_top_frame_http_response")
        final = documents[-1]
        metadata.update(final_document=final,
            main_document_finished=bool(final["loading_finished"]) and not bool(final["loading_failed"]),
            main_document_failed=final["loading_failed"])
        if not metadata["main_document_finished"] and metadata["navigation_error_type"] is None:
            metadata["navigation_error_type"] = "MainDocumentTimeout"
        metadata["auxiliary_navigation_timeout"] = (metadata["main_document_finished"]
                                                   and type(error).__name__ == "TimeoutException")
        if request.meta.get("action_not_performed"):
            metadata["action_not_performed"] = request.meta["action_not_performed"]
            metadata["action_error_type"] = type(error).__name__ if error else None
            metadata["navigation_error_type"] = None
            error = None
        atomic_json(capture.run_dir / f"{sequence:03d}_browser.json", metadata)
        try:
            with self.stage('response_body', request):
                body = self.driver.execute_cdp_cmd("Network.getResponseBody", {"requestId": final["request_id"]})
        except Exception as exc:
            metadata.update(body_available=False, body_capture_error_type=type(exc).__name__)
            atomic_json(capture.run_dir / f"{sequence:03d}_browser.json", metadata)
            raise BrowserDocumentTimeout(final["status"], final["url"]) from None
        raw = base64.b64decode(body["body"]) if body.get("base64Encoded") else body["body"].encode("utf-8")
        metadata.update(final_document=final, body_representation=("cdp_base64_decoded_response_body"
            if body.get("base64Encoded") else "cdp_response_text_encoded_utf8"))
        if not metadata["main_document_finished"]:
            metadata["partial_response"] = True
        request.meta["redirect_urls"] = [r["url"] for r in redirects]
        response = HtmlResponse(final["url"], status=final["status"], body=raw,
                                headers=final["headers"], encoding="utf-8", request=request)
        response = self.select_snapshot(response)
        atomic_json(capture.run_dir / f"{sequence:03d}_browser.json", metadata)
        return response

    def select_snapshot(self, response):
        """Probe an unrecognized complete same-origin page once, without navigation.

        A DOM is selected only when it supplies a recognized identity/condition.
        Raw and rendered hashes always describe different representations; only
        the selected bytes go through the existing evidence storage pipeline.
        """
        from amazon_pages.utils import detect
        metadata = response.meta["browser_capture"]
        if (response.request.meta.get("dont_obey_robotstxt") or response.status != 200
                or not metadata.get("main_document_finished")
                or urlsplit(response.url).netloc != self.crawler.spider.capture.origin):
            return response
        identity = detect.inspect(response)
        if identity["page_kind"] != "unrecognized":
            return response
        state = metadata["dom_fallback"] = {"status": "attempted",
            "reason": "raw_main_product_structure_missing", "raw_outcome": identity["outcome"]}
        # If this optional observation fails, retain the usable raw evidence
        # and its manual-review outcome rather than retrying the whole page.
        try:
            # Only a raw shell needs the former eager readiness guarantee:
            # deferred scripts may create its primary product DOM. Keep this
            # inside the original navigation budget, without waiting for images
            # or frames, and without slowing already recognized raw pages.
            deadline = response.meta.get('document_deadline_monotonic',
                time.monotonic() + self.crawler.settings.getfloat('DOWNLOAD_TIMEOUT', 45))
            state['dom_readiness'] = 'deadline_reached'
            with self.stage('dom_ready_wait', response.request):
                while time.monotonic() < deadline:
                    if self.driver.execute_script(
                            'return document.readyState === "complete" || '
                            'performance.getEntriesByType("navigation").some('
                            'entry => entry.domContentLoadedEventEnd > 0)'):
                        state['dom_readiness'] = 'dom_content_loaded'
                        break
                    time.sleep(0.1)
            with self.stage('dom_url_check', response.request):
                current = self.driver.current_url
            if urlsplit(current)._replace(fragment="") != urlsplit(response.url)._replace(fragment=""):
                state["status"] = "browser_url_changed_not_selected"
                return response
            with self.stage('dom_fallback', response.request):
                dom = self.driver.page_source.encode("utf-8")
            candidate = response.replace(body=dom)
            rendered_identity = detect.inspect(candidate)
        except Exception as exc:
            state.update(status="unavailable", error_type=type(exc).__name__)
            return response
        state["rendered_outcome"] = rendered_identity["outcome"]
        if rendered_identity["page_kind"] == "unrecognized":
            state["status"] = "no_recognized_content"
            return response
        # Includes restrictions and conflicting identities: never let a
        # rendered check/login page be hidden by a generic raw shell.
        state["status"] = "selected"
        metadata.update(snapshot_kind="rendered_dom", body_representation="rendered_dom_utf8",
            raw_response_sha256=hashlib.sha256(response.body).hexdigest(),
            raw_response_bytes=len(response.body), raw_response_saved=False,
            rendered_dom_sha256=hashlib.sha256(dom).hexdigest())
        return candidate

    def preserve_intermediate(self, request, response, stage):
        from amazon_pages.utils import db, detect
        capture = self.crawler.spider.capture
        record = capture.response_received(request, response)
        identity = detect.inspect(response)
        evidence = {**record, "original_url": capture.target_url, "identity": identity,
            "source_metadata": {"run_dir": str(capture.run_dir), "browser_capture": response.meta["browser_capture"],
                                "workflow_stage": stage, "intermediate": True}}
        with db.get_pool(self.crawler.spider.dsn).connection() as conn:
            evidence_id = db.append_live_pilot_evidence(conn, attempt_id=capture.attempt_id, evidence=evidence)
        record["registered_evidence_id"] = evidence_id
        capture.event(event="intermediate_evidence_committed", stage=stage, evidence_id=evidence_id)

    @observed_stage('human_verification')
    def wait_for_human_verification(self, original, response):
        """Save the check first, then observe human navigation; never click/submit."""
        from selenium.common.exceptions import WebDriverException
        from amazon_pages.utils import detect
        from amazon_pages.utils.navigation_gate import NavigationGate, SourcePausedError
        s, capture = self.crawler.settings, self.crawler.spider.capture
        seconds = s.getint("HW1_MANUAL_WAIT_SECONDS", 0)
        if not seconds or s.getbool("HW1_BROWSER_HEADLESS"):
            return response
        self.preserve_intermediate(response.request, response, "before_human_verification")
        gate = NavigationGate(s["HW1_NAVIGATION_GATE"]) if s.get("HW1_NAVIGATION_GATE") else None
        worker = s.get("HW1_WORKER_ID", "single")
        prompt = capture.run_dir / "manual_required.json"
        deadline = time.monotonic() + seconds
        follow = None
        state = {"status": "waiting", "at": now(), "worker": worker, "asin": original.meta["asin"],
            "timeout_seconds": seconds, "instruction": "Manually complete the visible verification; do not sign in. No automatic clicks."}
        if gate:
            gate.manual_wait(worker, True)
        try:
            self.driver.execute_cdp_cmd("Network.setBlockedURLs", {
                "urls": [p for p in self.blocked_urls if "validateCaptcha" not in p and '/checkpoint/validate' not in p]})
            atomic_json(prompt, state)
            print(json.dumps({"event": "manual_required", "worker": worker, "asin": original.meta["asin"],
                "timeout_seconds": seconds, "run_dir": str(capture.run_dir)}), flush=True)
            while time.monotonic() < deadline:
                if capture.pause_path.exists():
                    state.update(status="cancelled_by_source_pause", finished_at=now())
                    return response
                time.sleep(0.5)
                try:
                    current, html = self.driver.current_url, self.driver.page_source
                except WebDriverException:
                    state.update(status="browser_closed_or_unavailable", finished_at=now())
                    capture.pause("manual_browser_closed_or_unavailable")
                    raise ManualVerificationStopped(response.status, response.url) from None
                if urlsplit(current).netloc != capture.origin or "/ap/signin" in current:
                    state.update(status="login_or_external_navigation", finished_at=now())
                    capture.pause("manual_login_or_external_navigation")
                    return response
                dom = HtmlResponse(current, body=html.encode("utf-8"), encoding="utf-8", request=original)
                kind = detect.inspect(dom)["page_kind"]
                if kind == "login":
                    state.update(status="login_detected", finished_at=now())
                    capture.pause("manual_login_detected")
                    return response
                if kind == "blocked":
                    continue
                # Read actual CDP status/body for the human navigation, not a
                # synthetic status200 inferred from the DOM.
                follow = self.step_request(original, current, "human_navigation_observed")
                result = self.collect(follow, now())
                self.last_finished = time.monotonic()
                identity = detect.inspect(result)
                state.update(status="human_navigation_observed", observed_at=now(),
                             observed_http_status=result.status, observed_outcome=identity["outcome"])
                if gate:
                    gate.manual_wait(worker, False)
                if (identity["page_kind"] == "unrecognized"
                        and result.status == 200 and urlsplit(result.url).netloc == capture.origin):
                    self.preserve_intermediate(follow, result, "after_human_landing")
                    follow = self.step_request(original, capture.target_url, "one_post_human_asin_visit")
                    result = self.navigate(follow)
                result.meta["browser_capture"]["human_intervention"] = {
                    "occurred": True, "action": "observed_human_navigation; no automatic click", "worker": worker}
                atomic_json(capture.run_dir / f"{result.request.meta['pilot_exchange_index'] + 1:03d}_browser.json",
                            result.meta["browser_capture"])
                original.meta.update(result.request.meta)
                result.request = original
                state.update(status="completed", finished_at=now())
                return result
            state.update(status="timed_out", finished_at=now())
            capture.pause("manual_verification_timeout")
            return response
        except SourcePausedError:
            state.update(status="cancelled_by_source_pause", finished_at=now())
            raise
        except Exception as exc:
            state.update(status="failed", finished_at=now(), error_type=type(exc).__name__)
            if follow is not None and follow.meta.get("known_http_status") is not None:
                exc.http_status = follow.meta["known_http_status"]
                exc.final_url = follow.meta.get("known_final_url")
            raise
        finally:
            if gate:
                gate.manual_wait(worker, False)
            atomic_json(prompt, state)
            try:
                self.driver.execute_cdp_cmd("Network.setBlockedURLs", {"urls": self.blocked_urls})
            except WebDriverException:
                pass

    def step_request(self, original, url, stage):
        capture = self.crawler.spider.capture
        follow = Request(url, meta={"asin": original.meta["asin"], "dont_retry": True, "workflow_stage": stage})
        capture.request_started(follow)
        return follow

    @observed_stage('continue_handling')
    def continue_once(self, original, response):
        from selenium.webdriver.common.by import By
        from protego import Protego
        from amazon_pages.utils import detect
        capture = self.crawler.spider.capture
        from amazon_pages.utils.page_conditions import continue_form
        form = continue_form(response.body, response.url, response.status)
        if form and self.crawler.settings.getbool("HW1_CONTINUE_AUTOMATIC_CLICK", True):
            action_url = form['action_url']
            rules = gzip.decompress(Path(capture.robots["storage_path"]).read_bytes()).decode("utf-8")
            if not Protego.parse(rules).can_fetch(action_url, capture.ua):
                capture.event(event="continue_not_submitted", reason="current_robots_disallow_form_action")
                return response
            self.preserve_intermediate(original, response, "initial_continue_gate")
            follow = self.step_request(original, action_url, "one_continue_button_click")
            allowed_blocks = [p for p in self.blocked_urls if "validateCaptcha" not in p and '/checkpoint/validate' not in p]
            self.driver.execute_cdp_cmd("Network.setBlockedURLs", {"urls": allowed_blocks})
            try:
                from selenium.common.exceptions import NoSuchElementException
                live = continue_form(self.driver.page_source.encode('utf-8'), self.driver.current_url, 200)
                def click_verified_form():
                    current = continue_form(self.driver.page_source.encode('utf-8'), self.driver.current_url, 200)
                    if (not live or not current or current['fingerprint'] != live['fingerprint']
                            or current['action_url'] != action_url):
                        raise NoSuchElementException('continue_form_changed_during_navigation_wait')
                    forms = self.driver.find_elements(By.TAG_NAME, 'form')
                    forms[current['form_index']].find_element(By.TAG_NAME, 'button').click()
                response = self.navigate(follow, click_verified_form)
            finally:
                self.driver.execute_cdp_cmd("Network.setBlockedURLs", {"urls": self.blocked_urls})
            response.meta["browser_capture"]["captcha_action"] = (
                'continue_not_clicked_form_changed' if response.meta['browser_capture'].get('action_not_performed')
                else 'one_normal_continue_button_click')
            response.meta['browser_capture']['continue_template'] = form['template']
            result = detect.inspect(response)
            if (result["page_kind"] == "unrecognized" and response.status == 200
                    and urlsplit(response.url).netloc == capture.origin
                    and not response.meta["browser_capture"].get("navigation_error_type")):
                self.preserve_intermediate(follow, response, "after_continue_landing")
                follow = self.step_request(original, capture.target_url, "one_original_asin_revisit")
                response = self.navigate(follow)
        original.meta.update(response.request.meta)
        response.request = original
        return response

    def manual_wait(self, original, response):
        if (not self.crawler.settings.getint("HW1_MANUAL_WAIT_SECONDS", 0)
                or self.crawler.settings.getbool("HW1_BROWSER_HEADLESS")):
            return response
        self.driver.execute_cdp_cmd("Network.setBlockedURLs", {
            "urls": [p for p in self.blocked_urls if "validateCaptcha" not in p and '/checkpoint/validate' not in p]})
        try:
            return self._manual_wait(original, response)
        finally:
            self.driver.execute_cdp_cmd("Network.setBlockedURLs", {"urls": self.blocked_urls})

    def _manual_wait(self, original, response):
        from amazon_pages.utils import detect
        seconds = self.crawler.settings.getint("HW1_MANUAL_WAIT_SECONDS", 0)
        if not seconds or self.crawler.settings.getbool("HW1_BROWSER_HEADLESS"):
            return response
        capture = self.crawler.spider.capture
        self.preserve_intermediate(response.request, response, "before_manual_intervention")
        prompt = capture.run_dir / "manual_required.json"
        atomic_json(prompt, {"status": "waiting", "at": now(), "timeout_seconds": seconds,
            "asin": original.meta["asin"], "instruction": "Complete the visible check in the dedicated Chrome window; do not sign in."})
        print(json.dumps({"event": "manual_required", "asin": original.meta["asin"],
                          "run_dir": str(capture.run_dir), "timeout_seconds": seconds}), flush=True)
        started_at, deadline = now(), time.monotonic() + seconds
        while time.monotonic() < deadline:
            time.sleep(1)
            current = self.driver.current_url
            if "/ap/signin" in current or urlsplit(current).netloc != capture.origin:
                break
            dom = HtmlResponse(current, body=self.driver.page_source.encode("utf-8"), encoding="utf-8", request=original)
            if detect.inspect(dom)["page_kind"] not in ("blocked", "login"):
                follow = self.step_request(original, current, "manual_navigation_observed")
                result = self.collect(follow, started_at)
                self.last_finished = time.monotonic()
                if detect.inspect(result)["page_kind"] == "unrecognized" and result.status == 200:
                    self.preserve_intermediate(follow, result, "manual_landing")
                    follow = self.step_request(original, capture.target_url, "one_post_manual_asin_visit")
                    result = self.navigate(follow)
                atomic_json(prompt, {"status": "completed", "at": now()})
                return result
        atomic_json(prompt, {"status": "timed_out_or_stopped", "at": now()})
        return response

    @observed_stage('browser_close')
    def close(self, *args, **kwargs):
        if self.driver is not None:
            try:
                seconds = self.crawler.settings.getint("HW1_BROWSER_OBSERVATION_SECONDS", 0)
                if seconds and not self.crawler.settings.getbool("HW1_BROWSER_HEADLESS"):
                    capture = self.crawler.spider.capture
                    prompt = capture.run_dir / "browser_observation.json"
                    atomic_json(prompt, {"status": "observing", "at": now(), "seconds": seconds,
                        "worker": self.crawler.settings.get("HW1_WORKER_ID"),
                        "note": "Collection has stopped; window remains visible for human observation. No automatic navigation."})
                    print(json.dumps({"event": "browser_observation", "seconds": seconds,
                        "worker": self.crawler.settings.get("HW1_WORKER_ID"), "run_dir": str(capture.run_dir)}), flush=True)
                    deadline = time.monotonic() + seconds
                    while time.monotonic() < deadline and not (capture.run_dir / "observation.release").exists():
                        time.sleep(0.2)
                    atomic_json(prompt, {"status": "finished", "at": now()})
                configure_command_timeout(self.driver, 15)
                self.driver.quit()
            finally:
                self.driver = None
