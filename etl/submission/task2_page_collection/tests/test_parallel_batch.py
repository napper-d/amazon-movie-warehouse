"""Multiprocess spacing/config guards; optional two real Chrome local fixture."""
import json
import multiprocessing as mp
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import patch

from amazon_pages.utils.navigation_gate import NavigationGate, SourcePausedError
from amazon_pages.utils.parallel_batch import Config, load_config, split_targets, worker_settings, worker_cli_settings, reconcile_running
from amazon_pages.utils.stage2_db import ROOT


def gate_worker(path, worker, count, ready):
    ready.wait(20)
    gate = NavigationGate(path)
    for _ in range(count):
        gate.acquire(worker, "http://fixture/", worker_interval=0.03)


def chrome_worker(path, folder, origin, worker, ready):
    from scrapy.settings import Settings
    from scrapy.http import Request
    from amazon_pages import settings
    from amazon_pages.browser import SeleniumTransport
    from amazon_pages.utils.live_capture import PilotCapture, atomic_json
    from amazon_pages.utils import detect
    out = Path(folder) / worker
    config = Settings({k: v for k, v in vars(settings).items() if k.isupper()})
    config.setdict({"HW1_SELENIUM_ENABLED": True, "HW1_BROWSER_HEADLESS": True,
        "HW1_BROWSER_NO_SANDBOX": False, "HW1_BROWSER_PROFILE": str(out / "profile"),
        "HW1_BROWSER_IMAGES": False, "HW1_NAVIGATION_GATE": path, "HW1_WORKER_ID": worker,
        "HW1_WORKER_INTERVAL": 0, "DOWNLOAD_TIMEOUT": 15})
    capture = PilotCapture(out, "capture", origin + "/dp/B000000001/", config["USER_AGENT"])
    capture.pause_path = Path(folder) / "source_pause.json"
    crawler = SimpleNamespace(settings=config, spider=SimpleNamespace(capture=capture))
    browser = SeleniumTransport(crawler)
    results = []
    try:
        browser.open()
        atomic_json(out / "browser_open.json", {"pid": os.getpid(), "opened_at": time.time()})
        ready.wait(60)
        for _ in range(2):
            # Bypass the DB dispatch hook only for this isolated transport fixture.
            req = Request(capture.target_url, meta={"asin": "B000000001", "dont_obey_robotstxt": True})
            capture.request_started(req)
            capture.exchanges[-1]["kind"] = "product"
            response = browser.navigate(req)
            capture.response_received(req, response)
            result = detect.inspect(response)
            results.append({"outcome": result["outcome"], "status": response.status,
                            "session": response.meta["browser_capture"]["browser_session_sha256"]})
        atomic_json(out / "fixture_result.json", {"results": results, "finished_at": time.time()})
    finally:
        browser.close()


class FixtureHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        time.sleep(0.2)
        body = b'<html><input id="ASIN" value="B000000001"><span id="productTitle">Local product</span></html>'
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except ConnectionError:
            pass  # Chrome may cancel favicon/subresource requests on close.

    def log_message(self, *args):
        pass


