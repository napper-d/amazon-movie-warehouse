"""Saved response and shared-dispatch regressions; never request a website."""
import gzip
import hashlib
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from scrapy.http import Request
from scrapy.settings import Settings

from amazon_pages.utils.identity_mismatch import can_defer_identity_mismatch, alternate_product_proof
from parsel import Selector
from amazon_pages.utils.japan_redirect import product_asin
from amazon_pages.utils.live_capture import PilotCapture, atomic_json
from amazon_pages.utils.navigation_gate import NavigationGate, SourcePausedError
from amazon_pages.utils.parallel_batch import Config, worker_settings
from amazon_pages.utils.snapshot import inspect_local_html
from amazon_pages.utils.stage2_db import ROOT
from amazon_pages.spiders.session_batch_spider import SessionBatchSpider, can_advance, should_retry

ASIN = "B002ACJ3F4"
OTHER = "1401927149"
URL = "https://www.amazon.com/dp/" + ASIN + "/"
BODY = (f'<link rel="canonical" href="https://www.amazon.com/clp/{OTHER}">'
        f'<input id="ASIN" value="{OTHER}"><span id="productTitle">Alternate main product</span>').encode()


def result(body=BODY, status=200, complete=True):
    # Historical manual-review receipts remain readable after the new success policy.
    identity = inspect_local_html(body, ASIN, status)
    if identity['outcome'] == 'success' and identity.get('page_asin') != ASIN:
        identity.update(outcome='identity_mismatch', page_kind='identity_mismatch',
                        queue_status='manual_review', reason='conflicting_main_asin')
        proof = alternate_product_proof(Selector(body=body, type='html'), ASIN,
            set(identity['observed_asins']), identity.get('canonical'))
        if proof:
            identity['alternate_product'] = proof
    return {"target_url": URL, "attempt_id": 810, "evidence_id": 791,
        "database_committed": True, "outcome": "identity_mismatch", "queue_status": "manual_review",
        "identity": identity,
        "exchanges": [{"requested_url": URL, "url": URL, "http_status": status,
            "storage_path": "fixture.body.gz", "body_sha256": hashlib.sha256(body).hexdigest(),
            "browser_capture": {"main_document_finished": complete, "redirects": []}}]}


