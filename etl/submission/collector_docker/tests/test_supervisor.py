"""Cooldown persistence, stop handling and real process/browser restart checks."""
import contextlib
import datetime as dt
import io
import json
import os
from pathlib import Path
import signal
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from collector.cli import DEFAULTS
from collector.core.utils.live_capture import atomic_json
from collector.storage import Store, digest, single_writer
from collector.supervisor import cool_down, supervise
from test_storage import sample


class Clock:
    def __init__(self):
        self.current = dt.datetime(2026, 10, 26, 15, tzinfo=dt.timezone.utc)
        self.slept = 0
    def now(self):
        return self.current
    def sleep(self, seconds):
        self.slept += seconds
        self.current += dt.timedelta(seconds=seconds)


class SupervisorTests(unittest.TestCase):
    def setUp(self):
        parent = Path(os.getenv('FILECOLLECTOR_TEST_ROOT', str(Path(__file__).resolve().parents[1]/'test-data')))
        parent.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=parent)
        self.root = Path(self.temp.name).resolve()
        self.asins = ['B000000001', 'B000000002', 'B000000003']
        self.input = self.root/'asins.txt'
        self.input.write_text('\n'.join(self.asins)+'\n', encoding='utf-8')
        self.c = {**DEFAULTS, 'data': str(self.root), 'input': str(self.input), 'node_id': 'test',
                  'assignment_id': 'cooldown', 'max_products': 3, 'min_free_gb': .001}
        self.store = self.load()
        self.record_failure(self.store, 1)
        self.clock = Clock()

    def tearDown(self):
        self.temp.cleanup()

    def load(self):
        return Store(self.root, self.asins, 'test', 'cooldown', 'https://www.amazon.com')

    def record_failure(self, store, number, reason='restricted_or_login_response', outcome='restricted_access'):
        cap = sample(store, self.asins[number-1], number)
        store.finish(cap, self.asins[number-1], {'outcome': outcome})
        store.seal(partial=True)
        atomic_json(self.root/'PAUSE.json', {'origin': 'www.amazon.com', 'reason': reason,
                                           'run_dir': str(cap.run_dir)})
        store.status('paused', stop_reason='source_paused')

    def wait(self, stop=None, sleeper=None):
        with patch('collector.supervisor.utcnow', self.clock.now), \
             patch('collector.supervisor.time.sleep', sleeper or self.clock.sleep), \
             contextlib.redirect_stdout(io.StringIO()):
            return cool_down(self.c, 300, [] if stop is None else stop)

    def test_full_five_minutes_preserves_bundle_and_archives_schedule(self):
        bundle = next((self.root/'exports').glob('*/bundle.tar'))
        before, pause = digest(bundle), (self.root/'PAUSE.json').read_bytes()
        self.assertTrue(self.wait())
        self.assertEqual(self.clock.slept, 300)
        history = next((self.root/'resume_history').iterdir())
        self.assertEqual((history/'PAUSE.json').read_bytes(), pause)
        schedule = json.loads((history/'AUTO_RESTART.json').read_text())
        self.assertEqual(schedule['skipped_asin'], self.asins[0])
        self.assertEqual(schedule['cooldown_seconds'], 300)
        self.assertEqual(digest(bundle), before)
        self.assertEqual(len(self.load().records), 1)

    def test_container_restart_preserves_remaining_deadline(self):
        stopped = []
        def interrupt(seconds):
            self.clock.sleep(100)
            stopped.append(signal.SIGTERM)
        self.assertFalse(self.wait(stopped, interrupt))
        scheduled = json.loads((self.root/'AUTO_RESTART.json').read_text())
        self.assertTrue(self.wait())
        self.assertEqual(self.clock.slept, 300)
        history = next((self.root/'resume_history').iterdir())
        self.assertEqual(json.loads((history/'AUTO_RESTART.json').read_text())['restart_at'], scheduled['restart_at'])

    def test_stop_file_during_wait_is_kept(self):
        def stop(seconds):
            (self.root/'STOP').write_text('operator')
            self.clock.sleep(seconds)
        self.assertFalse(self.wait(sleeper=stop))
        self.assertTrue((self.root/'STOP').exists())
        self.assertTrue((self.root/'PAUSE.json').exists())
        self.assertEqual(json.loads((self.root/'status.json').read_text())['state'], 'stopped')

    def test_changed_pause_and_disk_shortage_do_not_restart(self):
        def change(seconds):
            self.clock.sleep(300)
            atomic_json(self.root/'PAUSE.json', {'reason': 'new_operator_pause'})
        with self.assertRaisesRegex(ValueError, 'pause changed'):
            self.wait(sleeper=change)
        self.assertTrue((self.root/'PAUSE.json').exists())

    def test_low_disk_waits_then_resumes_without_losing_schedule(self):
        checks = []
        def usage(root):
            checks.append(1)
            return SimpleNamespace(free=0 if len(checks)==1 else 10*1024**3)
        with patch('collector.cli.shutil.disk_usage', side_effect=usage):
            self.assertTrue(self.wait())
        self.assertFalse((self.root/'PAUSE.json').exists())
        self.assertTrue(list((self.root/'resume_history').glob('*/AUTO_RESTART.json')))

    def test_unfinished_or_global_pause_requires_manual_recovery(self):
        atomic_json(self.root/'PAUSE.json', {'reason': 'robots_unavailable_or_unexpected_response',
                                           'run_dir': '/data/control/robots_fixture'})
        with self.assertRaisesRegex(ValueError, 'manual recovery'):
            self.wait()
        self.assertEqual(self.clock.slept, 0)
        sample(self.store, self.asins[1], 2)
        with self.assertRaisesRegex(ValueError, 'incomplete attempt'):
            self.wait()

    def test_only_one_supervisor_and_no_restart_after_normal_exit(self):
        with single_writer(self.root/'supervisor'):
            with self.assertRaisesRegex(ValueError, 'another collector'):
                supervise(self.c)
        (self.root/'PAUSE.json').unlink()
        with patch('collector.supervisor.subprocess.Popen') as launch, contextlib.redirect_stdout(io.StringIO()):
            launch.return_value.wait.return_value = 0
            launch.return_value.pid = 99999999
            self.assertEqual(supervise(self.c), 0)
            self.assertEqual(launch.call_count, 1)

    def test_two_failures_get_two_delays_and_fresh_workers(self):
        launched = []
        def launch(argv, **kwargs):
            launched.append(argv)
            store = self.load()
            number = len(store.records)+1
            if number == 2:
                self.record_failure(store, number, 'browser_error_requires_review', 'browser_error')
                code = 2
            else:
                store.finish(sample(store, self.asins[2], 3), self.asins[2], {'outcome': 'success'})
                store.seal(partial=True)
                store.status('finished')
                code = 0
            return SimpleNamespace(wait=lambda: code, pid=99999999)
        with patch('collector.supervisor.subprocess.Popen', side_effect=launch), \
             patch('collector.supervisor.utcnow', self.clock.now), \
             patch('collector.supervisor.time.sleep', self.clock.sleep), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(supervise(self.c), 0)
        self.assertEqual(self.clock.slept, 600)
        self.assertEqual(len(launched), 2)
        self.assertTrue(all(argv[1:4] == ['-m', 'collector.cli', 'run'] for argv in launched))
        self.assertEqual([r['asin'] for r in self.load().records], self.asins)
        self.assertEqual(len(list((self.root/'resume_history').iterdir())), 2)