class ParallelTests(unittest.TestCase):
    def test_startup_logging_keeps_versions_without_optional_wmi_platform_query(self):
        from scrapy.settings import Settings
        from scrapy.utils.log import log_scrapy_info
        values=worker_settings(Config(),'fixture','worker_01',Path('.'),Path('gate'),Path('pause'))
        self.assertTrue(values['LOG_VERSIONS'])
        self.assertNotIn('platform',[name.lower() for name in values['LOG_VERSIONS']])
        arguments = worker_cli_settings(values)
        cli_values = dict(argument.split('=', 1) for argument in arguments[1::2])
        parsed = Settings(cli_values)
        self.assertEqual(parsed.getlist('LOG_VERSIONS'), values['LOG_VERSIONS'])
        with patch('platform.platform',side_effect=KeyError('Architecture')) as platform_query:
            log_scrapy_info(parsed)
        platform_query.assert_not_called()

    def test_worker_cli_preserves_dictionary_and_list_setting_types(self):
        from scrapy.settings import Settings
        values = {'DICT': {'enabled': True, 'limits': [1, 2]},
                  'LIST': ['lxml', 'Scrapy'], 'TUPLE': ('one', 'two'), 'EMPTY': []}
        arguments = worker_cli_settings(values)
        parsed = Settings(dict(argument.split('=', 1) for argument in arguments[1::2]))
        self.assertEqual(parsed.getdict('DICT'), values['DICT'])
        for key in ('LIST', 'TUPLE', 'EMPTY'):
            self.assertEqual(parsed.getlist(key), list(values[key]))

    def test_real_scrapy_cli_starts_with_serialized_worker_settings(self):
        """Exercise -s parsing and CrawlerProcess startup, without requests or DB access."""
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            marker = folder / 'startup.json'
            values = worker_settings(Config(), 'fixture', 'worker_01', folder,
                                     folder / 'gate', folder / 'pause')
            values['LOG_FILE'] = str(folder / 'spider.log')
            result = subprocess.run([
                sys.executable, '-m', 'scrapy', 'runspider',
                str(ROOT / 'tests/fixtures/startup_cli_spider.py'),
                '-a', f'result_file={marker}', *worker_cli_settings(values)],
                cwd=ROOT / 'scrapy/amazon_pages', capture_output=True,
                text=True, encoding='utf-8', errors='replace', timeout=45,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            diagnostics = result.stdout + result.stderr
            if (folder / 'spider.log').exists():
                diagnostics += (folder / 'spider.log').read_text(encoding='utf-8')
            self.assertEqual(result.returncode, 0, diagnostics)
            self.assertTrue(marker.is_file(), diagnostics)
            proof = json.loads(marker.read_text(encoding='utf-8'))
            self.assertEqual(proof['log_versions'], values['LOG_VERSIONS'])
            self.assertEqual(proof['requests'], 0)
            self.assertEqual(proof['reason'], 'finished')

    def test_continue_and_human_wait_configuration_reaches_workers(self):
        config = load_config(ROOT / 'scrapy/config/parallel.overnight.json')
        values = worker_settings(config, 'fixture', 'worker_04', Path('fixture'), Path('gate'), Path('pause'))
        self.assertTrue(values['HW1_CONTINUE_ONCE'])
        self.assertTrue(values['HW1_CONTINUE_AUTOMATIC_CLICK'])
        self.assertEqual(values['HW1_MANUAL_WAIT_SECONDS'], 300)
        self.assertTrue(values['HW1_MANUAL_VERIFICATION_WAIT'])
        config.continue_automatic_click = False
        self.assertFalse(worker_settings(config, 'fixture', 'worker_04', Path('fixture'), Path('gate'), Path('pause'))['HW1_CONTINUE_ONCE'])
        with self.assertRaises(ValueError):
            Config(continue_automatic_click='true').validate()

    def test_config_bounds_and_unknown_keys(self):
        for options in ({"workers": 0}, {"workers": 33}, {"global_interval": 0},
                        {"global_interval": float("nan")}, {"limit": 0}, {"chunk_size": 201},
                        {"headless": "false"}, {"transient_retries": 2}, {"retry_delay": 1},
                        {"observation_seconds": 601}, {"observation_seconds": 1, "headless": True},
                        {"reviewed_pause_sha256": "not-a-hash"}):
            with self.assertRaises(ValueError):
                Config(**options).validate()
        with self.assertRaises(ValueError):
            Config(defer_japan_redirect='false').validate()
        for options in ({"manual_wait_seconds": 301}, {"manual_wait_seconds": 300, "headless": True}):
            with self.assertRaises(ValueError):
                Config(**options).validate()
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / "config.json"
            file.write_text('{"unknown":1}', encoding="utf-8")
            with self.assertRaises(ValueError):
                load_config(file)

    def test_cli_overrides_file(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.json"
            path.write_text('{"workers":4,"global_interval":10}', encoding="utf-8")
            config = load_config(path, {"workers": 2, "global_interval": 5, "budget": None})
            self.assertEqual((config.workers, config.global_interval, config.budget), (2, 5, 1200))

    def test_one_persistent_session_per_worker_without_duplicate_targets(self):
        targets = [f"B{i:09d}" for i in range(1003)]
        lanes = split_targets(targets, 4)
        flattened = [a for lane in lanes for chunk in lane for a in chunk]
        self.assertEqual(sorted(flattened), sorted(targets))
        self.assertEqual(len(set(flattened)), len(flattened))
        self.assertTrue(all(len(lane) == 1 for lane in lanes))
        self.assertEqual([len(lane[0]) for lane in lanes], [251, 251, 251, 250])
        self.assertEqual([list(lane) for lane in split_targets(targets[:2], 4)],
                         [[[targets[0]]], [[targets[1]]], [], []])

    def test_workers_have_separate_profiles_shared_pause_and_gate(self):
        a = worker_settings(Config(), "batch", "worker_01", ROOT / "output/test", Path("gate"), Path("pause"))
        b = worker_settings(Config(), "batch", "worker_02", ROOT / "output/test", Path("gate"), Path("pause"))
        for key in ("HW1_BROWSER_PROFILE", "HW1_WORKER_CAPTURE_DIR"):
            self.assertNotEqual(a[key], b[key])
        for key in ("HW1_NAVIGATION_GATE", "HW1_SOURCE_PAUSE_PATH"):
            self.assertEqual(a[key], b[key])
        self.assertFalse(a["RETRY_ENABLED"])
        self.assertFalse(a["HW1_CONTINUE_ONCE"])
        self.assertTrue(a["HW1_DEFER_JAPAN_REDIRECT"])
        self.assertTrue(a['HW1_PERSISTENT_BROWSER'])
        self.assertEqual(a['HW1_SESSION_TARGET_LIMIT'], Config().limit)
        self.assertEqual(a['HW1_RESULT_CHUNK_SIZE'], Config().chunk_size)

    def test_processes_share_spacing_and_no_future_burst(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "gate.sqlite3"
            gate = NavigationGate.create(path, 0.07, 30)
            ctx = mp.get_context("spawn")
            ready = ctx.Event()
            children = [ctx.Process(target=gate_worker, args=(str(path), str(i), 3, ready)) for i in range(2)]
            for child in children:
                child.start()
            ready.set()
            for child in children:
                child.join(25)
                if child.is_alive():
                    child.terminate()
                    child.join()
                self.assertEqual(child.exitcode, 0)
            summary = gate.summary()
            self.assertEqual(len(summary["admissions"]), 6)
            self.assertTrue(summary["spacing_passed"])
            time.sleep(0.15)
            gate.acquire("third", "fixture")
            gate.acquire("third", "fixture")
            self.assertTrue(gate.summary()["spacing_passed"])

    def test_stop_pause_file_and_deadline_prevent_admission(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            gate = NavigationGate.create(path / "gate", 0.1, 30)
            gate.acquire("one", "fixture")
            gate.stop("verification")
            gate.stop("later_reason")
            with self.assertRaises(SourcePausedError):
                gate.acquire("two", "fixture")
            self.assertEqual(gate.summary()["stopped"], "verification")
            gate = NavigationGate.create(path / "second", 0.1, 30)
            (path / "pause.json").write_text("{}")
            with self.assertRaises(SourcePausedError):
                gate.acquire("two", "fixture", path / "pause.json")
            gate = NavigationGate.create(path / "third", 0.1, 0.01)
            time.sleep(0.02)
            with self.assertRaises(SourcePausedError):
                gate.acquire("two", "fixture")

    def test_parent_reconciliation_closes_only_its_running_attempts(self):
        conn = SimpleNamespace(execute=lambda query, params: SimpleNamespace(fetchall=lambda: [
            (10, {"product_request_dispatched": True, "run_dir": "fixture"}),
            (11, {"product_request_dispatched": False, "previous_queue": {"crawl_status": "pending"}})]))
        with patch("amazon_pages.utils.parallel_batch.db.finish_live_pilot") as close:
            rows = reconcile_running(conn, "fixture_batch")
        self.assertEqual(len(rows), 2)
        self.assertEqual([c.kwargs["queue_status"] for c in close.call_args_list], ["manual_review", "pending"])
        self.assertTrue(all(c.kwargs["outcome"] == "interrupted" for c in close.call_args_list))

    def test_shared_pause_preserves_restriction_cause_on_robots_cancellation(self):
        from scrapy.http import Request
        from amazon_pages.middlewares import PilotTrafficMiddleware
        from amazon_pages.utils.live_capture import PilotCapture
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            gate = NavigationGate.create(folder / "gate", 0.1, 30)
            capture = PilotCapture(folder, "capture", "https://www.amazon.com/dp/B000000001/", "fixture")
            capture.navigation_gate = gate.path
            capture.pause("restricted_or_login_response")
            middleware = PilotTrafficMiddleware.from_crawler(SimpleNamespace(spider=SimpleNamespace(capture=capture)))
            req = Request("https://www.amazon.com/robots.txt", meta={"dont_obey_robotstxt": True})
            middleware.process_exception(req, SourcePausedError("shared_source_pause"))
            capture.pause("later_interruption")
            self.assertEqual(json.loads(capture.pause_path.read_text(encoding="utf-8"))["reason"], "restricted_or_login_response")
            self.assertEqual(gate.summary()["stopped"], "restricted_or_login_response")

    def test_interrupted_worker_keeps_known_http_without_fake_evidence(self):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "001_browser.json").write_text(json.dumps({"final_document": {
                "status": 200, "url": "https://www.amazon.com/dp/B000000001/"}}), encoding="utf-8")
            conn = SimpleNamespace(execute=lambda query, params: SimpleNamespace(fetchall=lambda: [
                (10, {"product_request_dispatched": True, "run_dir": folder})]))
            with patch("amazon_pages.utils.parallel_batch.db.finish_live_pilot") as close:
                repaired = reconcile_running(conn, "batch")
            self.assertEqual(close.call_args.kwargs["http_status"], 200)
            self.assertNotIn("evidence", close.call_args.kwargs)
            self.assertTrue(repaired[0]["unregistered_files_require_review"])

    def test_manual_wait_holds_followups_but_allows_second_initial_probe(self):
        with tempfile.TemporaryDirectory() as folder:
            gate = NavigationGate.create(Path(folder) / "gate", 0.01, 10)
            gate.acquire("one", "https://fixture/robots.txt")
            gate.acquire("one", "https://fixture/dp/first")
            gate.manual_wait("one", True)
            gate.acquire("two", "https://fixture/robots.txt")
            gate.acquire("two", "https://fixture/dp/second")
            completed = threading.Event()
            errors = []
            def next_request():
                try:
                    gate.acquire("two", "https://fixture/dp/third")
                    completed.set()
                except Exception as exc:
                    errors.append(type(exc).__name__)
            thread = threading.Thread(target=next_request)
            thread.start()
            time.sleep(0.15)
            self.assertFalse(completed.is_set())
            gate.manual_wait("one", False)
            thread.join(3)
            self.assertTrue(completed.is_set())
            self.assertFalse(errors)
            self.assertTrue(gate.summary()["spacing_passed"])

    def test_only_recognized_http200_check_can_wait_for_human(self):
        from scrapy.http import HtmlResponse, Request
        from amazon_pages.browser import manual_verification_gate
        gate = b'<form action="/errors_page/validateCaptcha"><button>Continue shopping</button></form>'
        for status in (200, 403, 429):
            req = Request("https://www.amazon.com/dp/B000000001/", meta={"asin": "B000000001"})
            response = HtmlResponse(req.url, request=req, status=status, body=gate, encoding="utf-8")
            self.assertEqual(manual_verification_gate(response), status == 200)
        response = HtmlResponse(req.url, request=req, status=200, body=b'<form action="/ap/signin"><input type="password"></form>', encoding="utf-8")
        self.assertFalse(manual_verification_gate(response))

    @unittest.skipUnless(os.getenv("HW1_REAL_BROWSER_TEST") == "1", "explicit real-browser fixture flag required")
    def test_two_chromes_against_local_fixed_server(self):
        folder = ROOT / "output/stage18/local_browser" / str(time.time_ns())
        folder.mkdir(parents=True)
        server = ThreadingHTTPServer(("127.0.0.1", 0), FixtureHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        children = []
        try:
            path = folder / "gate.sqlite3"
            gate = NavigationGate.create(path, 0.3, 300)
            ctx = mp.get_context("spawn")
            ready = ctx.Barrier(2)
            for worker in ("one", "two"):
                child = ctx.Process(target=chrome_worker, args=(str(path), str(folder),
                    f"http://127.0.0.1:{server.server_port}", worker, ready))
                child.start()
                children.append(child)
            for child in children:
                child.join(180)
                self.assertEqual(child.exitcode, 0)
            results = [json.loads((folder / w / "fixture_result.json").read_text(encoding="utf-8")) for w in ("one", "two")]
            self.assertTrue(all(r["outcome"] == "success" and r["status"] == 200 for x in results for r in x["results"]))
            self.assertEqual(len({r["session"] for x in results for r in x["results"]}), 2)
            opened = [json.loads((folder / w / "browser_open.json").read_text()) for w in ("one", "two")]
            self.assertLess(max(x["opened_at"] for x in opened), min(x["finished_at"] for x in results))
            self.assertTrue(gate.summary()["spacing_passed"])
            from amazon_pages.utils.live_capture import atomic_json
            atomic_json(folder / "acceptance.json", {"passed": True, "sessions": 2, "products": 4,
                "website_requests": 0, "database_writes": 0, "gate": gate.summary()})
            print("two_browser_fixture_evidence=" + str(folder), flush=True)
        finally:
            for child in children:
                if child.is_alive():
                    child.terminate()
                    child.join(10)
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
