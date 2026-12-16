"""Real Windows Chrome/OCR concurrency benchmark against loopback only.

Production transport, navigation gate and snapshots; DB dispatch/append are explicitly
mocked. Synthetic trained-glyph CAPTCHA proves wiring, not real-site solve accuracy.
"""
import argparse
import gzip
import hashlib
import json
import multiprocessing as mp
from pathlib import Path
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit
from types import SimpleNamespace
from unittest.mock import patch
import uuid

from amazon_pages.utils.live_capture import atomic_json
from amazon_pages.utils.navigation_gate import NavigationGate
from amazon_pages.utils.stage2_db import ROOT
from fixtures.captcha_image import sample_png


class Handler(BaseHTTPRequestHandler):
    image = b''
    delay = 3.0

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == '/robots.txt':
            status, body, mime = 200, b'User-agent: *\nAllow: /\n', 'text/plain'
        elif path == '/image.png':
            status, body, mime = 200, self.image, 'image/png'
        elif path == '/errors/validateCaptcha':
            passed = parse_qs(urlsplit(self.path).query).get('field-keywords') == ['ABCEFG']
            body = b'<html>fixture landing</html>'
            self.send_response(200 if passed else 403)
            if passed:
                self.send_header('Set-Cookie', 'fixture_pass=yes; Path=/')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        elif path.startswith('/dp/'):
            asin = path.split('/')[2]
            if 'fixture_pass=yes' in self.headers.get('Cookie', ''):
                if asin.startswith('B'):
                    time.sleep(self.delay)
                body = (f'<html><input id="ASIN" value="{asin}">'
                        '<span id="productTitle">Local fixed product</span></html>').encode()
            else:
                body = (b'<html><form action="/errors/validateCaptcha">'
                        b'<input type="hidden" name="fixture" value="original">'
                        b'<img src="/image.png"><input id="captchacharacters" name="field-keywords">'
                        b'<button type="submit">Continue shopping</button></form></html>')
            status, mime = 200, 'text/html'
        else:
            status, body, mime = 404, b'missing', 'text/plain'
        self.send_response(status)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except ConnectionError:
            pass

    def log_message(self, *args):
        pass


