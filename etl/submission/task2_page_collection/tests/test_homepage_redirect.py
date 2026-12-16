"""Recognize home landings without hiding product, access, or HTTP failures."""
import unittest

from amazon_pages.utils.snapshot import inspect_local_html


HOME = (b'<html><head><title>Amazon.com. Spend less. Smile more.</title>'
        b'<link rel="canonical" href="https://www.amazon.com/"></head>'
        b'<body>Shopping home</body></html>')


class HomepageRedirectTests(unittest.TestCase):
    def test_home_landing_has_its_own_error_class(self):
        for path in ('/', '/gp/homepage.html'):
            result = inspect_local_html(HOME, 'B000000001', 200,
                                        final_url='https://www.amazon.com' + path)
            self.assertEqual(result['outcome'], 'homepage_redirect')
            self.assertEqual(result['queue_status'], 'redirect_out')

    def test_requires_a_verified_home_landing(self):
        for url in ('', 'https://www.amazon.com/dp/B000000001/',
                    'https://example.com/gp/homepage.html'):
            self.assertEqual(inspect_local_html(HOME, 'B000000001', 200,
                                                final_url=url)['outcome'], 'parse_failed')

    def test_http_and_access_errors_keep_priority(self):
        for status, expected in ((403, 'restricted_access'), (404, 'page_not_found'),
                                 (500, 'page_error')):
            self.assertEqual(inspect_local_html(HOME, 'B000000001', status,
                             final_url='https://www.amazon.com/')['outcome'], expected)

    def test_product_is_not_a_home_landing(self):
        product = HOME.replace(b'Shopping home', b'<input id="ASIN" value="B000000001">'
                               b'<span id="productTitle">Movie</span>')
        self.assertEqual(inspect_local_html(product, 'B000000001', 200,
                         final_url='https://www.amazon.com/')['outcome'], 'success')


if __name__ == '__main__':
    unittest.main()
