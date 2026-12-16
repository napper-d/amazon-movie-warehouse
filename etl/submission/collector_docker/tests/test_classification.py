import unittest
from scrapy.http import HtmlResponse, Request
from collector.core.utils.detect import inspect


def classify(body, status=200, asin='B000000001', complete=True):
    request = Request('https://www.amazon.com/dp/'+asin,
        meta={'asin': asin, 'browser_capture': {'main_document_finished': complete}})
    return inspect(HtmlResponse(request.url, body=body.encode(), status=status, request=request, encoding='utf-8'))


class ClassificationTests(unittest.TestCase):
    def test_region_queue_name_and_legacy_bundle_normalization(self):
        from tools.import_results import result_queue_status
        body = ('<title>Prime Video</title><body>Service area restriction '
                'We are unable to offer our service in your country or region.</body>')
        result = classify(body)
        self.assertEqual(result['queue_status'], 'service_region_unavailable')
        for state in ('captcha_or_blocked', 'manual_review', 'service_region_unavailable'):
            self.assertEqual(result_queue_status({'outcome': 'service_region_unavailable',
                'identity': {'page_kind': 'region_unavailable', 'queue_status': state}}),
                'service_region_unavailable')
        self.assertEqual(result_queue_status({'outcome': 'restricted_access',
            'identity': {'queue_status': 'captcha_or_blocked'}}), 'manual_review')

    def test_real_identity_required(self):
        self.assertEqual(classify('<div data-asin="B000000001">recommendation</div>')['outcome'], 'parse_failed')
        body = '<input id="ASIN" value="B000000001"><span id="productTitle">Title</span>'
        self.assertEqual(classify(body)['outcome'], 'success')
        self.assertEqual(classify(body, complete=False)['outcome'], 'timeout')

    def test_200_challenge_and_login_are_not_success(self):
        self.assertEqual(classify('<html>Robot Check</html>')['outcome'], 'restricted_access')
        self.assertEqual(classify('<input id="ap_password" type="password">')['outcome'], 'restricted_access')
        self.assertEqual(classify('<html>Robot Check</html>')['queue_status'], 'manual_review')
        self.assertEqual(classify('<input id="ap_password" type="password">')['queue_status'], 'manual_review')

    def test_404_and_identity_conflict(self):
        self.assertEqual(classify('', 404)['outcome'], 'page_not_found')
        result=classify('<input id="ASIN" value="B000000002"><span id="productTitle">Other product</span>')
        self.assertEqual(result['outcome'], 'success')
        self.assertEqual(result['redirect_info']['requested_asin'], 'B000000001')
        self.assertEqual(result['redirect_info']['page_asin'], 'B000000002')


if __name__ == '__main__':
    unittest.main()
