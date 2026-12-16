"""Fixed-response regression for acquisition identity, without website requests."""
import gzip
import html
import json
import unittest
from pathlib import Path
from scrapy.http import HtmlResponse, Request
from amazon_pages.utils import detect
from amazon_pages.utils.snapshot import inspect_local_html
from amazon_pages.utils.stage2_db import ROOT

ASIN = "B001J31FPQ"
OTHER = "B000000000"


def state():
    return {"init": {"path": "/detail/"+ASIN, "preparations": {"body": {
        "routingType": "VOD_DP", "atf": {"state": {"pageTitleId": ASIN,
        "detail": {"headerDetail": {ASIN: {"title": "Fixed video"}}}}},
        "btf": {"state": {"pageTitleId": ASIN}}}}}}


def body(data=None, canonical=None, heading='<h1>Fixed video</h1>', extra=''):
    return ('<html><link rel="canonical" href="'+html.escape(canonical or 'https://www.amazon.com/gp/video/detail/'+ASIN)+'">'
        +heading+'<script id="dv-web-page-hydration-data" type="application/json">'
        +json.dumps(data if data is not None else state())+'</script>'+extra+'</html>').encode()


class IdentityTests(unittest.TestCase):
    def test_all_nine_real_saved_inputs(self):
        rows = json.loads((ROOT / 'output/stage15/commonality.json').read_text(encoding='utf-8'))
        self.assertEqual(len(rows), 9)
        for row in rows:
            with self.subTest(asin=row['asin']):
                found = inspect_local_html(gzip.decompress(Path(row['path']).read_bytes()), row['asin'], 200)
                self.assertEqual(found['outcome'], 'success')
                self.assertEqual(found['observed_asins'], [row['asin']])

    def test_text_and_title_art(self):
        for heading in ('<h1>Fixed video</h1>', '<h1 data-testid="title-art"><img alt="Fixed video"></h1>'):
            self.assertEqual(inspect_local_html(body(heading=heading), ASIN, 200)['outcome'], 'success')

    def test_recommendation_is_not_primary(self):
        data = state()
        data['init']['preparations']['body']['recommendations'] = {'pageTitleId': OTHER}
        found=inspect_local_html(body(data), OTHER, 200)
        self.assertEqual(found['outcome'], 'success')
        self.assertEqual(found['page_asin'], ASIN)
        self.assertEqual(inspect_local_html(body(data), ASIN, 200)['outcome'], 'success')

    def test_conflicting_canonical_and_primary_context(self):
        self.assertEqual(inspect_local_html(body(canonical='https://www.amazon.com/gp/video/detail/'+OTHER), ASIN, 200)['outcome'], 'identity_mismatch')
        data = state()
        data['init']['preparations']['body']['btf']['state']['pageTitleId'] = OTHER
        self.assertEqual(inspect_local_html(body(data), ASIN, 200)['outcome'], 'identity_mismatch')

    def test_missing_wrong_or_untrusted_structure(self):
        cases = [body(heading='<h1>Other</h1>'), body(heading='<div>Fixed video</div>'),
                 body(canonical='https://evil.example/gp/video/detail/'+ASIN),
                 body(data=[]), body().replace(b'"VOD_DP"', b'"SEARCH"'),
                 body().replace(b'"pageTitleId"', b'"recommendationTitleId"'),
                 body().replace(b'{"init":', b'{broken:'),
                 ('<link rel="canonical" href="https://www.amazon.com/gp/video/detail/'+ASIN+'"><h1>Fixed video</h1>').encode()]
        for value in cases:
            with self.subTest(size=len(value)):
                self.assertNotEqual(inspect_local_html(value, ASIN, 200)['outcome'], 'success')

    def test_restrictions_errors_and_incomplete_document_win(self):
        for status, extra, expected in ((403,'','restricted_access'), (429,'','restricted_access'),
                (404,'','page_not_found'), (500,'','page_error'),
                (200,'<div>Robot Check</div>','restricted_access'),
                (200,'<form action="/ap/signin"><input id="ap_password"></form>','restricted_access')):
            self.assertEqual(inspect_local_html(body(extra=extra), ASIN, status)['outcome'], expected)
        req = Request('https://www.amazon.com/dp/'+ASIN, meta={'asin':ASIN, 'browser_capture':{'main_document_finished':False}})
        resp = HtmlResponse(req.url, request=req, body=body(), status=200, encoding='utf-8')
        self.assertEqual(detect.inspect(resp)['outcome'], 'timeout')

    def test_duplicate_hydration_or_conflicting_retail_identity(self):
        self.assertNotEqual(inspect_local_html(body(extra='<script id="dv-web-page-hydration-data" type="application/json">{}</script>'), ASIN, 200)['outcome'], 'success')
        self.assertEqual(inspect_local_html(body(extra='<input id="ASIN" value="'+OTHER+'">'), ASIN, 200)['outcome'], 'identity_mismatch')

    def test_ordinary_product_still_works(self):
        fixture = json.loads((ROOT / 'tests/fixtures/manual_iron_man.json').read_text(encoding='utf-8'))
        self.assertEqual(inspect_local_html((ROOT / fixture['file']).read_bytes(), fixture['asin'])['outcome'], 'success')


if __name__ == '__main__':
    unittest.main()