@unittest.skipUnless(os.getenv('FILECOLLECTOR_BROWSER_TEST') == '1', 'optional Linux loopback browser test')
class RealSupervisorTest(unittest.TestCase):
    def test_real_worker_and_chrome_restart_skip_first_failure(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import threading
        import time
        paths = []
        asins = ['B000000001', 'B000000002']
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_GET(self):
                paths.append(self.path)
                if self.path == '/robots.txt':
                    body, content = b'User-agent: *\nAllow: /\n', 'text/plain'
                elif self.path == '/dp/'+asins[0]:
                    body, content = b'<html><body>Robot Check</body></html>', 'text/html'
                else:
                    body = ('<html><body><input id="ASIN" value="'+asins[1]+'">'
                            '<span id="productTitle">Fixture</span></body></html>').encode()
                    content = 'text/html'
                self.send_response(200)
                self.send_header('Content-Type', content)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory(dir=os.getenv('FILECOLLECTOR_TEST_ROOT')) as folder:
                root = Path(folder)
                source = root/'asins.txt'
                source.write_text('\n'.join(asins)+'\n')
                c = {**DEFAULTS, 'data': str(root/'data'), 'input': str(source), 'max_products': 2,
                     'node_id': 'fixture', 'assignment_id': 'restart', 'amazoncaptcha': False,
                     'continue_once': False, 'min_free_gb': .001,
                     'base_url': f'http://127.0.0.1:{server.server_port}'}
                started = time.monotonic()
                self.assertEqual(supervise(c, 1), 0)
                records = sorted((json.loads(p.read_text()) for p in (root/'data/captures').glob('*/metadata.json')),
                                 key=lambda r: r['sequence'])
                self.assertEqual([r['outcome'] for r in records], ['restricted_access', 'success'])
                self.assertEqual([p for p in paths if p.startswith('/dp/')], ['/dp/'+a for a in asins])
                sessions = {r['exchanges'][-1]['browser_capture']['browser_session_sha256'] for r in records}
                self.assertEqual(len(sessions), 2)
                self.assertGreaterEqual(time.monotonic()-started, 1)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == '__main__':
    unittest.main()
