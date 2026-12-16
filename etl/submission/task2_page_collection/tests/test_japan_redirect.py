"""Fixed-response and saved-snapshot tests; no website requests."""
import contextlib
import gzip
import json
from pathlib import Path
import tempfile
import time
import os
import uuid
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from scrapy.http import HtmlResponse, Request
from scrapy.settings import Settings
from twisted.python.failure import Failure

from amazon_pages.middlewares import PilotTrafficMiddleware, PilotResponseStop
from amazon_pages.spiders.product_spider import ProductSpider
from amazon_pages.spiders.session_batch_spider import SessionBatchSpider, can_advance
from amazon_pages.utils import detect
from amazon_pages.utils.japan_redirect import classify_japan_redirect, can_defer_japan, REASON
from amazon_pages.utils.live_capture import PilotCapture, atomic_json
from amazon_pages.utils.stage2_db import ROOT

ASIN = "B001DELWZ4"
US = "https://www.amazon.com/dp/" + ASIN + "/"
JP = "https://www.amazon.co.jp/dp/" + ASIN


def response(body=None, url=JP, status=200, complete=True, redirects=None, requested=US):
    body = body or (f'<html><link rel="canonical" href="{JP}"><input id="ASIN" value="{ASIN}">'
                   '<span id="productTitle">Fixed Japanese product</span></html>').encode()
    request = Request(requested, meta={"asin": ASIN,
        "browser_capture": {"main_document_finished": complete,
                            "redirects": redirects if redirects is not None else [{"url": US, "status": 302}]}})
    return HtmlResponse(url, request=request, status=status, body=body, encoding="utf-8")


