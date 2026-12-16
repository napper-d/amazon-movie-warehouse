"""Actual Scrapy engine + production middleware/spider policy, fixed in-memory transport.

Database commits are explicitly simulated; download handlers are disabled. This checks
dispatch/retention/recovery, not PostgreSQL durability or real website throughput.
"""
import json
import sqlite3
from pathlib import Path
import sys
import time
from types import SimpleNamespace

import scrapy
from scrapy.crawler import CrawlerProcess
from scrapy.http import HtmlResponse
from scrapy.settings import Settings
from selenium.common.exceptions import WebDriverException

from amazon_pages.spiders.session_batch_spider import SessionBatchSpider
from amazon_pages.browser import BrowserDocumentTimeout
from amazon_pages.utils.live_capture import PilotCapture, atomic_json
from amazon_pages.utils.navigation_gate import NavigationGate


scenario, directory = sys.argv[1], Path(sys.argv[2]).resolve()
region_scenarios = ('region_body_timeout', 'region_body_recovered', 'region_checkpoint_timeout')
if scenario not in ('mixed', 'cooling', 'restricted', 'unknown', 'health_bypass', *region_scenarios):
    raise ValueError('unknown_fixture_scenario')
directory.mkdir(parents=True, exist_ok=False)
gate = NavigationGate.create(directory/'gate.sqlite3', .01, 60)
gate.configure_long_running({'consecutive_failures': 2, 'cooldown_seconds': [1, 1]},
                            enabled=scenario != 'health_bypass')
if scenario == 'health_bypass':
    def locked_health_statistics(*args, **kwargs):
        raise sqlite3.OperationalError('database is locked')
    NavigationGate.record_target = locked_health_statistics
started = time.monotonic()
state = {'scenario': scenario, 'requests': [], 'website_requests': 0, 'database_connections': 0,
         'database_commit': 'simulated', 'runs': [], 'retry_waits': []}

if scenario in region_scenarios:
    # Accelerate only the spider's fixed retry wait. Gate/engine clocks and
    # cooling remain real, and production continues to wait the full 30s.
    import amazon_pages.spiders.session_batch_spider as spider_module
    def retry_wait(seconds):
        state['retry_waits'].append(seconds)
    spider_module.time = SimpleNamespace(monotonic=time.monotonic, sleep=retry_wait)


class FixedTransport:
    @classmethod
    def from_crawler(cls, crawler):
        obj = cls()
        obj.crawler = crawler
        return obj

    def process_request(self, request):
        spider = self.crawler.spider
        gate.acquire('fixture', request.url, spider.capture.pause_path)
        spider.capture.product_dispatched = True
        state['requests'].append(spider.asin)
        number = len(state['requests'])
        if scenario in region_scenarios and number <= (1 if scenario == 'region_body_recovered' else 2):
            final = ('/checkpoint/continue' if scenario == 'region_checkpoint_timeout'
                     else '/gp/video/servicerestricted')
            request.meta['browser_capture'] = {'main_document_finished': True,
                'body_available': False, 'body_capture_error_type': 'ReadTimeoutError',
                'final_document': {'status': 200, 'url': 'https://www.amazon.com'+final}}
            atomic_json(spider.capture.run_dir/'001_browser.json', request.meta['browser_capture'])
            raise BrowserDocumentTimeout(200, 'https://www.amazon.com'+final)
        if (scenario == 'cooling' or (scenario == 'mixed' and number == 1)
                or (scenario == 'health_bypass' and number <= 2)
                or scenario == 'unknown'):
            code = None if scenario == 'unknown' else 'ERR_CONNECTION_CLOSED'
            request.meta['browser_capture'] = {'browser_error_code': code,
                'network_failures': [{'type': 'Document', 'errorText': 'net::'+code}] if code else []}
            atomic_json(spider.capture.run_dir/'001_browser.json', request.meta['browser_capture'])
            raise WebDriverException('fixed local transport error')
        request.meta['browser_capture'] = {'main_document_finished': True, 'redirects': []}
        status = 429 if scenario == 'restricted' and number == 2 else 200
        if status == 429:
            body = b'<html>Too many requests</html>'
        elif scenario == 'mixed' and number % 6 == 2:
            body = b'<html><title>Fixed unusual template</title><p>Retained for review</p></html>'
        else:
            asin = '1401927149' if scenario == 'mixed' and number % 6 == 3 else spider.asin
            body = (f'<html><link rel="canonical" href="https://www.amazon.com/dp/{asin}">'
                    f'<input id="ASIN" value="{asin}"><span id="productTitle">Fixed item</span></html>').encode()
        return HtmlResponse(request.url, request=request, status=status, body=body,
                            headers={'Content-Type': 'text/html'}, encoding='utf-8')