class IdentityMismatchTests(unittest.TestCase):
    def test_b_target_redirected_to_numeric_vhs_is_reviewable_without_retry(self):
        body = BODY.replace(b'Alternate main product', b'Film [VHS]')
        value = result(body=body)
        value['exchanges'][-1]['url'] = 'https://www.amazon.com/Film-VHS/dp/' + OTHER
        value['exchanges'][-1]['browser_capture']['redirects'] = [{'url': URL, 'status': 302}]
        value['identity'] = inspect_local_html(
            body, ASIN, 200, final_url=value['exchanges'][-1]['url'])
        self.assertEqual(value['identity']['observed_asins'], [OTHER])
        value.update(outcome=value['identity']['outcome'], queue_status=value['identity']['queue_status'])
        self.assertEqual(value['outcome'], 'success')
        self.assertEqual(value['identity']['redirect_info']['page_asin'], OTHER)
        self.assertTrue(can_advance(value))
        self.assertFalse(should_retry(value, 0))

    def test_valid_product_retains_both_final_url_and_page_identity(self):
        body = BODY.replace(OTHER.encode(), ASIN.encode())
        identity = inspect_local_html(body, ASIN, 200,
                                      final_url='https://www.amazon.com/dp/' + OTHER)
        self.assertEqual(identity['outcome'], 'success')
        self.assertEqual(identity['redirect_info']['page_asin'], ASIN)
        self.assertEqual(identity['redirect_info']['final_url_asin'], OTHER)
        self.assertNotIn('alternate_product', identity)

    def test_url_conflicts_without_primary_identity_are_negative_evidence_only(self):
        for body, url, reason in (
                (b'<html>Unknown page</html>', 'https://www.amazon.com/dp/' + OTHER,
                 'conflicting_final_url_asin'),):
            identity = inspect_local_html(body, ASIN, 200, final_url=url)
            self.assertEqual(identity['outcome'], 'identity_mismatch')
            self.assertEqual(identity['reason'], reason)
            self.assertEqual(identity['observed_asins'], [])
            self.assertNotIn('alternate_product', identity)
            self.assertFalse(can_defer_identity_mismatch({**result(), 'identity': identity}))

    def test_numeric_asin_is_valid_when_it_is_the_requested_target(self):
        self.assertEqual(inspect_local_html(BODY, OTHER, 200,
            final_url='https://www.amazon.com/dp/' + OTHER)['outcome'], 'success')

    def test_product_url_parser_ignores_query_mentions_and_malformed_hosts(self):
        self.assertIsNone(product_asin('https://[invalid/dp/' + OTHER))
        self.assertIsNone(product_asin('https://www.amazon.com/?next=/dp/' + OTHER))
        self.assertEqual(product_asin('https://www.amazon.com/Film-VHS/dp/' + OTHER + '?ref=test'), OTHER)

    def test_saved_real_response_stays_mismatch_and_is_reviewable(self):
        directory = ROOT / ('output/stage18/parallel_58ee1c038ae9448a98c183ce5dd638df/'
                            'worker_01/captures/pilot_eb73bae434a34aa4980bdc3b8f2314f4')
        if not (directory / 'result.json').is_file():
            self.skipTest('Historical snapshot not deployed')
        old = json.loads((directory / 'result.json').read_text(encoding='utf-8'))
        exchange = old['exchanges'][-1]
        body = gzip.decompress(Path(exchange['storage_path']).read_bytes())
        self.assertEqual(hashlib.sha256(body).hexdigest(), exchange['body_sha256'])
        updated = {**old, 'identity': inspect_local_html(body, ASIN, exchange['http_status'])}
        self.assertEqual(updated['identity']['outcome'], 'success')
        self.assertEqual(updated['identity']['observed_asins'], [OTHER])
        updated.update(outcome=updated['identity']['outcome'], queue_status=updated['identity']['queue_status'])
        self.assertTrue(can_advance(updated))
        self.assertNotIn('alternate_product', old['identity'])  # Original evidence is untouched.

    def test_opt_in_only_never_success_or_retry(self):
        value = result()
        self.assertTrue(can_defer_identity_mismatch(value))
        self.assertFalse(can_advance(value))
        self.assertTrue(can_advance(value, defer_identity_mismatch=True))
        self.assertFalse(can_advance(value, paused=True, defer_identity_mismatch=True))
        self.assertFalse(should_retry(value, 0))
        self.assertEqual(value['outcome'], 'identity_mismatch')

    def test_restrictions_partial_and_local_failures_never_defer(self):
        variants = [result(status=status) for status in (401, 403, 404, 429, 500)]
        variants += [result(complete=False), result(body=BODY+b'<form action="/ap/signin"></form>'),
                     result(body=BODY+b'/errors_page/validateCaptcha')]
        for field, replacement in (('database_committed', False), ('evidence_id', None),
                                    ('outcome', 'error_storage'), ('queue_status', 'error_dbwrite')):
            variants.append({**result(), field: replacement})
        for value in variants:
            self.assertFalse(can_defer_identity_mismatch(value))

    def test_recommendation_only_multiple_main_and_missing_structure_stop(self):
        for body in (BODY.replace(b'input id="ASIN"', b'input id="recommendation"'),
                     BODY.replace(b'<span id="productTitle">', b'<span>'),
                     BODY+b'<input name="ASIN" value="B000000001">'):
            self.assertFalse(can_defer_identity_mismatch(result(body=body)))

    def test_canonical_metadata_does_not_stop_a_complete_alternate_page(self):
        for body in (BODY.replace(b'clp/1401927149', b'clp/B000000001'),
                     BODY.replace(BODY[:BODY.index(b'<input')], b''),
                     BODY+b'<link rel="canonical" href="https://www.amazon.com/clp/B000000001">'):
            value = result(body=body)
            self.assertEqual(value['identity']['outcome'], 'identity_mismatch')
            self.assertEqual(value['identity']['observed_asins'], [OTHER])
            self.assertTrue(can_defer_identity_mismatch(value))
            self.assertTrue(can_advance(value, defer_identity_mismatch=True))

    def test_canonical_alone_is_neither_identity_nor_a_conflict(self):
        body = BODY.replace(b'input id="ASIN"', b'input id="recommendation"')
        identity = inspect_local_html(body, ASIN, 200, final_url=URL)
        self.assertEqual(identity['outcome'], 'parse_failed')
        self.assertEqual(identity['observed_asins'], [])
        self.assertNotIn('alternate_product', identity)

    def test_saved_variant_with_a_third_canonical_can_continue(self):
        directory = ROOT / ('output/stage18/parallel_c9ac4df4fe4b47748bd2a74ca548f92d/'
                            'worker_01/captures/pilot_a5562137b25446339bc719d1c3d9f7a2')
        if not (directory / 'result.json').is_file():
            self.skipTest('Historical snapshot not deployed')
        old = json.loads((directory / 'result.json').read_text(encoding='utf-8'))
        exchange = old['exchanges'][-1]
        body = gzip.decompress(Path(exchange['storage_path']).read_bytes())
        self.assertEqual(hashlib.sha256(body).hexdigest(), exchange['body_sha256'])
        identity = inspect_local_html(body, product_asin(old['target_url']),
                                      exchange['http_status'], final_url=exchange['url'])
        self.assertEqual(identity['observed_asins'], ['B002UQA31S'])
        self.assertEqual(product_asin(identity['canonical']), 'B06XG5DY3C')
        updated = {**old, 'identity': identity}
        updated.update(outcome=updated['identity']['outcome'], queue_status=updated['identity']['queue_status'])
        self.assertTrue(can_advance(updated))
        self.assertTrue(can_advance(updated, defer_identity_mismatch=True))
        self.assertEqual(updated['queue_status'], 'success')

    def test_only_safe_us_chain_and_bound_primary_urls(self):
        for url in ('https://www.amazon.co.jp/dp/'+OTHER, 'https://evil.example/dp/'+OTHER,
                    'https://www.amazon.com/ap/signin', 'http://www.amazon.com/dp/'+OTHER,
                    'https://user:secret@www.amazon.com/dp/'+OTHER):
            for key in ('url', 'requested_url'):
                value = result()
                value['exchanges'][-1][key] = url
                self.assertFalse(can_defer_identity_mismatch(value))
            value = result()
            value['exchanges'][-1]['browser_capture']['redirects'] = [{'url': url}]
            self.assertFalse(can_defer_identity_mismatch(value))
        value = result()
        value['exchanges'][-1]['url'] = 'https://www.amazon.com/dp/B000000001'
        self.assertFalse(can_defer_identity_mismatch(value))

    def test_batch_count_shared_idempotent_and_stops_admission(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'gate.sqlite3'
            first = NavigationGate.create(path, .01, 30)
            second = NavigationGate(path)
            self.assertEqual(first.record_identity_review(1, 'worker_01', ASIN, 2), 1)
            self.assertEqual(first.record_identity_review(1, 'worker_01', ASIN, 2), 1)
            self.assertEqual(second.record_identity_review(2, 'worker_02', ASIN, 2), 2)
            with self.assertRaises(SourcePausedError):
                first.acquire('worker_01', URL)

    def test_spider_advances_then_next_chunk_hits_shared_cap(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            gate = NavigationGate.create(root/'gate.sqlite3', .01, 60)
            for sequence in (1, 2):
                chunk = root/str(sequence)
                chunk.mkdir()
                spider = SessionBatchSpider(batch_dir=str(chunk))
                spider.targets, spider.asin = [ASIN, 'B000000001'], ASIN
                spider.run_id, spider.batch_started = 'fixture', time.monotonic()
                spider.capture = PilotCapture(chunk, 'fixture', URL, 'fixture')
                spider.settings = Settings({'HW1_DEFER_IDENTITY_MISMATCH': True,
                    'HW1_IDENTITY_MISMATCH_LIMIT': 2, 'HW1_NAVIGATION_GATE': str(root/'gate.sqlite3'),
                    'HW1_WORKER_ID': 'worker_'+str(sequence), 'HW1_SESSION_BUDGET': 60})
                value = result()
                value['attempt_id'] = sequence
                atomic_json(spider.capture.run_dir/'result.json', value)
                with patch.object(spider, '_start_pilot', return_value=iter([Request(URL)])):
                    requests = list(spider.advance())
                self.assertEqual(len(requests), 1 if sequence == 1 else 0)
                collection = json.loads((chunk/'collection.json').read_text(encoding='utf-8'))
                self.assertEqual(collection['identity_mismatch_asins'], [ASIN])
                if sequence == 2:
                    self.assertEqual(collection['stop_reason'], 'identity_mismatch_review_limit_reached')
                    self.assertTrue(spider.capture.pause_path.exists())

    def test_config_validation_and_worker_propagation(self):
        for options in ({'defer_identity_mismatch': 'true'}, {'identity_mismatch_limit': 0},
                        {'identity_mismatch_limit': True}, {'identity_mismatch_limit': 201}):
            with self.assertRaises(ValueError):
                Config(**options).validate()
        settings = worker_settings(Config(defer_identity_mismatch=True, identity_mismatch_limit=3),
                                   'fixture', 'worker_01', Path('.'), Path('gate'), Path('pause'))
        self.assertTrue(settings['HW1_DEFER_IDENTITY_MISMATCH'])
        self.assertEqual(settings['HW1_IDENTITY_MISMATCH_LIMIT'], 3)


if __name__ == '__main__':
    unittest.main()
