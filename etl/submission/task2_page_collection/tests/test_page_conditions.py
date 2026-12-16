"""Known regional error and checkpoint form regressions; no network or production writes."""
from pathlib import Path
import gzip
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from scrapy.http import HtmlResponse, Request
from scrapy.settings import Settings
from amazon_pages.browser import SeleniumTransport, continue_button_gate, manual_verification_gate
from amazon_pages.utils import detect
from amazon_pages.utils.page_conditions import continue_form
from amazon_pages.spiders.session_batch_spider import can_defer_region, can_advance, should_retry
from amazon_pages.utils.navigation_gate import NavigationGate

REGION = ('<html><head><title>Prime Video</title></head><body><h1>Service area restriction</h1>'
          '<p>The availability of Prime Video and its content differs by country or region.</p>'
          '<p>You are in a location where we are unable to offer our service.</p></body></html>')
CHECKPOINT = ('<html><body><img src="/logo.png"><form action="/search"><input name="q"></form>'
              '<p>To continue, please click the Continue shopping button below.</p>'
              '<form id="checkpointForm" method="POST" action="/checkpoint/validate">'
              '<input type="hidden" name="token" value="fixture-token">'
              '<button type="submit">Continue shopping</button></form></body></html>')


def response(body, status=200, path='/dp/B000000001/'):
    url = 'https://fixture.test' + path
    return HtmlResponse(url, body=body.encode(), status=status, encoding='utf-8',
                        request=Request(url, meta={'asin': 'B000000001'}))


class PageConditionTests(unittest.TestCase):
    def test_region_is_known_unavailability_not_product_or_unknown(self):
        result = detect.inspect(response(REGION))
        self.assertEqual(result['outcome'], 'service_region_unavailable')
        self.assertEqual(result['queue_status'], 'service_region_unavailable')
        self.assertEqual(result['condition_version'], 'page-conditions-v1')
        for code, expected in ((403, 'restricted_access'), (429, 'restricted_access'),
                               (404, 'page_not_found'), (500, 'page_error')):
            self.assertEqual(detect.inspect(response(REGION, code))['outcome'], expected)

    def test_script_only_mentions_do_not_classify_region(self):
        for body in (REGION.replace('Prime Video</title>', 'Movie</title>'),
                     '<title>Prime Video</title><body><script>' + REGION + '</script></body>',
                     '<title>Prime Video</title><body>Service area restriction</body>'):
            self.assertNotEqual(detect.inspect(response(body))['outcome'], 'service_region_unavailable')

    def test_checkpoint_recognized_before_identity_and_amid_navigation_forms(self):
        r = response(CHECKPOINT, path='/checkpoint/continue')
        self.assertEqual(detect.inspect(r)['outcome'], 'restricted_access')
        self.assertTrue(continue_button_gate(r))
        self.assertTrue(manual_verification_gate(r))
        form = continue_form(r.body, r.url, r.status)
        self.assertEqual(form['form_index'], 1)
        self.assertEqual(form['template'], 'checkpoint')
        self.assertNotIn('fixture-token', str(form))

    def test_unsafe_checkpoint_never_auto_clicks_but_remains_blocked(self):
        for body in (CHECKPOINT.replace('/checkpoint/validate', 'https://other.test/checkpoint/validate'),
                     CHECKPOINT.replace('type="hidden"', 'type="password"'),
                     CHECKPOINT.replace('<button ', '<button onclick="anything()" '),
                     CHECKPOINT.replace('<button ', '<button formaction="/other" '),
                     CHECKPOINT.replace('method="POST"', 'method="GET"'),
                     CHECKPOINT.replace('name="token"', 'name="other"'), CHECKPOINT+CHECKPOINT):
            with self.subTest(body=body[:30]):
                r = response(body, path='/checkpoint/continue')
                self.assertFalse(continue_button_gate(r))
                self.assertEqual(detect.inspect(r)['outcome'], 'restricted_access')
        for code in (202, 403, 429):
            self.assertFalse(continue_button_gate(response(CHECKPOINT, code)))

    def test_region_requires_saved_committed_complete_response_to_advance(self):
        result = {'outcome': 'service_region_unavailable', 'database_committed': True, 'evidence_id': 1,
                  'identity': {'reason': 'prime_video_service_region_unavailable'},
                  'exchanges': [{'http_status': 200, 'storage_path': 'fixture',
                                 'browser_capture': {'main_document_finished': True}}]}
        self.assertTrue(can_defer_region(result))
        self.assertTrue(can_advance(result))
        self.assertFalse(can_advance(result, paused=True))
        self.assertFalse(should_retry(result, 0))
        for key, value in (('database_committed', False), ('evidence_id', None)):
            self.assertFalse(can_advance({**result, key: value}))

    def test_unavailable_kept_separate_from_health_review_window(self):
        with tempfile.TemporaryDirectory() as folder:
            gate = NavigationGate.create(Path(folder)/'gate.sqlite', 1, 60)
            gate.configure_long_running({})
            for n in range(30):
                health = gate.record_target(f'B{n:09d}', n+1, 'one', 'unavailable')
            self.assertEqual(health['terminal_target_counts'], {'unavailable': 30})
            self.assertEqual(health['cooldowns_used'], 0)

    def test_robots_disallow_prevents_checkpoint_submission(self):
        with tempfile.TemporaryDirectory() as folder:
            rules = Path(folder)/'robots.gz'
            rules.write_bytes(gzip.compress(b'User-agent: *\nDisallow: /checkpoint/validate\n'))
            capture = SimpleNamespace(robots={'storage_path': str(rules)}, ua='fixture', event=Mock())
            transport = SeleniumTransport(SimpleNamespace(settings=Settings({'HW1_SELENIUM_ENABLED': True,
                'HW1_CONTINUE_AUTOMATIC_CLICK': True}), spider=SimpleNamespace(capture=capture)))
            transport.driver = Mock()
            r = response(CHECKPOINT, path='/checkpoint/continue')
            self.assertIs(transport.continue_once(r.request, r), r)
            transport.driver.execute_cdp_cmd.assert_not_called()
            capture.event.assert_called_once_with(event='continue_not_submitted', reason='current_robots_disallow_form_action')

    def test_valid_region_response_breaks_consecutive_network_failure_streak(self):
        with tempfile.TemporaryDirectory() as folder:
            gate = NavigationGate.create(Path(folder)/'gate.sqlite', 1, 60)
            gate.configure_long_running({})
            for n in range(4):
                gate.record_target(f'B{n:09d}', n+1, 'one', 'transient')
            gate.record_target('B000000010', 10, 'one', 'unavailable')
            health = gate.record_target('B000000011', 11, 'one', 'transient')
            self.assertEqual(health['cooldowns_used'], 0)
