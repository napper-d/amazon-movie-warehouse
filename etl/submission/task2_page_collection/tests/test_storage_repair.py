"""Real local filesystem sharing conflicts and local driver HTTP timeouts; no Amazon."""
import json
import threading
import time
import unittest
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import patch

from selenium.webdriver.remote.client_config import ClientConfig
from selenium.webdriver.remote.remote_connection import RemoteConnection
from urllib3.exceptions import ReadTimeoutError

from amazon_pages.browser import configure_command_timeout
from amazon_pages.utils.live_capture import atomic_bytes, atomic_json, error_details
from amazon_pages.utils.stage2_db import ROOT


class StorageRepairTests(unittest.TestCase):
    def setUp(self):
        self.out = ROOT / "output/stage13/local_storage" / uuid.uuid4().hex
        self.out.mkdir(parents=True)
        self.path = self.out / "metadata.json"

    def test_transient_real_read_handle_recovers_without_losing_json(self):
        atomic_json(self.path, {"version": 1})
        held = self.path.open("rb")
        release = threading.Timer(0.15, held.close)
        release.start()
        try:
            result = atomic_json(self.path, {"version": 2})
        finally:
            release.join()
        self.assertEqual(json.loads(self.path.read_text()), {"version": 2})
        self.assertEqual(list(self.out.glob("*.tmp")), [])

    def test_persistent_real_read_handle_keeps_old_and_staged_bytes(self):
        atomic_json(self.path, {"version": 1})
        with self.path.open("rb"):
            started = time.monotonic()
            with self.assertRaises(PermissionError) as caught:
                atomic_json(self.path, {"version": 2})
        self.assertLess(time.monotonic() - started, 5)
        details = error_details(caught.exception)
        self.assertEqual(details["atomic_write"]["step"], "replace")
        self.assertEqual(details["atomic_write"]["attempts"], 4)
        self.assertEqual(json.loads(self.path.read_text()), {"version": 1})
        staged = list(self.out.glob("metadata.json.*.tmp"))
        self.assertEqual(len(staged), 1)
        self.assertEqual(json.loads(staged[0].read_text()), {"version": 2})

    def test_unrelated_io_error_does_not_retry_or_destroy_old_file(self):
        atomic_json(self.path, {"version": 1})
        with patch("amazon_pages.utils.live_capture.os.replace", side_effect=OSError(28, "fixture_disk_full")) as replace, \
             patch("amazon_pages.utils.live_capture.time.sleep") as sleep:
            with self.assertRaises(OSError):
                atomic_json(self.path, {"version": 2})
        self.assertEqual(replace.call_count, 1)
        sleep.assert_not_called()
        self.assertEqual(json.loads(self.path.read_text()), {"version": 1})

    def test_independent_failed_writers_keep_distinct_staging_files(self):
        atomic_json(self.path, {"version": 1})
        with self.path.open("rb"), patch("amazon_pages.utils.live_capture.time.sleep"):
            for version in (2, 3):
                with self.assertRaises(PermissionError):
                    atomic_json(self.path, {"version": version})
        staged = list(self.out.glob("metadata.json.*.tmp"))
        self.assertEqual(len(staged), 2)
        self.assertEqual(sorted(json.loads(p.read_text())["version"] for p in staged), [2, 3])

    def test_driver_http_timeout_does_not_repeat_command(self):
        class SlowDriver(BaseHTTPRequestHandler):
            def do_POST(self):
                self.server.calls += 1
                time.sleep(0.4)
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(b'{"value":null}')
                except ConnectionError:
                    pass
            def log_message(self, *args):
                pass
        server = ThreadingHTTPServer(("127.0.0.1", 0), SlowDriver)
        server.calls = 0
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        url = f"http://127.0.0.1:{server.server_port}"
        executor = RemoteConnection(client_config=ClientConfig(remote_server_addr=url, keep_alive=True, timeout=5))
        try:
            original_pool = executor._conn.connection_from_url(url)
            configure_command_timeout(SimpleNamespace(command_executor=executor), 0.1)
            self.assertIsNot(executor._conn.connection_from_url(url), original_pool)
            started = time.monotonic()
            with self.assertRaises(ReadTimeoutError):
                executor._request("POST", url + "/session/fixture/url", '{}')
            self.assertLess(time.monotonic() - started, 1.5)
            self.assertEqual(server.calls, 1)
        finally:
            executor.close()
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    result = unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(StorageRepairTests))
    atomic_json(ROOT / "output/stage13/storage_acceptance.json", {"passed": result.wasSuccessful(),
        "tests_run": result.testsRun, "amazon_requests": 0, "database_writes": 0})
    raise SystemExit(0 if result.wasSuccessful() else 1)
