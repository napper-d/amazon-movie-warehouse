"""Real Chrome against a local fixed-response server; never contacts Amazon."""
import gzip
import hashlib
import json
import threading
import time
import unittest
import uuid
import contextlib
from unittest.mock import patch, Mock, PropertyMock
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

from scrapy.http import Request, HtmlResponse
from scrapy.settings import Settings

from amazon_pages import settings
from amazon_pages.browser import SeleniumTransport, document_events, BrowserDocumentTimeout
from amazon_pages.utils import detect
from amazon_pages.utils.live_capture import PilotCapture, atomic_json
from amazon_pages.utils.stage2_db import ROOT
from test_page_conditions import CHECKPOINT, REGION

ASIN = "B00005JPS8"
PRODUCT = (b'<html><input id="ASIN" value="B00005JPS8"><span id="productTitle">Fixed product</span>'
           b'<script>document.body.dataset.rendered="yes"</script></html>')
GATE = b'<html><form action="/errors_page/validateCaptcha"><button>Continue shopping</button></form></html>'


class SessionUserAgentTests(unittest.TestCase):
    def make_transport(self, value=None, error=None):
        crawler = SimpleNamespace(settings=Settings({'HW1_SELENIUM_ENABLED': True, 'USER_AGENT': 'configured-fixture-UA'}))
        transport = SeleniumTransport(crawler)
        transport.driver = SimpleNamespace(session_id='fixture-session-1',
            execute_script=Mock(return_value=value, side_effect=error))
        return transport

    def test_actual_value_sampled_once_per_session(self):
        transport = self.make_transport('actual-fixture-UA')
        transport.cache_session_user_agent()
        transport.cache_session_user_agent()
        transport.driver.execute_script.assert_called_once_with('return navigator.userAgent')
        self.assertEqual(transport.ua_observation['value'], 'actual-fixture-UA')
        self.assertEqual(transport.ua_observation['configured_user_agent'], 'configured-fixture-UA')
        self.assertEqual(transport.ua_observation['status'], 'available')

    def test_failed_observation_cached_without_fabricating_actual_ua(self):
        from selenium.common.exceptions import TimeoutException
        transport = self.make_transport(error=TimeoutException('fixture only'))
        transport.cache_session_user_agent()
        transport.cache_session_user_agent()
        transport.driver.execute_script.assert_called_once()
        self.assertIsNone(transport.ua_observation['value'])
        self.assertEqual(transport.ua_observation['status'], 'unavailable')
        self.assertEqual(transport.ua_observation['error_type'], 'TimeoutException')
        self.assertEqual(transport.ua_observation['configured_user_agent'], 'configured-fixture-UA')

    def test_new_session_replaces_old_observation(self):
        transport = self.make_transport('old-session-UA')
        transport.cache_session_user_agent()
        transport.driver = SimpleNamespace(session_id='fixture-session-2', execute_script=Mock(return_value='new-session-UA'))
        transport.cache_session_user_agent()
        self.assertEqual(transport.ua_observation['value'], 'new-session-UA')
        transport.driver.execute_script.assert_called_once()

    def test_empty_or_non_string_result_is_missing(self):
        for value in ('', None, 42):
            transport = self.make_transport(value)
            transport.cache_session_user_agent()
            self.assertIsNone(transport.ua_observation['value'])
            self.assertEqual(transport.ua_observation['error_type'], 'InvalidUserAgentValue')


class VerificationOrderTests(unittest.TestCase):
    def test_auto_then_image_then_human_only_when_still_recognized(self):
        for status, body, should_wait in ((200, GATE, True), (200, PRODUCT, False),
                                         (403, GATE, False), (429, GATE, False),
                                         (202, b'<html>awswaf challenge</html>', False),
                                         (200, b'<form action="/ap/signin"><input type="password"></form>', False)):
            with self.subTest(status=status, should_wait=should_wait):
                crawler = SimpleNamespace(settings=Settings({'HW1_SELENIUM_ENABLED': True,
                    'HW1_CONTINUE_ONCE': True, 'HW1_AMAZONCAPTCHA_ENABLED': True, 'HW1_BROWSER_IMAGES': True,
                    'HW1_MANUAL_WAIT_SECONDS': 300}))
                transport = SeleniumTransport(crawler)
                transport.driver = object()
                request = Request('https://fixture.test/dp/' + ASIN, meta={'asin': ASIN})
                initial = HtmlResponse(request.url, status=200, body=GATE, encoding='utf-8', request=request)
                final = HtmlResponse(request.url, status=status, body=body, encoding='utf-8', request=request)
                calls = []
                transport.navigate = Mock(return_value=initial)
                transport.continue_once = Mock(side_effect=lambda *_: (calls.append('button'), final)[1])
                transport.wait_for_human_verification = Mock(side_effect=lambda *_: (calls.append('human'), final)[1])
                def image(*args):
                    calls.append('image')
                    return args[-1]
                with patch('amazon_pages.captcha.handle', side_effect=image):
                    result = transport.process_request(request)
                self.assertEqual(calls, ['button', 'image'] + (['human'] if should_wait else []))
                self.assertIs(result, final)


