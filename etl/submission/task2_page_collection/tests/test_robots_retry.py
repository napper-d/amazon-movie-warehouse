"""Fixed-response robots retry tests; no website or database access."""
import json
import gzip
from pathlib import Path
import tempfile
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from scrapy.http import HtmlResponse, Request
from scrapy.settings import Settings
from selenium.common.exceptions import WebDriverException, TimeoutException
from twisted.internet.task import Clock, deferLater

from amazon_pages.middlewares import PilotTrafficMiddleware
from amazon_pages.utils.live_capture import PilotCapture
from amazon_pages.utils.navigation_gate import SourcePausedError
from amazon_pages.utils.parallel_batch import Config, worker_settings
from amazon_pages.utils.robots_retry import eligible, retry_request
from amazon_pages.utils.stage2_db import ROOT

URL = 'https://www.amazon.com/robots.txt'
TARGET = 'https://www.amazon.com/dp/B000000001/'


def request():
    return Request(URL, meta={'dont_obey_robotstxt': True, 'pilot_exchange_index': 0,
        'browser_capture': {'browser_error_code': 'ERR_CONNECTION_CLOSED',
            'document_requests': [{'url': URL}], 'navigation_error_type': 'WebDriverException',
            'network_failures': [{'type': 'Document', 'errorText': 'net::ERR_CONNECTION_CLOSED'}]},
        'document_deadline_monotonic': 123, 'navigation_admission': {'sequence': 1}})