def worker(folder, origin, index, workers, total, start):
    from scrapy.http import Request
    from scrapy.settings import Settings
    from amazon_pages import settings
    from amazon_pages.browser import SeleniumTransport
    from amazon_pages.utils import db, detect
    from amazon_pages.utils.live_capture import PilotCapture

    folder = Path(folder)
    out = folder / f'worker_{index:02d}'
    config = Settings({k: v for k, v in vars(settings).items() if k.isupper()})
    config.setdict({'HW1_SELENIUM_ENABLED': True, 'HW1_BROWSER_IMAGES': True,
        'HW1_AMAZONCAPTCHA_ENABLED': True, 'HW1_BROWSER_HEADLESS': True, 'HW1_BROWSER_NO_SANDBOX': False,
        'HW1_BROWSER_PROFILE': str(out/'profile'), 'HW1_NAVIGATION_GATE': str(folder/'gate.sqlite3'),
        'HW1_WORKER_ID': str(index), 'HW1_WORKER_INTERVAL': 0, 'DOWNLOAD_TIMEOUT': 20,
        'HW1_CONTINUE_ONCE': False, 'HW1_MANUAL_VERIFICATION_WAIT': False})
    crawler = SimpleNamespace(settings=config, spider=SimpleNamespace(dsn='fixture_not_a_database'))
    browser = SeleniumTransport(crawler)
    commits, results = [], []
    batch_rules = None

    def append(conn, **kwargs):
        commits.append(kwargs['evidence']['http_status'])
        return index * 1000 + len(commits)

    def fetch(asin, robots=False):
        url = origin + ('/robots.txt' if robots else '/dp/'+asin+'/')
        capture = PilotCapture(out, uuid.uuid4().hex, origin+'/dp/'+asin+'/', settings.USER_AGENT)
        capture.pause_path = folder/'source_pause.json'
        capture.attempt_id = len(results)+1
        if not robots:
            capture.robots = batch_rules
        crawler.spider.capture = capture
        req = Request(url, meta={'asin': asin, 'dont_obey_robotstxt': robots})
        capture.request_started(req)
        response = browser.process_request(req)
        record = capture.response_received(req, response)
        assert hashlib.sha256(gzip.decompress(Path(record['storage_path']).read_bytes())).hexdigest() == record['body_sha256']
        if robots:
            return capture.robots
        identity = detect.inspect(response)
        assert identity['outcome'] == 'success', identity['outcome']
        results.append({'asin': asin, 'http_status': response.status, 'outcome': identity['outcome'],
                        'capture_dir': str(capture.run_dir), 'image_captcha': response.meta['browser_capture'].get('image_captcha')})

    try:
        # Explicit fixture DB boundary; no PostgreSQL connection can be made here.
        with patch.object(db, 'get_pool'), patch.object(db, 'mark_pilot_dispatch'), patch.object(db, 'append_live_pilot_evidence', side_effect=append):
            browser.open()
            batch_rules = fetch(f'W{index:09d}', robots=True)
            fetch(f'W{index:09d}')
            atomic_json(out/'ready.json', {'warmup_success': True})
            if not start.wait(120):
                raise TimeoutError('parent_start_deadline')
            began = time.monotonic()
            for number in range(index, total+1, workers):
                fetch(f'B{number:09d}')
            atomic_json(out/'result.json', {'results': results, 'steady_seconds': time.monotonic()-began,
                'intermediate_commits_simulated': commits, 'database_connections': 0})
    except Exception as exc:
        atomic_json(out/'error.json', {'error_type': type(exc).__name__})
        raise
    finally:
        browser.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workers', type=int, nargs='+', default=[2, 3, 4])
    parser.add_argument('--total', type=int, default=12)
    args = parser.parse_args()
    if any(n not in (2, 3, 4) for n in args.workers) or not 4 <= args.total <= 48:
        raise ValueError('bounded_local_fixture_only')
    out = ROOT/'output/stage32'/('concurrency_'+uuid.uuid4().hex)
    out.mkdir(parents=True)
    Handler.image = sample_png()
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    phases = []
    try:
        for count in args.workers:
            folder = out/f'{count}_workers'
            folder.mkdir()
            gate = NavigationGate.create(folder/'gate.sqlite3', 1.0, 300)
            start = mp.Event()
            children = [mp.Process(target=worker, args=(str(folder), f'http://127.0.0.1:{server.server_port}',
                        i, count, args.total, start)) for i in range(1, count+1)]
            try:
                for child in children:
                    child.start()
                deadline = time.monotonic()+120
                while len(list(folder.glob('worker_*/ready.json'))) != count:
                    if time.monotonic() >= deadline or any(c.exitcode is not None for c in children):
                        raise RuntimeError('worker_warmup_failed_or_timed_out')
                    time.sleep(.2)
                began = time.monotonic()
                start.set()
                for child in children:
                    child.join(max(1, 120-(time.monotonic()-began)))
                assert all(c.exitcode == 0 for c in children), 'worker_failed'
                wall = time.monotonic()-began
                data = [json.loads(p.read_text(encoding='utf-8')) for p in folder.glob('worker_*/result.json')]
                results = [r for item in data for r in item['results']]
                steady = [r for r in results if r['asin'].startswith('B')]
                assert len(steady) == args.total and len({r['asin'] for r in steady}) == args.total
                assert sum(bool(r['image_captcha'] and r['image_captcha']['submitted']) for r in results) == count
                with gate.connect() as conn:
                    times = [r[0] for r in conn.execute('SELECT monotonic FROM admissions ORDER BY sequence')]
                assert all(b-a >= .98 for a,b in zip(times,times[1:])), 'spacing_failed'
                phase = {'workers': count, 'steady_success': len(steady), 'warmup_success': count,
                    'captcha_submissions': count, 'steady_seconds_including_worker_teardown': wall,
                    'steady_seconds': max(item['steady_seconds'] for item in data),
                    'steady_pages_per_minute': len(steady)*60/max(item['steady_seconds'] for item in data), 'global_interval': 1.0,
                    'spacing_passed': True, 'server_product_delay_seconds': Handler.delay}
                phases.append(phase)
                atomic_json(folder/'summary.json', phase)
            finally:
                for child in children:
                    if child.is_alive():
                        child.terminate()
                        child.join(10)
        summary = {'phases': phases, 'website_requests': 0, 'database_connections': 0,
            'database_boundary': 'explicitly_mocked', 'captcha_sample': 'synthetic_solver_training_glyphs',
            'proves_real_site_accuracy_or_throughput': False, 'directory': str(out)}
        atomic_json(out/'summary.json', summary)
        atomic_json(ROOT/'output/stage32/concurrency_latest.json', summary)
        print(json.dumps(summary))
    finally:
        server.shutdown()
        server.server_close()


if __name__ == '__main__':
    mp.freeze_support()
    main()