class Handler(BaseHTTPRequestHandler):
    checkpoint_posts = 0
    deferred_script_finished = threading.Event()

    def do_POST(self):
        from urllib.parse import parse_qs
        fields = parse_qs(self.rfile.read(int(self.headers.get('Content-Length', '0'))).decode())
        type(self).checkpoint_posts += 1
        if self.path != '/checkpoint/validate' or fields.get('token') not in (['fixture-token'], ['repeat']):
            self.send_response(403)
            self.end_headers()
            return
        if fields['token'] == ['repeat']:
            body = CHECKPOINT.replace('fixture-token', 'repeat').encode()
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except ConnectionError:
                pass
            return
        self.send_response(303)
        self.send_header('Set-Cookie', 'fixture_passed=yes; Path=/')
        self.send_header('Location', '/landing')
        self.send_header('Content-Length', '0')
        self.end_headers()

    def do_GET(self):
        if self.path == '/deferred_identity.js':
            time.sleep(1)
            body = (b'document.body.insertAdjacentHTML("beforeend", '
                    b'\'<input id="ASIN" value="B00005JPS8"><span id="productTitle">Deferred product</span>\');')
            self.send_response(200)
            self.send_header('Content-Type', 'application/javascript')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == '/slow_deferred_script.js':
            time.sleep(6)
            type(self).deferred_script_finished.set()
            self.send_response(200)
            self.send_header('Content-Type', 'application/javascript')
            self.end_headers()
            try:
                self.wfile.write(b'document.body.dataset.deferred="finished";')
            except ConnectionError:
                pass
            return
        if self.path == "/slow_frame":
            time.sleep(4)
        if self.path == "/incomplete_product":
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(PRODUCT) + 500))
            self.end_headers()
            self.wfile.write(PRODUCT)
            self.wfile.flush()
            self.close_connection = True
            return
        if self.path.startswith("/errors_page/validateCaptcha"):
            self.send_response(302)
            self.send_header("Set-Cookie", "fixture_passed=yes; Path=/")
            self.send_header("Location", "/landing")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        paths = {"/robots.txt": (200, b"User-agent: *\nAllow: /\n", "text/plain"),
                 "/product": (200, PRODUCT, "text/html"),
                 "/gate": (200, GATE, "text/html"),
                 "/wrong": (200, b'<span id="productTitle">Other</span><div data-asin="B00005JPS8"></div>', "text/html"),
                 "/missing": (404, b"<html>Missing</html>", "text/html")}
        paths["/landing"] = (200, b"<html>Shopping home</html>", "text/html")
        dynamic = (b'<html><body><div id="app"></div><script>'
                   b'document.body.insertAdjacentHTML("beforeend", '
                   b'\'<input id="ASIN" value="B00005JPS8"><span id="productTitle">Dynamic product</span>\');'
                   b'</script></body></html>')
        paths['/dynamic_product'] = (200, dynamic, 'text/html')
        paths['/deferred_dynamic_product'] = (200,
            b'<html><body><div id="app"></div><script defer src="/deferred_identity.js"></script></body></html>',
            'text/html')
        paths['/dynamic_blocked'] = (200, dynamic.replace(
            b'<input id="ASIN" value="B00005JPS8"><span id="productTitle">Dynamic product</span>',
            b'<form action="/ap/signin"><input id="ap_password" type="password"></form>'), 'text/html')
        paths['/region'] = (200, REGION.encode(), 'text/html')
        paths['/identity_mismatch'] = (200, PRODUCT.replace(b'B00005JPS8', b'B000000002'), 'text/html')
        paths['/checkpoint_trial'] = (200, PRODUCT if 'fixture_passed=yes' in self.headers.get('Cookie', '') else CHECKPOINT.encode(), 'text/html')
        paths['/checkpoint_repeat'] = (200, CHECKPOINT.replace('fixture-token', 'repeat').encode(), 'text/html')
        paths['/checkpoint_denied'] = (200, CHECKPOINT.replace('fixture-token', 'denied').encode(), 'text/html')
        paths["/trial"] = (200, PRODUCT if "fixture_passed=yes" in self.headers.get("Cookie", "") else GATE, "text/html")
        paths["/next_product"] = (200, PRODUCT if "fixture_passed=yes" in self.headers.get("Cookie", "") else GATE, "text/html")
        paths["/slow_aux_product"] = (200, PRODUCT.replace(b"</html>", b'<iframe src="/slow_frame"></iframe></html>'), "text/html")
        paths['/slow_deferred_product'] = (200, PRODUCT.replace(b'</html>',
            b'<script defer src="/slow_deferred_script.js"></script></html>'), 'text/html')
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "/product")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        status, body, mime = paths.get(self.path, (404, b"missing", "text/plain"))
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except ConnectionError:
            pass  # The next navigation can cancel the deliberately slow iframe.

    def log_message(self, *args):
        pass


class BrowserTransportTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.out = ROOT / "output/stage5/local_browser" / uuid.uuid4().hex
        cls.out.mkdir(parents=True)
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.origin = f"http://127.0.0.1:{cls.server.server_port}"
        config = Settings({k: v for k, v in vars(settings).items() if k.isupper()})
        config.set("HW1_SELENIUM_ENABLED", True)
        config.set("HW1_BROWSER_PROFILE", str(cls.out / "profile"))
        config.set("DOWNLOAD_DELAY", 0)  # local fixture only
        cls.crawler = SimpleNamespace(settings=config, spider=SimpleNamespace())
        cls.transport = SeleniumTransport(cls.crawler)

    @classmethod
    def tearDownClass(cls):
        cls.transport.close()
        cls.server.shutdown()
        cls.server.server_close()

    def fetch(self, path):
        capture = PilotCapture(self.out, uuid.uuid4().hex, self.origin + "/product", settings.USER_AGENT)
        self.crawler.spider.capture = capture
        request = Request(self.origin + path, meta={"asin": ASIN, "dont_obey_robotstxt": path == "/robots.txt"})
        capture.request_started(request)
        response = self.transport.process_request(request)
        record = capture.response_received(request, response)
        self.assertEqual(hashlib.sha256(gzip.decompress(Path(record["storage_path"]).read_bytes())).hexdigest(), record["body_sha256"])
        return response, capture

    def test_normal_product_saves_only_raw_without_dom_or_ready_state_calls(self):
        self.transport.open() if self.transport.driver is None else None
        with patch.object(type(self.transport.driver), 'page_source', new_callable=PropertyMock,
                          side_effect=AssertionError('normal page must not request DOM')), \
             patch.object(self.transport.driver, 'execute_script', side_effect=AssertionError('no per-page scripts')):
            response, capture = self.fetch("/product")
        self.assertEqual(response.status, 200)
        self.assertEqual(response.body, PRODUCT)
        self.assertEqual(detect.inspect(response)["outcome"], "success")
        meta = response.meta["browser_capture"]
        self.assertIsNone(meta["rendered_dom_path"])
        self.assertEqual(meta['snapshot_kind'], 'raw_response_html')
        self.assertEqual(len(list(capture.run_dir.glob('*.body.gz'))), 1)
        self.assertFalse(list(capture.run_dir.glob('*_rendered_dom.html')))

    def test_monitor_records_real_browser_stages_without_extra_navigation(self):
        from amazon_pages.utils.telemetry import BrowserStages
        directory=self.out/'monitor_probe'
        prior=self.transport.telemetry
        self.transport.telemetry=BrowserStages(directory,'fixture_worker')
        try:
            with patch.object(self.transport,'navigate',wraps=self.transport.navigate) as navigate:
                response,capture=self.fetch('/product')
            self.assertEqual(navigate.call_count,1)
            self.assertEqual(detect.inspect(response)['outcome'],'success')
            stages=[json.loads(s) for s in (directory/'browser_stages.jsonl').read_text('utf-8').splitlines()]
            self.assertTrue({'driver_get','frame_tree','main_document_wait','response_body','request'} <= {s['stage'] for s in stages})
            self.assertTrue(any(s['stage']=='response_body' for s in response.meta['browser_capture']['stage_timings']))
        finally:
            self.transport.telemetry=prior

    def test_dynamic_product_selects_one_dom_snapshot_with_correct_hash_and_status(self):
        response, capture = self.fetch('/dynamic_product')
        meta = response.meta['browser_capture']
        self.assertEqual(detect.inspect(response)['outcome'], 'success')
        self.assertEqual(response.status, meta['final_document']['status'])
        self.assertEqual(meta['snapshot_kind'], 'rendered_dom')
        self.assertEqual(meta['body_representation'], 'rendered_dom_utf8')
        self.assertEqual(meta['dom_fallback']['raw_outcome'], 'parse_failed')
        self.assertNotEqual(meta['raw_response_sha256'], meta['rendered_dom_sha256'])
        record = capture.last_product_response
        self.assertEqual(meta['rendered_dom_path'], record['storage_path'])
        self.assertEqual(hashlib.sha256(response.body).hexdigest(), record['body_sha256'])
        self.assertEqual(meta['rendered_dom_sha256'], record['body_sha256'])
        self.assertEqual(gzip.decompress(Path(record['storage_path']).read_bytes()), response.body)
        self.assertEqual(len(list(capture.run_dir.glob('*.body.gz'))), 1)
        self.assertFalse(list(capture.run_dir.glob('*_rendered_dom.html')))

    def test_unrecognized_raw_shell_still_waits_for_deferred_identity(self):
        response, capture = self.fetch('/deferred_dynamic_product')
        self.assertEqual(detect.inspect(response)['outcome'], 'success')
        self.assertEqual(response.meta['browser_capture']['snapshot_kind'], 'rendered_dom')
        self.assertEqual(len(list(capture.run_dir.glob('*.body.gz'))), 1)

    def test_dynamic_login_is_not_promoted_to_product(self):
        response, _ = self.fetch('/dynamic_blocked')
        self.assertEqual(detect.inspect(response)['page_kind'], 'login')
        self.assertEqual(response.meta['browser_capture']['snapshot_kind'], 'rendered_dom')

    def test_known_nonproduct_pages_keep_raw_without_dom_reads(self):
        self.transport.open() if self.transport.driver is None else None
        with patch.object(type(self.transport.driver), 'page_source', new_callable=PropertyMock,
                          side_effect=AssertionError('known template must not request DOM')):
            for path, outcome in [('/missing', 'page_not_found'), ('/gate', 'restricted_access'),
                                  ('/region', 'service_region_unavailable'),
                                  ('/identity_mismatch', 'identity_mismatch'), ('/robots.txt', None)]:
                response, capture = self.fetch(path)
                self.assertEqual(response.meta['browser_capture']['snapshot_kind'], 'raw_response_html')
                if outcome:
                    self.assertEqual(detect.inspect(response)['outcome'], outcome)
                self.assertFalse(list(capture.run_dir.glob('*_rendered_dom.html')))

    def test_optional_dom_failure_keeps_raw_for_review_without_retry(self):
        from selenium.common.exceptions import TimeoutException
        self.transport.open() if self.transport.driver is None else None
        with patch.object(type(self.transport.driver), 'page_source', new_callable=PropertyMock,
                          side_effect=TimeoutException('local optional DOM fixture')), \
             patch.object(self.transport, 'navigate', wraps=self.transport.navigate) as nav:
            response, capture = self.fetch('/wrong')
        self.assertEqual(nav.call_count, 1)
        self.assertEqual(detect.inspect(response)['outcome'], 'parse_failed')
        self.assertEqual(response.meta['browser_capture']['dom_fallback']['status'], 'unavailable')
        self.assertTrue(Path(capture.last_product_response['storage_path']).is_file())

    def test_session_ua_failure_does_not_fail_or_repeat_product_navigation(self):
        from selenium.common.exceptions import TimeoutException
        self.transport.open() if self.transport.driver is None else None
        prior = self.transport.ua_observation, self.transport._ua_session_id
        execute_script = self.transport.driver.execute_script
        def optional_failure(script, *args):
            if script == 'return navigator.userAgent':
                raise TimeoutException('injected local UA metadata failure')
            return execute_script(script, *args)
        try:
            self.transport._ua_session_id = None
            with patch.object(self.transport.driver, 'execute_script', side_effect=optional_failure) as scripts, \
                 patch.object(self.transport, 'navigate', wraps=self.transport.navigate) as navigation:
                self.transport.cache_session_user_agent()
                for _ in range(2):
                    response, capture = self.fetch('/product')
                    self.assertEqual(response.status, 200)
                    self.assertEqual(detect.inspect(response)['outcome'], 'success')
                    meta = response.meta['browser_capture']
                    self.assertIsNone(meta['navigator_user_agent'])
                    self.assertEqual(meta['user_agent_observation']['status'], 'unavailable')
                    self.assertEqual(meta['user_agent_observation']['configured_user_agent'], settings.USER_AGENT)
                    self.assertIsNone(meta['rendered_dom_path'])
                    self.assertTrue(Path(capture.last_product_response['storage_path']).is_file())
                self.assertEqual(navigation.call_count, 2)
                self.assertEqual(sum(c.args[0] == 'return navigator.userAgent' for c in scripts.call_args_list), 1)
        finally:
            self.transport.ua_observation, self.transport._ua_session_id = prior

    def test_product_captures_reuse_session_ua_without_remote_reads(self):
        self.transport.open() if self.transport.driver is None else None
        initial = dict(self.transport.ua_observation)
        self.assertEqual(initial['status'], 'available')
        with patch.object(self.transport.driver, 'execute_script', wraps=self.transport.driver.execute_script) as scripts:
            for _ in range(2):
                response, _ = self.fetch('/product')
                self.assertEqual(response.meta['browser_capture']['user_agent_observation'], initial)
            self.assertFalse(any(c.args[0] == 'return navigator.userAgent' for c in scripts.call_args_list))

    def test_actual404(self):
        response, _ = self.fetch("/missing")
        self.assertEqual(response.status, 404)
        self.assertEqual(detect.inspect(response)["outcome"], "page_not_found")

    def test_gate200_is_restricted(self):
        response, _ = self.fetch("/gate")
        self.assertEqual(response.status, 200)
        self.assertEqual(detect.inspect(response)["outcome"], "restricted_access")

    def test_recommendation_not_identity(self):
        response, _ = self.fetch("/wrong")
        self.assertEqual(detect.inspect(response)["outcome"], "parse_failed")

    def test_redirect_status_and_chain(self):
        response, _ = self.fetch("/redirect")
        self.assertEqual(response.status, 200)
        self.assertEqual(response.meta["browser_capture"]["redirects"][0]["status"], 302)

    def test_current_robots_body(self):
        response, capture = self.fetch("/robots.txt")
        self.assertEqual(response.body, b"User-agent: *\nAllow: /\n")
        self.assertTrue(capture.robots["allowed_for_target"])

    def test_human_wait_observes_local_simulated_navigation_and_revisits_target(self):
        @contextlib.contextmanager
        def connection():
            yield object()
        capture = PilotCapture(self.out, uuid.uuid4().hex, self.origin + "/trial", settings.USER_AGENT)
        capture.attempt_id = 1
        self.crawler.spider.capture, self.crawler.spider.dsn = capture, "fixture"
        self.transport.open() if self.transport.driver is None else None
        self.transport.driver.delete_all_cookies()
        req = Request(capture.target_url, meta={"asin": ASIN})
        capture.request_started(req)
        initial = self.transport.navigate(req)
        self.crawler.settings.set("HW1_MANUAL_WAIT_SECONDS", 10)
        # Simulate the visible-browser condition in this headless local fixture;
        # no human completion or production automatic click is claimed.
        prior_headless = self.crawler.settings.getbool("HW1_BROWSER_HEADLESS")
        self.crawler.settings.set("HW1_BROWSER_HEADLESS", False)
        cdp = self.transport.driver.execute_cdp_cmd
        def schedule_local_navigation(command, params):
            value = cdp(command, params)
            if command == "Network.setBlockedURLs" and not any("validateCaptcha" in p for p in params["urls"]):
                self.transport.driver.execute_script("setTimeout(() => location.href='/errors_page/validateCaptcha', 800)")
            return value
        try:
            with patch("amazon_pages.utils.db.get_pool", return_value=SimpleNamespace(connection=connection)), \
                 patch("amazon_pages.utils.db.append_live_pilot_evidence", side_effect=[2001, 2002]) as append, \
                 patch.object(self.transport.driver, "execute_cdp_cmd", side_effect=schedule_local_navigation):
                response = self.transport.wait_for_human_verification(req, initial)
                capture.response_received(req, response)
            self.assertEqual(append.call_count, 2)
            self.assertEqual(detect.inspect(response)["outcome"], "success")
            self.assertEqual(response.status, 200)
            self.assertTrue(response.meta["browser_capture"]["human_intervention"]["occurred"])
            state = json.loads((capture.run_dir / "manual_required.json").read_text(encoding="utf-8"))
            self.assertEqual(state["status"], "completed")
            self.assertEqual(len(capture.exchanges), 3)  # check, observed landing, original target
        finally:
            self.crawler.settings.set("HW1_MANUAL_WAIT_SECONDS", 0)
            self.crawler.settings.set("HW1_BROWSER_HEADLESS", prior_headless)
            self.transport.driver.delete_all_cookies()

    def test_human_wait_timeout_retains_check_and_pauses(self):
        @contextlib.contextmanager
        def connection():
            yield object()
        capture = PilotCapture(self.out, uuid.uuid4().hex, self.origin + "/gate", settings.USER_AGENT)
        capture.attempt_id = 1
        self.crawler.spider.capture, self.crawler.spider.dsn = capture, "fixture"
        request = Request(capture.target_url, meta={"asin": ASIN})
        capture.request_started(request)
        initial = self.transport.navigate(request)
        self.crawler.settings.set("HW1_MANUAL_WAIT_SECONDS", 1)
        prior_headless = self.crawler.settings.getbool("HW1_BROWSER_HEADLESS")
        self.crawler.settings.set("HW1_BROWSER_HEADLESS", False)
        try:
            with patch("amazon_pages.utils.db.get_pool", return_value=SimpleNamespace(connection=connection)), \
                 patch("amazon_pages.utils.db.append_live_pilot_evidence", return_value=2003):
                response = self.transport.wait_for_human_verification(request, initial)
            self.assertIs(response, initial)
            self.assertEqual(response.status, 200)
            self.assertTrue(capture.pause_path.exists())
            state = json.loads((capture.run_dir / "manual_required.json").read_text(encoding="utf-8"))
            self.assertEqual(state["status"], "timed_out")
            self.assertTrue(Path(capture.last_product_response["storage_path"]).exists())
        finally:
            self.crawler.settings.set("HW1_MANUAL_WAIT_SECONDS", 0)
            self.crawler.settings.set("HW1_BROWSER_HEADLESS", prior_headless)
            capture.pause_path.unlink(missing_ok=True)

    def test_controlled_continue_then_one_original_revisit(self):
        @contextlib.contextmanager
        def connection():
            yield object()
        capture = PilotCapture(self.out, uuid.uuid4().hex, self.origin + "/trial", settings.USER_AGENT)
        if self.transport.driver is not None:
            self.transport.driver.delete_all_cookies()
        capture.attempt_id = 1
        self.crawler.spider.capture, self.crawler.spider.dsn = capture, "fixture"
        robot = Request(self.origin + "/robots.txt", meta={"dont_obey_robotstxt": True})
        capture.request_started(robot)
        capture.response_received(robot, self.transport.navigate(robot))
        request = Request(capture.target_url, meta={"asin": ASIN})
        capture.request_started(request)
        from amazon_pages.utils.parallel_batch import load_config, worker_settings
        production = load_config(ROOT / 'scrapy/config/parallel.overnight.json')
        values = worker_settings(production, 'fixture', 'worker_01', self.out, self.out / 'gate', self.out / 'pause')
        keys = ('HW1_CONTINUE_ONCE', 'HW1_CONTINUE_AUTOMATIC_CLICK', 'HW1_MANUAL_WAIT_SECONDS')
        prior = {key: self.crawler.settings.get(key) for key in keys}
        self.crawler.settings.setdict({key: values[key] for key in keys})
        try:
            with patch("amazon_pages.utils.db.get_pool", return_value=SimpleNamespace(connection=connection)), \
                 patch("amazon_pages.utils.db.append_live_pilot_evidence", side_effect=[1001, 1002]) as append:
                response = self.transport.process_request(request)
                capture.response_received(request, response)
                self.assertEqual(append.call_count, 2)
            self.assertEqual(detect.inspect(response)["outcome"], "success")
            self.assertEqual(len(capture.exchanges), 4)  # robots, gate, click landing, revisit
            self.assertEqual(capture.exchanges[1]["registered_evidence_id"], 1001)
            self.assertEqual(capture.exchanges[2]["registered_evidence_id"], 1002)
            self.assertEqual(response.url, capture.target_url)
        finally:
            self.crawler.settings.setdict(prior)

    def test_checkpoint_post_and_repeated_gate_are_bounded(self):
        @contextlib.contextmanager
        def connection():
            yield object()
        from amazon_pages.middlewares import PilotTrafficMiddleware, PilotResponseStop
        for path, expected in (('/checkpoint_trial', 'success'), ('/checkpoint_repeat', 'restricted_access'),
                               ('/checkpoint_denied', 'restricted_access')):
            self.transport.open() if self.transport.driver is None else None
            self.transport.driver.delete_all_cookies()
            capture = PilotCapture(self.out, uuid.uuid4().hex, self.origin+path, settings.USER_AGENT)
            capture.attempt_id = 1
            self.crawler.spider.capture, self.crawler.spider.dsn = capture, 'fixture'
            robot = Request(self.origin+'/robots.txt', meta={'dont_obey_robotstxt': True})
            capture.request_started(robot)
            capture.response_received(robot, self.transport.navigate(robot))
            request = Request(capture.target_url, meta={'asin': ASIN})
            capture.request_started(request)
            before = Handler.checkpoint_posts
            keys = ('HW1_CONTINUE_ONCE', 'HW1_CONTINUE_AUTOMATIC_CLICK', 'HW1_MANUAL_WAIT_SECONDS')
            prior = {k:self.crawler.settings.get(k) for k in keys}
            self.crawler.settings.setdict(dict(zip(keys, (True, True, 0))))
            try:
                with patch('amazon_pages.utils.db.get_pool', return_value=SimpleNamespace(connection=connection)), \
                     patch('amazon_pages.utils.db.append_live_pilot_evidence', return_value=3001):
                    result = self.transport.process_request(request)
                self.assertEqual(Handler.checkpoint_posts-before, 1)
                self.assertEqual(detect.inspect(result)['outcome'], expected)
                self.assertEqual(result.status, 403 if path == '/checkpoint_denied' else 200)
                if expected == 'restricted_access':
                    middleware = PilotTrafficMiddleware.from_crawler(self.crawler)
                    with self.assertRaises(PilotResponseStop):
                        middleware.process_response(request, result)
                    self.assertTrue(capture.pause_path.exists())
                    capture.pause_path.unlink()
                else:
                    self.assertTrue(any(x['status'] == 303 for x in result.meta['browser_capture'].get('redirects', [])) or
                                    any(x.get('registered_evidence_id') for x in capture.exchanges))
            finally:
                self.crawler.settings.setdict(prior)

    def test_subframe_does_not_supply_main_status(self):
        log = {"message": json.dumps({"message": {"method": "Network.responseReceived", "params": {
            "type": "Document", "frameId": "sub", "requestId": "1", "response": {"url": "https://other/", "status": 200}}}})}
        self.assertEqual(document_events([log], "main")[0], [])

    def test_changed_page_during_click_is_observed(self):
        from selenium.common.exceptions import NoSuchElementException
        capture = PilotCapture(self.out, uuid.uuid4().hex, self.origin + "/product", settings.USER_AGENT)
        self.crawler.spider.capture = capture
        request = Request(self.origin + "/gate", meta={"asin": ASIN})
        capture.request_started(request)
        def changed_page():
            self.transport.driver.get(self.origin + "/landing")
            raise NoSuchElementException("fixture: page changed before button lookup")
        response = self.transport.navigate(request, changed_page)
        self.assertEqual(response.status, 200)
        self.assertEqual(response.url, self.origin + "/landing")
        self.assertEqual(response.meta["browser_capture"]["action_not_performed"], "button_missing_after_delay")
        self.assertIsNone(response.meta["browser_capture"]["navigation_error_type"])

    def test_one_browser_keeps_cookie_across_product_captures(self):
        first, _ = self.fetch("/product")
        session = first.meta["browser_capture"]["browser_session_sha256"]
        self.transport.driver.add_cookie({"name": "fixture_passed", "value": "yes", "path": "/"})
        second, _ = self.fetch("/next_product")
        self.assertEqual(detect.inspect(second)["outcome"], "success")
        self.assertEqual(second.meta["browser_capture"]["browser_session_sha256"], session)

    def test_complete_main_does_not_wait_for_slow_iframe(self):
        started = time.monotonic()
        response, _ = self.fetch("/slow_aux_product")
        self.assertLess(time.monotonic() - started, 3.5)
        self.assertTrue(response.meta["browser_capture"]["main_document_finished"])
        self.assertEqual(detect.inspect(response)["outcome"], "success")

    def test_complete_main_does_not_wait_for_deferred_script(self):
        self.transport.open() if self.transport.driver is None else None
        Handler.deferred_script_finished.clear()
        started = time.monotonic()
        response, capture = self.fetch('/slow_deferred_product')
        self.assertLess(time.monotonic() - started, 4.5)
        self.assertFalse(Handler.deferred_script_finished.is_set())
        self.assertEqual(detect.inspect(response)['outcome'], 'success')
        self.assertTrue(response.meta['browser_capture']['main_document_finished'])
        self.assertEqual(response.meta['browser_capture']['snapshot_kind'], 'raw_response_html')
        self.assertEqual(gzip.decompress(Path(capture.last_product_response['storage_path']).read_bytes()), response.body)
        # The next target can proceed in the same browser while the previous
        # page's optional script is still outstanding.
        following, _ = self.fetch('/product')
        self.assertEqual(detect.inspect(following)['outcome'], 'success')

    def test_incomplete_main_never_succeeds_with_matching_asin(self):
        try:
            response, _ = self.fetch("/incomplete_product")
        except BrowserDocumentTimeout as error:
            self.assertEqual(error.http_status, 200)
            meta = json.loads((self.crawler.spider.capture.run_dir / "001_browser.json").read_text(encoding="utf-8"))
            self.assertFalse(meta["main_document_finished"])
            self.assertFalse(meta["body_available"])
        else:
            self.assertEqual(response.status, 200)
            self.assertFalse(response.meta["browser_capture"]["main_document_finished"])
            self.assertEqual(detect.inspect(response)["outcome"], "timeout")

    def test_complete_main_survives_auxiliary_navigation_timeout(self):
        from selenium.common.exceptions import TimeoutException
        capture = PilotCapture(self.out, uuid.uuid4().hex, self.origin + "/product", settings.USER_AGENT)
        self.crawler.spider.capture = capture
        request = Request(capture.target_url, meta={"asin": ASIN})
        capture.request_started(request)
        def auxiliary_timeout():
            self.transport.driver.get(request.url)
            raise TimeoutException("fixture: main document completed, auxiliary wait timed out")
        response = self.transport.navigate(request, auxiliary_timeout)
        self.assertTrue(response.meta["browser_capture"]["main_document_finished"])
        self.assertTrue(response.meta["browser_capture"]["auxiliary_navigation_timeout"])
        self.assertEqual(detect.inspect(response)["outcome"], "success")

    def test_metadata_storage_failure_keeps_known_http_status(self):
        capture = PilotCapture(self.out, uuid.uuid4().hex, self.origin + "/product", settings.USER_AGENT)
        self.crawler.spider.capture = capture
        request = Request(capture.target_url, meta={"asin": ASIN})
        capture.request_started(request)
        with patch("amazon_pages.browser.atomic_json", side_effect=PermissionError(13, "fixture_storage_locked")):
            with self.assertRaises(PermissionError) as caught:
                self.transport.process_request(request)
        self.assertEqual(caught.exception.http_status, 200)
        self.assertEqual(caught.exception.final_url, request.url)
        self.assertTrue(request.meta["browser_capture"]["main_document_finished"])
        self.assertFalse(list(capture.run_dir.glob("*.body.gz")))


if __name__ == "__main__":
    result = unittest.TextTestRunner(verbosity=2, failfast=True).run(unittest.defaultTestLoader.loadTestsFromTestCase(BrowserTransportTest))
    atomic_json(ROOT / "output/stage5/browser_acceptance.json", {
        "passed": result.wasSuccessful(), "tests_run": result.testsRun, "failures": len(result.failures),
        "errors": len(result.errors), "amazon_requests": 0, "artifacts": str(BrowserTransportTest.out)})
    raise SystemExit(0 if result.wasSuccessful() else 1)
