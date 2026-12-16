"""Bounded image workflow, failure retention and real local solver integration."""
import gzip
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import Mock, patch

from scrapy.http import HtmlResponse, Request
from scrapy.settings import Settings
from amazon_pages.captcha import image_form, solve_image, handle, CaptchaEvidenceError, CaptchaStorageError
from amazon_pages.utils.parallel_batch import Config, worker_settings
from fixtures.captcha_image import sample_png

ORIGIN = "fixture.test"
FORM = ('<form action="/errors/validateCaptcha"><input type="hidden" name="test" value="original">'
        '<img src="/image.png"><input id="captchacharacters" name="field-keywords">'
        '<button type="submit">Continue shopping</button></form>')


def response(body=FORM, status=200):
    req = Request("https://fixture.test/dp/B000000001/", meta={"asin": "B000000001"})
    return HtmlResponse(req.url, body=body.encode(), status=status, encoding="utf-8", request=req)


class CaptchaTests(unittest.TestCase):
    def test_form_accepts_only_image_character_gate(self):
        self.assertEqual(image_form(response(), ORIGIN), "https://fixture.test/errors/validateCaptcha")
        for body in (FORM.replace('/errors/validateCaptcha', 'https://other.test/errors/validateCaptcha'),
                     FORM.replace('<img src="/image.png">', ''), FORM.replace('type="submit"', 'type="button"'),
                     FORM.replace('id="captchacharacters"', 'type="password"'),
                     FORM.replace('<form ', '<form onsubmit="arbitrary()" '),
                     '<html>awswaf challenge requires JavaScript</html>', FORM + FORM):
            self.assertIsNone(image_form(response(body), ORIGIN))
        for status in (202, 403, 429, 500):
            self.assertIsNone(image_form(response(status=status), ORIGIN))

    def test_real_solver_synthetic_wiring_sample(self):
        self.assertEqual(solve_image(sample_png()), "ABCEFG")
        self.assertIsNone(solve_image(b''))

    def test_solver_rejects_unsolved_or_failed_output(self):
        for code, output in ((0, b'Not solved'), (1, b'ABCEFG'), (0, b'ABCEFG\nextra')):
            with patch('amazon_pages.captcha.subprocess.run', return_value=SimpleNamespace(returncode=code, stdout=output)):
                self.assertIsNone(solve_image(b'fixture'))

    def test_configuration_retires_native_http_and_propagates_captcha(self):
        with self.assertRaises(ValueError):
            Config(backend='scrapy').validate()
        with self.assertRaises(ValueError):
            Config(amazoncaptcha=True, images=False).validate()
        for limit in (0, -1, 201, True, 1.5):
            with self.assertRaises(ValueError):
                Config(amazoncaptcha_max_operations_per_worker=limit).validate()
        cfg = Config(amazoncaptcha=True, amazoncaptcha_max_operations_per_worker=50).validate()
        values = worker_settings(cfg, 'test', 'worker_01', Path('out'), Path('gate'), Path('pause'))
        self.assertTrue(values['HW1_AMAZONCAPTCHA_ENABLED'])
        self.assertEqual(values['HW1_AMAZONCAPTCHA_MAX_OPERATIONS_PER_WORKER'], 50)
        self.assertTrue(values['HW1_SELENIUM_ENABLED'])
        self.assertNotIn('HW1_HTTP_CONTINUE_ONCE', values)

    def setup_transport(self, folder):
        rules = Path(folder) / 'robots.gz'
        rules.write_bytes(gzip.compress(b'User-agent: *\nAllow: /\n'))
        capture = SimpleNamespace(origin=ORIGIN, run_dir=Path(folder), ua='fixture',
            robots={'valid_rules': True, 'storage_path': str(rules)},
            last_product_response={'registered_evidence_id': 1}, check_pause=Mock(), pause=Mock())
        driver = Mock(current_url=response().url, page_source=FORM)
        driver.find_element.return_value.screenshot_as_png = b'fixture'
        transport = SimpleNamespace(crawler=SimpleNamespace(spider=SimpleNamespace(capture=capture)),
            driver=driver, preserve_intermediate=Mock(), blocked_urls=[], step_request=Mock(), navigate=Mock())
        return transport, capture

    def test_not_solved_saves_state_never_submits_and_never_repeats(self):
        with tempfile.TemporaryDirectory() as folder:
            transport, capture = self.setup_transport(folder)
            first = response()
            with patch('amazon_pages.captcha.solve_image', return_value=None) as solve:
                self.assertIs(handle(transport, first.request, first), first)
                self.assertIs(handle(transport, first.request, first), first)
                solve.assert_called_once()
            transport.navigate.assert_not_called()
            transport.preserve_intermediate.assert_called_once()
            state = json.loads((Path(folder) / 'image_captcha.json').read_text())
            self.assertFalse(state['submitted'])
            self.assertEqual(state['status'], 'not_solved')

    def test_commit_failure_stops_before_ocr(self):
        with tempfile.TemporaryDirectory() as folder:
            transport, capture = self.setup_transport(folder)
            transport.preserve_intermediate.side_effect = OSError('fixture')
            with patch('amazon_pages.captcha.solve_image') as solve:
                with self.assertRaises(CaptchaEvidenceError) as caught:
                    first = response()
                    handle(transport, first.request, first)
                self.assertEqual(caught.exception.http_status, 200)
                solve.assert_not_called()
            transport.navigate.assert_not_called()
            capture.pause.assert_called()

    def test_multiple_targets_allowed_but_target_and_worker_limits_remain(self):
        with tempfile.TemporaryDirectory() as folder:
            transport, capture = self.setup_transport(folder)
            transport.crawler.settings = Settings({'HW1_AMAZONCAPTCHA_MAX_OPERATIONS_PER_WORKER': 2})

            def navigate(follow, action=None):
                if action:
                    action()
                asin = follow.meta['asin']
                result = HtmlResponse('https://fixture.test/dp/'+asin+'/', status=200,
                    body=(f'<input id="ASIN" value="{asin}"><span id="productTitle">Fixed product</span>').encode(),
                    request=follow, encoding='utf-8')
                result.meta['browser_capture'] = {}
                return result

            transport.navigate.side_effect = navigate
            with patch('amazon_pages.captcha.solve_image', return_value='ABCEFG') as solve:
                for asin in ('B000000001', 'B000000002'):
                    first = response()
                    first.request.meta['asin'] = asin
                    transport.driver.current_url = first.url
                    transport.step_request.return_value = Request('https://fixture.test/errors/validateCaptcha', meta={'asin': asin})
                    result = handle(transport, first.request, first)
                    self.assertEqual(result.meta['browser_capture']['image_captcha']['worker_operation_number'],
                                     1 if asin.endswith('1') else 2)
                    self.assertTrue(result.meta['browser_capture']['image_captcha']['submitted'])
                    repeated = response()
                    repeated.request.meta['asin'] = asin
                    handle(transport, repeated.request, repeated)
                    self.assertEqual(repeated.meta['browser_capture']['image_captcha_skip']['reason'], 'target_already_attempted')
                third = response()
                third.request.meta['asin'] = 'B000000003'
                handle(transport, third.request, third)
                self.assertEqual(third.meta['browser_capture']['image_captcha_skip']['reason'], 'worker_operation_limit_reached')
                self.assertEqual(solve.call_count, 2)
            self.assertEqual(transport.navigate.call_count, 2)

    def test_robots_disallow_prevents_ocr_and_submission(self):
        with tempfile.TemporaryDirectory() as folder:
            transport, capture = self.setup_transport(folder)
            Path(capture.robots['storage_path']).write_bytes(gzip.compress(b'User-agent: *\nDisallow: /\n'))
            with patch('amazon_pages.captcha.solve_image') as solve:
                first = response()
                handle(transport, first.request, first)
                solve.assert_not_called()
            transport.preserve_intermediate.assert_not_called()

    def test_storage_failure_is_not_reported_as_verification_failure(self):
        with tempfile.TemporaryDirectory() as folder:
            transport, capture = self.setup_transport(folder)
            with patch('amazon_pages.captcha.atomic_bytes', side_effect=OSError('fixture')):
                with self.assertRaises(CaptchaStorageError) as caught:
                    first = response()
                    handle(transport, first.request, first)
                self.assertEqual(caught.exception.http_status, 200)
            transport.navigate.assert_not_called()

    def test_submitted_waf_response_keeps_actual_status_without_revisit(self):
        with tempfile.TemporaryDirectory() as folder:
            transport, capture = self.setup_transport(folder)
            req = Request('https://fixture.test/errors/validateCaptcha', meta={'asin': 'B000000001'})
            transport.step_request.return_value = req
            final = HtmlResponse(req.url, status=202, body=b'<html>awswaf challenge JavaScript</html>',
                                 encoding='utf-8', request=req)
            final.meta['browser_capture'] = {}

            def navigate(follow, action=None):
                if action:
                    action()
                return final

            transport.navigate.side_effect = navigate
            with patch('amazon_pages.captcha.solve_image', return_value='ABCEFG'):
                first = response()
                result = handle(transport, first.request, first)
            self.assertEqual(result.status, 202)
            transport.navigate.assert_called_once()
            state = json.loads((Path(folder)/'image_captcha.json').read_text(encoding='utf-8'))
            self.assertTrue(state['submitted'])
            self.assertEqual(state['target_revisits'], 0)
            self.assertEqual(state['final_outcome'], 'restricted_access')


if __name__ == '__main__':
    unittest.main()