class RobotsRetryTests(unittest.TestCase):
    def test_checkpoint_and_region_redirects_never_retry_robots(self):
        for path in ('/checkpoint/continue', '/checkpoint/validate', '/gp/video/servicerestricted'):
            req = request()
            req.meta['browser_capture']['redirects'] = [{'url': 'https://www.amazon.com' + path}]
            self.assertFalse(eligible(req, WebDriverException('fixture network error')))

    def test_real_saved_robots_rules_are_still_accepted(self):
        saved=ROOT/('output/stage18/parallel_58ee1c038ae9448a98c183ce5dd638df/'
                    'worker_01/captures/pilot_eb73bae434a34aa4980bdc3b8f2314f4/result.json')
        if not saved.exists(): self.skipTest('Historical fixed robots rules not deployed')
        record=json.loads(saved.read_text(encoding='utf-8'))['robots']
        body=gzip.decompress(Path(record['storage_path']).read_bytes())
        with tempfile.TemporaryDirectory() as folder:
            capture,middleware=self.setup_capture(folder)
            req=Request(URL,meta={'dont_obey_robotstxt':True})
            capture.request_started(req)
            middleware.process_response(req,HtmlResponse(URL,request=req,status=record['http_status'],body=body,
                headers={'Content-Type':record['content_type']},encoding='utf-8'))
            self.assertTrue(capture.robots['valid_rules'])
            self.assertFalse(capture.pause_path.exists())

    def test_two_real_saved_network_failures_are_eligible_offline(self):
        batch=ROOT/'output/stage18/parallel_9f035b4291264a76aa6d8016f7fbec9a'
        if not (batch/'report.json').exists(): self.skipTest('Historical fixed failures not deployed')
        report=json.loads((batch/'report.json').read_text(encoding='utf-8'))
        for chunk in report['chunks']:
            collection=json.loads((Path(chunk['directory'])/'collection.json').read_text(encoding='utf-8'))
            directory=Path(collection['results'][0]['run_dir'])
            browser=json.loads((directory/'001_browser.json').read_text(encoding='utf-8'))
            req=Request(URL,meta={'dont_obey_robotstxt':True,'browser_capture':browser})
            self.assertTrue(eligible(req,WebDriverException('saved connection failure')))

    def setup_capture(self, folder, settings=None):
        capture = PilotCapture(folder, 'fixed', TARGET, 'fixture')
        crawler = SimpleNamespace(spider=SimpleNamespace(capture=capture), settings=Settings({
            'HW1_RETRY_DELAY': 30, 'HW1_ROBOTS_TRANSIENT_RETRIES': 1, **(settings or {})}))
        return capture, PilotTrafficMiddleware.from_crawler(crawler)

    def schedule(self, middleware, req, clock):
        with patch.dict(sys.modules, {'twisted.internet.reactor': clock}), \
             patch('twisted.internet.task.deferLater', side_effect=lambda ignored, delay, cb, *args:
                   deferLater(clock, delay, cb, *args)):
            return middleware.process_exception(req, WebDriverException('fixed connection failure'))

    def test_delayed_retry_success_keeps_both_exchanges_and_no_pause(self):
        with tempfile.TemporaryDirectory() as folder:
            capture, middleware = self.setup_capture(folder)
            first = request()
            capture.request_started(first)
            clock = Clock()
            pending = self.schedule(middleware, first, clock)
            self.assertFalse(pending.called)
            self.assertFalse(capture.pause_path.exists())
            clock.advance(29)
            self.assertFalse(pending.called)
            clock.advance(1)
            second = pending.result
            self.assertEqual(second.meta['robots_retry_index'], 1)
            self.assertTrue(second.meta['dont_retry'])
            self.assertNotIn('browser_capture', second.meta)
            self.assertNotIn('document_deadline_monotonic', second.meta)
            middleware.process_request(second)
            response = HtmlResponse(URL, request=second, status=200,
                headers={'Content-Type': 'text/plain'}, body=b'User-agent: *\nAllow: /\n', encoding='utf-8')
            middleware.process_response(second, response)
            self.assertEqual(len(capture.exchanges), 2)
            self.assertTrue(capture.exchanges[0]['failed'])
            self.assertEqual([row['robots_retry_index'] for row in capture.exchanges], [0, 1])
            self.assertEqual(capture.exchanges[1]['http_status'], 200)
            self.assertTrue(capture.robots['allowed_for_target'])
            self.assertFalse(capture.pause_path.exists())
            capture.summary(outcome='fixture')
            self.assertEqual(json.loads((capture.run_dir/'result.json').read_text(encoding='utf-8'))['robots_retries_used'], 1)

    def test_second_failure_pauses_without_a_third_navigation(self):
        with tempfile.TemporaryDirectory() as folder:
            capture, middleware = self.setup_capture(folder)
            first = request()
            capture.request_started(first)
            clock = Clock()
            pending = self.schedule(middleware, first, clock)
            clock.advance(30)
            second = pending.result
            middleware.process_request(second)
            second.meta['browser_capture'] = request().meta['browser_capture']
            self.assertIsNone(self.schedule(middleware, second, clock))
            self.assertEqual(len(capture.exchanges), 2)
            self.assertTrue(capture.pause_path.exists())
            self.assertEqual(json.loads(capture.pause_path.read_text(encoding='utf-8'))['reason'], 'robots_download_failed')

    def test_other_worker_pause_during_delay_cancels_retry(self):
        with tempfile.TemporaryDirectory() as folder:
            capture, middleware = self.setup_capture(folder)
            first = request()
            capture.request_started(first)
            clock = Clock()
            pending = self.schedule(middleware, first, clock)
            failures = []
            pending.addErrback(lambda failure: failures.append(failure))
            capture.pause('restricted_or_login_response')
            clock.advance(30)
            self.assertTrue(failures[0].check(SourcePausedError))
            self.assertEqual(getattr(capture, 'robots_retries_used', 0), 0)
            self.assertEqual(json.loads(capture.pause_path.read_text(encoding='utf-8'))['reason'], 'restricted_or_login_response')

    def test_real_http_and_restriction_responses_never_retry(self):
        for status, body, content_type in ((403,b'Blocked','text/plain'), (429,b'Limited','text/plain'),
                (500,b'Error','text/plain'), (200,b'<form action="/ap/signin">User-agent: *</form>','text/html'),
                (200,b'<form action="/errors_page/validateCaptcha">User-agent: *</form>','text/html')):
            with tempfile.TemporaryDirectory() as folder:
                capture, middleware = self.setup_capture(folder)
                req = request()
                capture.request_started(req)
                response = HtmlResponse(URL,request=req,status=status,body=body,
                    headers={'Content-Type':content_type},encoding='utf-8')
                middleware.process_response(req,response)
                self.assertFalse(eligible(req, WebDriverException('fixed')))
                self.assertFalse(capture.robots['valid_rules'])
                self.assertTrue(capture.pause_path.exists())
                self.assertEqual(capture.exchanges[-1]['http_status'],status)

    def test_captcha_path_inside_disallow_is_a_rule_not_a_verification_page(self):
        with tempfile.TemporaryDirectory() as folder:
            capture,middleware=self.setup_capture(folder)
            req=Request(URL,meta={'dont_obey_robotstxt':True})
            capture.request_started(req)
            response=HtmlResponse(URL,request=req,status=200,headers={'Content-Type':'text/plain'},
                body=b'User-agent: *\nDisallow: /errors_page/validateCaptcha\nAllow: /dp/\n',encoding='utf-8')
            middleware.process_response(req,response)
            self.assertTrue(capture.robots['valid_rules'])
            self.assertFalse(capture.pause_path.exists())

    def test_disallow_partial_and_redirect_do_not_become_valid_rules(self):
        for kind in ('disallow','partial','redirect'):
            with tempfile.TemporaryDirectory() as folder:
                capture, middleware = self.setup_capture(folder)
                req = request()
                body=b'User-agent: *\nDisallow: /\n' if kind=='disallow' else b'User-agent: *\nAllow: /\n'
                req.meta['browser_capture']={'main_document_finished':kind!='partial'}
                capture.request_started(req)
                response=HtmlResponse('https://evil.example/robots.txt' if kind=='redirect' else URL,
                    request=req,status=200,body=body,headers={'Content-Type':'text/plain'},encoding='utf-8')
                middleware.process_response(req,response)
                self.assertTrue(capture.pause_path.exists())
                self.assertFalse(capture.robots['allowed_for_target'])

    def test_nonnetwork_driver_storage_and_product_failures_never_retry(self):
        value=request()
        value.meta.pop('browser_capture')
        self.assertFalse(eligible(value, WebDriverException('invalid session')))
        self.assertFalse(eligible(value, OSError('disk failure')))
        self.assertFalse(eligible(value, SourcePausedError('source paused')))
        self.assertFalse(eligible(Request(TARGET,meta=request().meta),WebDriverException('fixed')))
        for field in ('known_http_status',):
            value=request()
            value.meta[field]=200
            self.assertFalse(eligible(value,WebDriverException('fixed')))
        value=request()
        value.meta['browser_capture']['redirects']=[{'url':'https://www.amazon.com/ap/signin'}]
        self.assertFalse(eligible(value,WebDriverException('fixed')))

    def test_timeout_requires_page_navigation_evidence(self):
        value=Request(URL,meta={'dont_obey_robotstxt':True})
        self.assertFalse(eligible(value,TimeoutException('driver command timeout')))
        value.meta['browser_capture']={'navigation_error_type':'TimeoutException','document_requests':[{'url':URL}]}
        self.assertTrue(eligible(value,TimeoutException('page timeout')))
        value.meta['browser_capture']['final_document']={'status':200}
        self.assertFalse(eligible(value,TimeoutException('body timeout')))

    def test_disabled_and_existing_pause_never_schedule(self):
        for settings, paused in (({'HW1_ROBOTS_TRANSIENT_RETRIES':0},False), ({},True)):
            with tempfile.TemporaryDirectory() as folder:
                capture,middleware=self.setup_capture(folder,settings)
                req=request()
                capture.request_started(req)
                if paused: capture.pause('restricted_or_login_response')
                with patch('twisted.internet.task.deferLater',side_effect=AssertionError('no retry')):
                    self.assertIsNone(middleware.process_exception(req,WebDriverException('fixed')))
                if paused:
                    self.assertEqual(json.loads(capture.pause_path.read_text(encoding='utf-8'))['reason'],'restricted_or_login_response')

    def test_config_and_clean_meta(self):
        for value in (-1,2,True,'1'):
            with self.assertRaises(ValueError): Config(robots_transient_retries=value).validate()
        configured=worker_settings(Config(), 'batch','worker_01',Path('.'),Path('gate'),Path('pause'))
        self.assertEqual(configured['HW1_ROBOTS_TRANSIENT_RETRIES'],1)
        self.assertFalse(configured['RETRY_ENABLED'])
        value=retry_request(request())
        self.assertNotIn('navigation_admission',value.meta)
        self.assertEqual(value.url,URL)


if __name__=='__main__': unittest.main()
