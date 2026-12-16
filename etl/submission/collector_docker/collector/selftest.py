"""Actual Chrome + loopback-only fixture: 400 attempts, restart and two 200-record bundles."""
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading
import uuid

from collector.core.utils.live_capture import atomic_json
from collector.storage import verify_bundle


def main(c):
    from collector.cli import run
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            requests.append(self.path)
            status = 200
            if self.path == '/robots.txt':
                body = b'User-agent: *\nAllow: /\n'
                content_type = 'text/plain'
            elif self.path.startswith('/dp/'):
                asin = self.path.split('/')[-1]
                index = int(asin[1:])
                status = 404 if index % 17 == 0 else 200
                body = (f'<html><head><title>Fixture</title></head><body>'
                    f'<input id="ASIN" value="{asin}"><span id="productTitle">Fixture {asin}</span>'
                    '</body></html>').encode()
                content_type = 'text/html'
            else:
                status, body, content_type = 404, b'not found', 'text/plain'
            self.send_response(status)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    root = Path(c['data']).resolve()/'selftest'/uuid.uuid4().hex
    root.mkdir(parents=True)
    asins = [f'T{i:09d}' for i in range(1, 401)]
    inputs = root/'fixture_asins.txt'
    inputs.write_text('\n'.join(asins)+'\n', encoding='utf-8')
    test = {**c, 'node_id': 'fixture', 'assignment_id': 'fixture400', 'input': str(inputs),
        'data': str(root/'data'), 'max_products': 400, 'base_url': f'http://127.0.0.1:{server.server_port}',
        'amazoncaptcha': False, 'continue_once': False, 'min_free_gb': .001}
    try:
        code = run(test)
        before = len(requests)
        second = run(test)
        if code or second or len(requests) != before:
            raise ValueError('run/restart verification failed')
        reports = [verify_bundle(p.parent) for p in sorted((root/'data/exports').glob('*/READY.json'))]
        counts = [r['record_count'] for r in reports]
        product_requests = [p for p in requests if p.startswith('/dp/')]
        records = [json.loads(p.read_text('utf-8')) for p in (root/'data/captures').glob('*/metadata.json')]
        session_ids = {e['browser_capture']['browser_session_sha256'] for r in records
                       for e in r['exchanges'] if e.get('kind') == 'product'}
        if counts != [200, 200] or len(product_requests) != 400 or len(set(product_requests)) != 400 or len(session_ids) != 1:
            raise ValueError('400-result bundle/browser-session invariant failed')
        report = {'valid': True, 'type': 'local loopback HTTP + actual Selenium Chrome',
            'external_website_requests': 0, 'product_requests': 400, 'bundle_counts': counts,
            'browser_sessions': len(session_ids), 'restart_additional_requests': len(requests)-before,
            'outcomes': dict(Counter(r['outcome'] for r in records)), 'directory': str(root)}
        atomic_json(Path(c['data'])/'selftest.latest.json', report)
        print(json.dumps(report), flush=True)
        return 0
    finally:
        server.shutdown()
        server.server_close()
