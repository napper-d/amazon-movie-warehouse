"""Operator resume must preserve evidence and continue only unattempted ASINs."""
import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from scrapy.http import HtmlResponse

from collector.cli import DEFAULTS, main, run
from collector.core.utils.live_capture import atomic_json
from collector.storage import Store, digest, single_writer
from test_storage import sample


class ResumeTests(unittest.TestCase):
    def setUp(self):
        parent = Path(os.getenv('FILECOLLECTOR_TEST_ROOT', str(Path(__file__).resolve().parents[1]/'test-data')))
        parent.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=parent)
        self.root = Path(self.temp.name).resolve()
        self.asins = ['B000000001', 'B000000002', 'B000000003']
        self.input = self.root/'asins.txt'
        self.input.write_text('\n'.join(self.asins)+'\n', encoding='utf-8')
        self.c = {**DEFAULTS, 'data': str(self.root), 'input': str(self.input),
                  'node_id': 'test', 'assignment_id': 'resume', 'max_products': 3, 'min_free_gb': 0.001}
        self.store = Store(self.root, self.asins, 'test', 'resume', 'https://www.amazon.com')
        self.store.finish(sample(self.store, self.asins[0], 1), self.asins[0], {'outcome': 'restricted_access'})
        self.store.seal(partial=True)
        self.pause_bytes = b'{"origin":"www.amazon.com","reason":"restricted_or_login_response"}\n'
        (self.root/'PAUSE.json').write_bytes(self.pause_bytes)
        self.store.status('paused', stop_reason='source_paused')
        self.argv = ['collector', 'resume', '--data', str(self.root), '--input', str(self.input),
                     '--node-id', 'test', '--assignment-id', 'resume']

    def tearDown(self):
        self.temp.cleanup()

    def invoke(self, argv=None):
        output = io.StringIO()
        with patch('sys.argv', argv or self.argv), patch('collector.cli.SeleniumTransport') as browser:
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
                result = main()
            browser.assert_not_called()
        return result, output.getvalue()

    def test_archives_controls_and_keeps_all_capture_and_bundle_bytes(self):
        before = {p.relative_to(self.root): digest(p)
                  for name in ('captures', 'exports') for p in (self.root/name).rglob('*') if p.is_file()}
        previous_status = (self.root/'status.json').read_bytes()
        (self.root/'STOP').write_bytes(b'operator stop\n')
        code, output = self.invoke()
        self.assertEqual(code, 0, output)
        report = json.loads(output)
        history = self.root/report['history']
        self.assertEqual((history/'PAUSE.json').read_bytes(), self.pause_bytes)
        self.assertEqual((history/'STOP').read_bytes(), b'operator stop\n')
        self.assertEqual((history/'status.before.json').read_bytes(), previous_status)
        self.assertFalse((self.root/'PAUSE.json').exists())
        self.assertFalse((self.root/'STOP').exists())
        self.assertTrue(all(digest(self.root/p) == value for p, value in before.items()))
        status = json.loads((self.root/'status.json').read_text())
        self.assertEqual((status['state'], status['completed_attempts'], status['remaining']),
                         ('ready_to_resume', 1, 2))

    def test_incomplete_capture_cannot_clear_pause(self):
        sample(self.store, self.asins[1], 2)
        code, output = self.invoke()
        self.assertEqual(code, 1)
        self.assertIn('explicit recovery', output)
        self.assertEqual((self.root/'PAUSE.json').read_bytes(), self.pause_bytes)

    def test_other_assignment_and_active_writer_cannot_clear_pause(self):
        changed = list(self.argv)
        changed[changed.index('--assignment-id')+1] = 'other'
        self.assertEqual(self.invoke(changed)[0], 1)
        with single_writer(self.root):
            code, output = self.invoke()
        self.assertEqual(code, 1)
        self.assertIn('another collector', output)
        self.assertTrue((self.root/'PAUSE.json').exists())

    def test_corruption_and_low_disk_cannot_clear_pause(self):
        with patch('collector.cli.shutil.disk_usage', return_value=SimpleNamespace(free=0)):
            code, output = self.invoke()
        self.assertEqual(code, 1)
        self.assertIn('disk reserve', output)
        record = self.store.records[0]
        (self.root/record['snapshot_path']).write_bytes(b'corrupt')
        self.assertEqual(self.invoke()[0], 1)
        self.assertEqual((self.root/'PAUSE.json').read_bytes(), self.pause_bytes)

    def test_missing_assignment_is_not_created_by_resume(self):
        other = self.root/'missing'
        argv = list(self.argv)
        argv[argv.index('--data')+1] = str(other)
        self.assertEqual(self.invoke(argv)[0], 1)
        self.assertFalse(other.exists())

    def test_next_run_skips_sealed_first_asin_and_pauses_again_on_restriction(self):
        self.assertEqual(self.invoke()[0], 0)
        requested = []
        class Browser:
            def __init__(self, crawler):
                self.crawler = crawler
                self.ua_observation = {'value': 'FixtureBrowser'}
                self.driver = SimpleNamespace(capabilities={'browserVersion': 'fixture'}, session_id='fixture')
            def open(self):
                pass
            def close(self):
                pass
            def process_request(self, request):
                requested.append(request.url)
                if request.url.endswith('/robots.txt'):
                    body, content_type = b'User-agent: *\nAllow: /\n', 'text/plain'
                else:
                    body, content_type = b'<html>Robot Check</html>', 'text/html'
                    self.crawler.spider.capture.product_dispatched = True
                request.meta['browser_capture'] = {'main_document_finished': True, 'snapshot_kind': 'raw_response_html'}
                return HtmlResponse(request.url, status=200, body=body,
                                    headers={'Content-Type': content_type}, request=request)
        with patch('collector.cli.SeleniumTransport', Browser), contextlib.redirect_stdout(io.StringIO()):
            result = run(self.c)
        self.assertEqual(result, 2)
        self.assertEqual(requested, ['https://www.amazon.com/robots.txt',
                                     'https://www.amazon.com/dp/B000000002'])
        status = json.loads((self.root/'status.json').read_text())
        self.assertEqual((status['state'], status['completed_attempts'], status['exported_attempts']), ('paused', 2, 2))
        self.assertEqual(len(list((self.root/'exports').glob('*/READY.json'))), 2)
        self.assertTrue((self.root/'PAUSE.json').exists())


if __name__ == '__main__':
    unittest.main()