class JapanRedirectTests(unittest.TestCase):
    def classify(self, resp):
        return classify_japan_redirect(resp, "www.amazon.com", detect.inspect(resp))

    def test_verified_japan_is_manual_review_not_success(self):
        identity = self.classify(response())
        self.assertEqual(identity["reason"], REASON)
        self.assertEqual(identity["outcome"], "identity_mismatch")
        self.assertEqual(identity["queue_status"], "manual_review")

    def test_restrictions_login_wrong_identity_and_partial_never_defer(self):
        for resp in (response(body=b'<form action="/errors_page/validateCaptcha"><button>Continue shopping</button></form>'),
                     response(body=b'<form action="/ap/signin"><input type="password"></form>'),
                     response(status=403), response(status=429), response(status=404), response(complete=False),
                     response(body=b'<span id="productTitle">Other</span><div data-asin="B001DELWZ4"></div>'),
                     response(body=b'<input id="ASIN" value="B000000001"><span id="productTitle">Other</span>')):
            self.assertIsNone(self.classify(resp))

    def test_other_sources_credentials_http_and_mixed_chains_rejected(self):
        for url in ('https://www.amazon.co.jp.attacker.example/dp/'+ASIN, 'https://www.amazon.de/dp/'+ASIN,
                    'http://www.amazon.co.jp/dp/'+ASIN, 'https://user:secret@www.amazon.co.jp/dp/'+ASIN,
                    'https://www.amazon.co.jp/ap/signin', 'https://www.amazon.co.jp/dp/B000000001'):
            self.assertIsNone(self.classify(response(url=url)))
        for url in ('https://example.com/step', 'https://www.amazon.com/ap/signin', 'https://www.amazon.com/errors_page/validateCaptcha'):
            self.assertIsNone(self.classify(response(redirects=[{"url": url, "status": 302}])))
        self.assertIsNone(self.classify(response(requested=JP)))

    def test_two_existing_japan_snapshots_are_reused_offline(self):
        snapshots = [
            ("parallel_c656447b86b1453faf71bf2a9f355a92", "B001DELWZ4"),
            ("parallel_fd66d8a927a8424d91ef22a6d7cc61cc", "B000GI3RGK")]
        for batch, asin in snapshots:
            report_file = ROOT / 'output/stage18' / batch / 'report.json'
            if not report_file.is_file():
                self.skipTest('Historical fixed snapshots not deployed')
            report = json.loads(report_file.read_text(encoding='utf-8'))
            evidence = None
            for chunk in report['chunks']:
                collection_file = Path(chunk['directory'])/'collection.json'
                if not collection_file.is_file():
                    self.skipTest('Historical fixed snapshot collection not deployed')
                data = json.loads(collection_file.read_text(encoding='utf-8'))
                for entry in data['results']:
                    if entry['asin'] != asin: continue
                    record = entry['result']['exchanges'][-1]
                    if not Path(record['storage_path']).is_file():
                        self.skipTest('Historical fixed snapshot body not deployed')
                    body = gzip.decompress(Path(record['storage_path']).read_bytes())
                    request = Request('https://www.amazon.com/dp/'+asin+'/',meta={'asin':asin,'browser_capture':record['browser_capture']})
                    resp = HtmlResponse(record['url'],request=request,status=record['http_status'],body=body,encoding='utf-8')
                    identity = self.classify(resp)
                    self.assertIsNotNone(identity)
                    self.assertEqual(identity['requested_asin'],asin)
                    evidence = record
            self.assertIsNotNone(evidence)

    def test_committed_japan_advances_without_using_unrecognized_limit(self):
        with tempfile.TemporaryDirectory() as folder:
            settings = Settings({'HW1_DEFER_JAPAN_REDIRECT':True,'HW1_DEFER_UNRECOGNIZED':False,'HW1_SESSION_BUDGET':900})
            spider = SessionBatchSpider(batch_dir=folder)
            spider.settings = settings
            spider.targets, spider.asin = [ASIN,'B000000001'], ASIN
            spider.batch_started = time.monotonic()
            capture = PilotCapture(folder,'capture',US,'fixture')
            spider.capture, spider.run_id = capture, 'capture'
            capture.attempt_id = 123
            resp = response()
            capture.request_started(resp.request)
            capture.response_received(resp.request,resp)
            capture.summary(outcome='identity_mismatch',queue_status='manual_review',evidence_id=456,
                identity=self.classify(resp),database_committed=True)
            result=json.loads((capture.run_dir/'result.json').read_text(encoding='utf-8'))
            self.assertTrue(can_defer_japan(result))
            self.assertFalse(can_advance(result))
            self.assertTrue(can_advance(result,defer_japan_redirect=True))
            self.assertFalse(can_advance(result,paused=True,defer_japan_redirect=True))
            for key,value in [('database_committed',False),('evidence_id',None),('queue_status','success')]:
                self.assertFalse(can_defer_japan({**result,key:value}))
            with patch.object(spider,'_start_pilot',return_value=iter([Request('https://www.amazon.com/dp/B000000001/')])):
                self.assertEqual(len(list(spider.advance())),1)
            progress=json.loads((Path(folder)/'collection.json').read_text(encoding='utf-8'))
            self.assertEqual(progress['deferred_asins'],[])
            self.assertEqual(progress['japan_redirect_asins'],[ASIN])
            self.assertFalse(capture.pause_path.exists())

    def test_middleware_saves_before_deferring_and_legacy_still_stops(self):
        for enabled in (True,False):
            with tempfile.TemporaryDirectory() as folder:
                capture=PilotCapture(folder,'capture',US,'fixture')
                crawler=SimpleNamespace(settings=Settings({'HW1_DEFER_JAPAN_REDIRECT':enabled}),spider=SimpleNamespace(capture=capture))
                middleware=PilotTrafficMiddleware.from_crawler(crawler)
                resp=response()
                capture.request_started(resp.request)
                with self.assertRaises(PilotResponseStop) as caught:
                    middleware.process_response(resp.request,resp)
                self.assertEqual(caught.exception.reason,REASON if enabled else 'redirect_outside_selected_source')
                self.assertEqual(capture.pause_path.exists(),not enabled)
                self.assertEqual(capture.last_product_response['http_status'],200)
                self.assertTrue(Path(capture.last_product_response['storage_path']).exists())

    def test_verification_on_japan_still_pauses_first(self):
        with tempfile.TemporaryDirectory() as folder:
            capture=PilotCapture(folder,'capture',US,'fixture')
            crawler=SimpleNamespace(settings=Settings({'HW1_DEFER_JAPAN_REDIRECT':True}),spider=SimpleNamespace(capture=capture))
            resp=response(body=b'<form action="/errors_page/validateCaptcha"><button>Continue shopping</button></form>')
            capture.request_started(resp.request)
            with self.assertRaises(PilotResponseStop) as caught:
                PilotTrafficMiddleware.from_crawler(crawler).process_response(resp.request,resp)
            self.assertEqual(caught.exception.reason,'restricted_or_login_response')
            self.assertTrue(capture.pause_path.exists())

    @unittest.skipUnless(os.getenv('HW1_JAPAN_DB_TEST')=='1','explicit isolated DB test flag required')
    def test_japan_commit_then_next_product_in_isolated_schema(self):
        from amazon_pages.utils import db
        from amazon_pages.utils.stage2_db import connect
        from amazon_pages.utils.stage2_acceptance import migration_text
        schema='task2_jp_test_'+uuid.uuid4().hex[:12]
        folder=ROOT/'output/stage21'/schema
        folder.mkdir(parents=True)
        with connect() as conn:
            production_before=conn.execute('SELECT (SELECT count(*) FROM crawl.crawl_attempts),(SELECT count(*) FROM crawl.page_evidence)').fetchone()
            ddl=(ROOT/'sql/10_create_task2_tables.sql').read_text(encoding='utf-8')
            conn.execute(ddl.replace('CREATE SCHEMA IF NOT EXISTS crawl;','CREATE SCHEMA '+schema+';').replace('crawl.',schema+'.'))
            conn.execute(migration_text(schema))
            conn.execute(f'INSERT INTO {schema}.crawl_queue(product_id) VALUES (%s),(%s)',(ASIN,'B000000001'))
            first=db.begin_live_pilot(conn,asin=ASIN,run_id='fixed_jp',url=US,metadata={},schema=schema)
            db.mark_pilot_dispatch(conn,first,schema=schema)
        @contextlib.contextmanager
        def connection():
            with connect() as conn: yield conn
        finish=db.finish_live_pilot
        spider=SessionBatchSpider(batch_dir=str(folder))
        spider.settings=Settings({'HW1_DEFER_JAPAN_REDIRECT':True,'HW1_SESSION_BUDGET':900})
        spider.targets,spider.asin=[ASIN,'B000000001'],ASIN
        spider.batch_started=time.monotonic()
        spider.dsn='isolated_fixture'
        spider.capture=PilotCapture(folder,'first',US,'fixture')
        spider.capture.attempt_id=first
        spider.run_id='first'
        middleware=PilotTrafficMiddleware.from_crawler(SimpleNamespace(settings=spider.settings,spider=spider))
        with patch('amazon_pages.utils.db.get_pool',return_value=SimpleNamespace(connection=connection)), \
             patch('amazon_pages.utils.db.finish_live_pilot',side_effect=lambda conn,**kw: finish(conn,schema=schema,**kw)):
            resp=response()
            spider.capture.request_started(resp.request)
            with self.assertRaises(PilotResponseStop) as caught:
                middleware.process_response(resp.request,resp)
            ProductSpider.on_error(spider,Failure(caught.exception))
            saved=json.loads((spider.capture.run_dir/'result.json').read_text(encoding='utf-8'))
            self.assertTrue(can_defer_japan(saved))
            self.assertFalse(spider.capture.pause_path.exists())
            with patch.object(spider,'_start_pilot',return_value=iter([Request('https://www.amazon.com/dp/B000000001/')])):
                self.assertEqual(len(list(spider.advance())),1)
            with connect() as conn:
                second=db.begin_live_pilot(conn,asin='B000000001',run_id='fixed_next',url='https://www.amazon.com/dp/B000000001/',metadata={},schema=schema)
                db.mark_pilot_dispatch(conn,second,schema=schema)
            spider.capture=PilotCapture(folder,'second','https://www.amazon.com/dp/B000000001/','fixture')
            spider.capture.attempt_id=second
            req=Request(spider.capture.target_url,meta={'asin':'B000000001','browser_capture':{'main_document_finished':True}})
            normal=HtmlResponse(req.url,request=req,status=200,body=b'<input id="ASIN" value="B000000001"><span id="productTitle">Next product</span>',encoding='utf-8')
            spider.capture.request_started(req)
            middleware.process_response(req,normal)
            ProductSpider.parse_page(spider,normal)
        with connect() as conn:
            self.assertEqual(dict(conn.execute(f'SELECT product_id,crawl_status FROM {schema}.crawl_queue')),
                             {ASIN:'manual_review','B000000001':'success'})
            self.assertEqual(conn.execute(f'SELECT count(*) FROM {schema}.page_evidence').fetchone()[0],2)
            row=conn.execute(f'SELECT url,final_url,http_status,identity_check FROM {schema}.page_evidence WHERE product_id=%s',(ASIN,)).fetchone()
            self.assertEqual(row[:3],(US,JP,200))
            self.assertEqual(row[3]['reason'],REASON)
            self.assertEqual(conn.execute('SELECT (SELECT count(*) FROM crawl.crawl_attempts),(SELECT count(*) FROM crawl.page_evidence)').fetchone(),production_before)
        atomic_json(folder/'acceptance.json',{'passed':True,'schema':schema,'website_requests':0,
            'production_crawl_writes':0,'japan_state':'manual_review','next_product_state':'success'})
        print('isolated_japan_acceptance='+str(folder),flush=True)


if __name__=='__main__':unittest.main()