class FixedSpider(SessionBatchSpider):
    name = 'long_running_fixed'

    async def start(self):
        self.batch_started = time.monotonic()
        count = 3 if scenario in region_scenarios else (24 if scenario == 'mixed' else 8)
        self.targets = [f'B{i:09d}' for i in range(1, count+1)]
        self.asin = self.targets[0]
        # Skip inherited DB preflight only at this explicit fixture boundary.
        for request in self._start_pilot():
            yield request

    def _start_pilot(self):
        self.run_id = f'capture_{len(state["runs"])+1:03d}'
        self.capture = PilotCapture(directory/'captures', self.run_id,
            'https://www.amazon.com/dp/'+self.asin+'/', 'fixture')
        self.capture.attempt_id = len(state['runs'])+1
        self.capture.pause_path = directory/'source_pause.json'
        self.capture.navigation_gate = gate.path
        self.capture.robots = {'valid_rules': True, 'allowed_for_target': True, 'fixture_only': True}
        state['runs'].append(str(self.capture.run_dir))
        yield scrapy.Request(self.capture.target_url, callback=self.parse_page, errback=self.on_error,
                             dont_filter=True, meta={'asin': self.asin, 'dont_retry': True})

    def _finish(self, response, identity):
        # Explicit fixture boundary: production _finish would commit through crawl.*.
        self.capture.closed = True
        self.capture.summary(outcome=identity['outcome'], queue_status=identity['queue_status'],
            identity=identity, evidence_id=self.capture.attempt_id if response is not None else None,
            database_committed=True)


settings = Settings({'ROBOTSTXT_OBEY': False, 'RETRY_ENABLED': False, 'TELNETCONSOLE_ENABLED': False,
    'TWISTED_REACTOR': 'twisted.internet.asyncioreactor.AsyncioSelectorReactor',
    'DOWNLOAD_HANDLERS': {'http': None, 'https': None}, 'USER_AGENT': 'fixture',
    'HW1_LONG_RUNNING': True, 'HW1_NAVIGATION_GATE': gate.path, 'HW1_WORKER_ID': 'fixture',
    'HW1_SOURCE_HEALTH_ENABLED': scenario != 'health_bypass',
    'HW1_TRANSIENT_RETRIES': 1 if scenario in region_scenarios else 0, 'HW1_SESSION_BUDGET': 60,
    'HW1_DEFER_UNRECOGNIZED': True, 'HW1_DEFERRED_PAGE_LIMIT': 1,
    'HW1_DEFER_IDENTITY_MISMATCH': True, 'HW1_IDENTITY_MISMATCH_LIMIT': 1,
    'LOG_FILE': str(directory/'spider.log'),
    'DOWNLOADER_MIDDLEWARES': {'amazon_pages.middlewares.PilotTrafficMiddleware': 950,
                             '__main__.FixedTransport': 980}})
process = CrawlerProcess(settings=settings)
crawler = process.create_crawler(FixedSpider)
process.crawl(crawler, batch_dir=str(directory))
process.start()
collection = json.loads((directory/'collection.json').read_text(encoding='utf-8'))
state.update(stop_reason=collection['stop_reason'], health=gate.health(),
             duration_seconds=time.monotonic()-started,
             outcomes=[entry['result']['outcome'] for entry in collection['results']],
             pause=json.loads((directory/'source_pause.json').read_text())
                   if (directory/'source_pause.json').exists() else None)
if scenario == 'health_bypass':
    assert len(state['requests']) == len(set(state['requests'])) == 8
    assert state['stop_reason'] == 'selected_products_completed'
    assert state['outcomes'] == ['network_error']*2 + ['success']*6
    assert state['pause'] is None and not state['health']['enabled']
    assert state['health']['terminal_target_counts'] == {} and state['health']['cooldowns_used'] == 0
    assert collection['source_health_enabled'] is False
    assert not state['retry_waits']
elif scenario in ('region_body_timeout', 'region_body_recovered'):
    assert state['requests'] == ['B000000001', 'B000000001', 'B000000002', 'B000000003']
    assert state['stop_reason'] == 'selected_products_completed'
    assert state['outcomes'] == (['timeout', 'timeout', 'success', 'success']
        if scenario == 'region_body_timeout' else ['timeout', 'success', 'success', 'success'])
    assert state['pause'] is None and not state['health']['cooldowns_used']
    assert state['retry_waits'] == [30.0]
    assert state['health']['terminal_target_counts'] == (
        {'transient': 1, 'normal': 2} if scenario == 'region_body_timeout' else {'normal': 3})
    for entry in collection['results']:
        if entry['result']['outcome'] == 'timeout':
            assert entry['result']['evidence_id'] is None
            assert (Path(entry['run_dir'])/'001_browser.json').is_file()
    assert collection['results'][0]['recovery']['action'] == 'retry_same_target'
    if scenario == 'region_body_timeout':
        assert collection['results'][1]['recovery']['action'] == 'defer_target'
elif scenario == 'region_checkpoint_timeout':
    assert state['requests'] == ['B000000001'] and state['retry_waits'] == []
    assert state['pause'] is not None and state['stop_reason'] == 'review_required:timeout'
elif scenario == 'mixed':
    assert len(state['requests']) == 24 and state['stop_reason'] == 'selected_products_completed'
    assert state['outcomes'].count('network_error') == 1
    assert state['outcomes'].count('parse_failed') == state['outcomes'].count('identity_mismatch') == 4
    assert state['pause'] is None and not state['health']['cooldowns_used']
elif scenario == 'cooling':
    assert len(state['requests']) == 6
    assert state['stop_reason'].startswith('source_health_recovery_exhausted:')
    assert state['health']['cooldowns_used'] == 2 and state['duration_seconds'] >= 2
else:
    assert len(state['requests']) == (2 if scenario == 'restricted' else 1)
    assert state['pause'] is not None
    assert state['stop_reason'].startswith('review_required:')
assert gate.summary()['spacing_passed']
for run in state['runs']:
    assert json.loads((Path(run)/'result.json').read_text())['database_committed'] is True
atomic_json(directory/'acceptance.json', state)
print(json.dumps({k: state[k] for k in ('scenario', 'stop_reason', 'duration_seconds', 'website_requests', 'database_connections')}))
