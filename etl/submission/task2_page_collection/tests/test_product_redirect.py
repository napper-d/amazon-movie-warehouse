"""Alternate VHS landings must reach review without another target navigation."""
import gzip
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from scrapy.http import HtmlResponse, Request
from scrapy.settings import Settings

from amazon_pages.browser import SeleniumTransport
from amazon_pages.captcha import handle
from amazon_pages.utils import detect
from amazon_pages.utils.live_capture import PilotCapture
import test_captcha as captcha_fixture
from test_page_conditions import CHECKPOINT

ASIN = 'B000000001'
OTHER = '630435262X'
URL = 'https://www.amazon.com/dp/' + ASIN + '/'
DESTINATION = 'https://www.amazon.com/Princess-Caraboo-VHS/dp/' + OTHER
VHS = (f'<link rel="canonical" href="{DESTINATION}">'
       f'<input id="ASIN" value="{OTHER}"><span id="productTitle">Princess Caraboo [VHS]</span>')


class ProductRedirectTests(unittest.TestCase):
    def setup_transport(self, folder):
        capture = PilotCapture(Path(folder), 'fixture', URL, 'fixture')
        rules = Path(folder) / 'robots.gz'
        rules.write_bytes(gzip.compress(b'User-agent: *\nAllow: /\n'))
        capture.robots = {'valid_rules': True, 'storage_path': str(rules)}
        crawler = SimpleNamespace(settings=Settings({'HW1_MANUAL_WAIT_SECONDS': 3}),
                                  spider=SimpleNamespace(capture=capture))
        transport = SeleniumTransport(crawler)
        transport.driver = Mock(current_url=DESTINATION, page_source=VHS)
        transport.blocked_urls = []
        transport.preserve_intermediate = Mock()
        request = Request(URL, meta={'asin': ASIN})
        capture.request_started(request)
        gate = HtmlResponse(URL, body=CHECKPOINT.encode(), status=200, encoding='utf-8', request=request)
        return transport, request, gate

    def landing(self, request, body=VHS, url=DESTINATION):
        response = HtmlResponse(url, status=200, body=body.encode(), encoding='utf-8', request=request)
        response.meta['browser_capture'] = {'main_document_finished': True}
        return response

    def test_continue_button_retains_vhs_without_original_asin_revisit(self):
        with tempfile.TemporaryDirectory() as folder:
            transport, request, gate = self.setup_transport(folder)
            transport.navigate = Mock(side_effect=lambda follow, *args: self.landing(follow))
            result = transport.continue_once(request, gate)
            self.assertEqual(detect.inspect(result)['outcome'], 'success')
            self.assertEqual(result.url, DESTINATION)
            transport.navigate.assert_called_once()
            transport.preserve_intermediate.assert_called_once()

    def test_human_verification_retains_vhs_without_original_asin_revisit(self):
        for method in ('wait_for_human_verification', 'manual_wait'):
            with self.subTest(method=method), tempfile.TemporaryDirectory() as folder:
                transport, request, gate = self.setup_transport(folder)
                transport.collect = Mock(side_effect=lambda follow, *args: self.landing(follow))
                transport.navigate = Mock(side_effect=AssertionError('unnecessary target revisit'))
                with patch('amazon_pages.browser.time.sleep'):
                    result = getattr(transport, method)(request, gate)
                self.assertEqual(detect.inspect(result)['outcome'], 'success')
                self.assertEqual(result.url, DESTINATION)
                transport.collect.assert_called_once()
                transport.navigate.assert_not_called()

    def test_image_captcha_retains_vhs_but_home_landing_still_revisits_target(self):
        for body, url, visits in ((VHS, 'https://fixture.test/dp/' + OTHER, 1),
                                  ('<html>Shopping home</html>', 'https://fixture.test/', 2)):
            with self.subTest(visits=visits), tempfile.TemporaryDirectory() as folder:
                transport, capture = captcha_fixture.CaptchaTests().setup_transport(folder)
                capture.target_url = 'https://fixture.test/dp/' + ASIN + '/'
                transport.step_request.side_effect = lambda original, url, stage: Request(url, meta={'asin': ASIN})
                def navigate(follow, action=None):
                    if action:
                        action()
                    return self.landing(follow, body=body, url=url)
                transport.navigate.side_effect = navigate
                first = captcha_fixture.response()
                with patch('amazon_pages.captcha.solve_image', return_value='ABCEFG'):
                    result = handle(transport, first.request, first)
                self.assertEqual(transport.navigate.call_count, visits)
                state = result.meta['browser_capture']['image_captcha']
                self.assertEqual(state['target_revisits'], visits - 1)
                self.assertEqual(state['status'], 'submitted')
                if visits == 1:
                    self.assertEqual(state['final_outcome'], 'success')


if __name__ == '__main__':
    unittest.main()
