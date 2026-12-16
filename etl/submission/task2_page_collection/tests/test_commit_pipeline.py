"""Deterministic pipeline tests; real DB tests require an isolated local cluster."""
import gzip
import hashlib
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import patch, Mock

import psycopg
from psycopg.conninfo import conninfo_to_dict
from scrapy.http import Request, HtmlResponse
from scrapy.settings import Settings
from scrapy.exceptions import CloseSpider
from amazon_pages.utils import db
from amazon_pages.utils.acquisition_commit import CommitJob, evidence_for, execute_job, publish_job
from amazon_pages.utils.commit_queue import BoundedCommitter, recover_batch, require_no_pending_jobs
from amazon_pages.utils.live_capture import PilotCapture, atomic_json
from amazon_pages.utils.parallel_batch import Config, worker_settings, reconcile_running
from amazon_pages.spiders.session_batch_spider import SessionBatchSpider


class QueueTests(unittest.TestCase):
    def test_abnormal_current_response_is_saved_before_failing_commit_barrier(self):
        from amazon_pages.browser import SeleniumTransport
        calls=[]
        request=Request('https://fixture.test/dp/B000000001',meta={'asin':'B000000001'})
        response=HtmlResponse(request.url,status=200,body=b'<form action="/ap/signin"></form>',encoding='utf-8',request=request)
        def fail():
            calls.append('barrier'); raise CloseSpider('fixture')
        spider=SimpleNamespace(pending_context=object(),commit_barrier=fail,
            capture=SimpleNamespace(response_received=lambda *_:calls.append('saved')))
        transport=SeleniumTransport(SimpleNamespace(settings=Settings({'HW1_SELENIUM_ENABLED':True}),spider=spider))
        transport.driver=object(); transport.navigate=Mock(return_value=response)
        with self.assertRaises(CloseSpider): transport.process_request(request)
        self.assertEqual(calls,['saved','barrier'])
    def test_mode_default_validation_and_propagation(self):
        self.assertEqual(Config().validate().execution_mode,'serial')
        self.assertEqual(Config('selenium').validate().execution_mode,'serial')
        with self.assertRaises(ValueError): Config(execution_mode='other').validate()
        self.assertEqual(worker_settings(Config(execution_mode='pipeline'),'batch','w',Path('out'),Path('g'),Path('p'))['HW1_EXECUTION_MODE'],'pipeline')

    def test_one_slot_and_failure_notification_without_reactor(self):
        entered, release, failed = threading.Event(), threading.Event(), threading.Event()
        def execute(*args):
            entered.set(); release.wait(3)
            raise OSError('fixture')
        with tempfile.TemporaryDirectory() as folder:
            capture = PilotCapture(Path(folder),'run','https://fixture.test/dp/B000000001','ua')
            capture.attempt_id=1
            job=CommitJob.create(capture,{}, {},{})
            queue=BoundedCommitter('fixture',lambda _:failed.set(),execute=execute)
            queue.submit(job)
            self.assertTrue(entered.wait(3))
            with self.assertRaises(RuntimeError): queue.submit(job)
            release.set()
            self.assertTrue(failed.wait(3))
            with self.assertRaises(OSError): queue.collect_ready(wait=True)
            queue.close()
            self.assertFalse((capture.run_dir/'commit_published.json').exists())


@unittest.skipUnless(os.getenv('HW1_PIPELINE_TEST_DSN'),'explicit isolated DB required')
class DatabasePipelineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dsn=os.environ['HW1_PIPELINE_TEST_DSN']
        options=conninfo_to_dict(cls.dsn)
        if (options.get('dbname')!='pipeline_tests' or options.get('host')!='127.0.0.1'
                or int(options.get('port',5432))==5432):
            raise ValueError('isolated_pipeline_test_database_required')
        root=Path(__file__).resolve().parents[1]
        with psycopg.connect(cls.dsn) as conn:
            conn.execute((root/'sql/10_create_task2_tables.sql').read_text('utf-8'))
            conn.execute((root/'sql/12_local_snapshot_import.sql').read_text('utf-8'))

    def setUp(self):
        db.close_pool()
        self.folder=tempfile.TemporaryDirectory()
        self.root=Path(self.folder.name)
        self.batch='parallel_'+'e'*32
        self.chunk=self.root/'output/stage18'/self.batch/'worker_01/chunk_00001'
        self.chunk.mkdir(parents=True)
        with psycopg.connect(self.dsn) as conn:
            conn.execute('TRUNCATE crawl.crawl_queue CASCADE')

    def tearDown(self):
        if hasattr(self,'transport'):
            self.transport.close()
        if hasattr(self,'server'):
            self.server.shutdown(); self.server.server_close()
        db.close_pool()
        self.folder.cleanup()

    def capture(self, asin, number=1, collect=True):
        capture=PilotCapture(self.chunk.parent/'captures','pilot_'+str(number),getattr(self,'origin','https://fixture.test')+'/dp/'+asin,'ua')
        context={'asin':asin,'run_id':capture.run_dir.name,'batch_id':self.batch,'worker_id':'worker_01',
                 'chunk_dir':str(self.chunk),'entry':{'sequence':number,'asin':asin,'run_id':capture.run_dir.name,
                 'run_dir':str(capture.run_dir),'retry_index':0}}
        with db.get_pool(self.dsn).connection() as conn:
            conn.execute('INSERT INTO crawl.crawl_queue(product_id) VALUES(%s)',(asin,))
            capture.attempt_id=db.begin_live_pilot(conn,asin=asin,run_id=context['run_id'],url=capture.target_url,
                metadata={'run_dir':str(capture.run_dir),'request_config':{'HW1_BATCH_ID':self.batch,'HW1_EXECUTION_MODE':'pipeline'}})
            db.mark_pilot_dispatch(conn,capture.attempt_id)
        req=Request(capture.target_url,meta={'asin':asin})
        capture.request_started(req)
        body=f'<html><input id="ASIN" value="{asin}"><span id="productTitle">Product</span></html>'.encode()
        response=HtmlResponse(req.url,body=body,status=200,encoding='utf-8',request=req)
        if not collect:
            capture.exchanges.clear()
            return capture, None, None
        capture.response_received(req,response)
        from amazon_pages.utils.detect import inspect
        identity=inspect(response)
        return capture,response,CommitJob.create(capture,identity,evidence_for(capture,response,identity),context)

    def test_frozen_job_and_idempotent_lost_receipt_recovery(self):
        capture,response,job=self.capture('B000000001')
        job.save()
        capture.exchanges[0]['url']='https://mutated.invalid'
        first=execute_job(self.dsn,job)
        (capture.run_dir/'commit_receipt.json').unlink()
        second=execute_job(self.dsn,job)
        self.assertEqual(first['evidence_id'],second['evidence_id'])
        result=publish_job(job,second)
        self.assertNotEqual(result['exchanges'][0]['url'],'https://mutated.invalid')
        with psycopg.connect(self.dsn) as conn:
            self.assertEqual(conn.execute('SELECT count(*) FROM crawl.page_evidence').fetchone()[0],1)
            self.assertEqual(conn.execute('SELECT attempt_count FROM crawl.crawl_queue').fetchone()[0],1)

    def test_corrupt_snapshot_does_not_commit(self):
        capture,response,job=self.capture('B000000001'); job.save()
        Path(job.data['evidence']['storage_path']).write_bytes(gzip.compress(b'corrupt'))
        with self.assertRaises(ValueError): execute_job(self.dsn,job)
        with psycopg.connect(self.dsn) as conn:
            self.assertEqual(conn.execute('SELECT count(*) FROM crawl.page_evidence').fetchone()[0],0)

    def test_serial_summary_write_failure_preserves_committed_database_success(self):
        capture,response,job=self.capture('B000000001')
        spider=SessionBatchSpider(batch_dir=str(self.chunk))
        spider.capture=capture;spider.dsn=self.dsn
        spider.settings=Settings({'HW1_EXECUTION_MODE':'serial'})
        from amazon_pages.utils.detect import inspect
        with patch.object(capture,'summary',side_effect=PermissionError('fixture')):
            with self.assertRaises(PermissionError):spider._finish(response,inspect(response))
        self.assertTrue(capture.closed)
        with psycopg.connect(self.dsn) as conn:
            self.assertEqual(conn.execute('SELECT outcome FROM crawl.crawl_attempts').fetchone()[0],'success')
            self.assertEqual(conn.execute('SELECT crawl_status FROM crawl.crawl_queue').fetchone()[0],'success')
            self.assertEqual(conn.execute('SELECT count(*) FROM crawl.page_evidence').fetchone()[0],1)

    def test_reconcile_leaves_persisted_job_for_explicit_recovery(self):
        capture,response,job=self.capture('B000000001'); job.save()
        with psycopg.connect(self.dsn) as conn:
            result=reconcile_running(conn,self.batch)
            self.assertTrue(result[0]['pending_recovery'])
            self.assertEqual(conn.execute('SELECT outcome FROM crawl.crawl_attempts').fetchone()[0],'running')

    def test_explicit_recovery_after_lost_ack_preserves_pause_and_releases_owned_lock(self):
        capture,response,job=self.capture('B000000001'); job.save()
        batch_dir=self.chunk.parent.parent
        # Coordinator crash: no finished_at, but every recorded owner is dead.
        atomic_json(batch_dir/'report.json',{'batch_id':self.batch,
            'process_registry':[{'pid':99999999,'created_epoch':1}]})
        live=self.root/'output/stage3'; live.mkdir(parents=True)
        lock=live/'small_batch.lock'; lock.write_text(self.batch)
        pause=live/'source_pause.json'; pause.write_text('{"reason":"fixture_pause"}')
        with self.assertRaises(ValueError): require_no_pending_jobs(batch_dir.parent)
        first=execute_job(self.dsn,job)
        (capture.run_dir/'commit_receipt.json').unlink()
        with patch('amazon_pages.utils.stage2_db.ROOT',self.root), \
             patch('amazon_pages.utils.windows_support.process_identity',return_value=None):
            self.assertEqual(recover_batch(batch_dir,self.dsn),[capture.attempt_id])
            self.assertEqual(recover_batch(batch_dir,self.dsn),[])
        self.assertFalse(lock.exists()); self.assertTrue(pause.exists())
        self.assertTrue((batch_dir/'recovered_small_batch.lock').exists())
        require_no_pending_jobs(batch_dir.parent)
        collection=json.loads((self.chunk/'collection.json').read_text('utf-8'))
        self.assertEqual(len(collection['results']),1)
        self.assertEqual(collection['results'][0]['result']['evidence_id'],first['evidence_id'])
        status=json.loads((batch_dir/'status.json').read_text('utf-8'))
        self.assertEqual(status['pending_recovery'],[])
        self.assertEqual(status['outcome_counts'],{'success':1})

    def test_recovery_rejects_live_owner_and_foreign_lock(self):
        capture,response,job=self.capture('B000000001'); job.save()
        batch_dir=self.chunk.parent.parent
        expected={'pid':99999999,'created_epoch':1}
        atomic_json(batch_dir/'report.json',{'batch_id':self.batch,'finished_at':'fixture','process_registry':[expected]})
        with patch('amazon_pages.utils.stage2_db.ROOT',self.root), \
             patch('amazon_pages.utils.windows_support.process_identity',return_value=expected):
            with self.assertRaises(ValueError): recover_batch(batch_dir,self.dsn)
        live=self.root/'output/stage3'; live.mkdir(parents=True)
        (live/'small_batch.lock').write_text('foreign')
        with patch('amazon_pages.utils.stage2_db.ROOT',self.root), \
             patch('amazon_pages.utils.windows_support.process_identity',return_value=None):
            with self.assertRaises(ValueError): recover_batch(batch_dir,self.dsn)
        self.assertEqual((live/'small_batch.lock').read_text(),'foreign')

    def test_failed_a_commit_preserves_b_job_and_never_dispatches_c(self):
        from amazon_pages.utils.commit_queue import execute_job as real_execute, recovery_required
        a,ra,_=self.capture('B000000001')
        spider=SessionBatchSpider(batch_dir=str(self.chunk))
        spider.targets=['B000000001','B000000002','B000000003']
        spider.asin=spider.targets[0]; spider.run_id=a.run_dir.name; spider.capture=a; spider.dsn=self.dsn
        spider.settings=Settings({'HW1_EXECUTION_MODE':'pipeline','HW1_BATCH_ID':self.batch,'HW1_WORKER_ID':'worker_01','HW1_SESSION_BUDGET':900})
        spider.batch_started=time.monotonic(); spider.pilot_lock=a.root/'single_live.lock'
        spider.pilot_lock.write_text(spider.run_id)
        release=threading.Event()
        def failed_execute(*args):
            release.wait(5); raise OSError('isolated fixture commit failure')
        def next_page():
            self.assertEqual(spider.asin,'B000000002')
            b,rb,_=self.capture(spider.asin,2)
            spider.capture=b; spider.run_id=b.run_dir.name
            spider.pilot_lock=b.root/'single_live.lock'; spider.pilot_lock.write_text(spider.run_id)
            yield rb
        try:
            with patch('amazon_pages.utils.commit_queue.execute_job',side_effect=failed_execute), \
                 patch.object(spider,'_start_pilot',side_effect=next_page) as start:
                responses=list(spider.parse_page(ra))
                release.set()
                with self.assertRaises(CloseSpider): list(spider.parse_page(responses[0]))
                self.assertEqual(start.call_count,1)
            self.assertEqual(len(recovery_required(self.chunk.parent.parent)),2)
            with psycopg.connect(self.dsn) as conn:
                self.assertEqual(len(reconcile_running(conn,self.batch)),2)
                self.assertEqual(conn.execute('SELECT count(*) FROM crawl.page_evidence').fetchone()[0],0)
            self.assertTrue(spider.capture.pause_path.exists())
        finally:
            release.set()
            if spider.committer: spider.committer.close()

    def test_region_timeout_drains_previous_commit_then_retries_without_global_pause(self):
        from twisted.python.failure import Failure
        from amazon_pages.browser import BrowserDocumentTimeout
        from amazon_pages.utils.navigation_gate import NavigationGate
        gate = NavigationGate.create(self.root/'gate.sqlite3', .01, 60)
        gate.configure_long_running({})
        a, response, _ = self.capture('B000000001')
        spider = SessionBatchSpider(batch_dir=str(self.chunk))
        spider.targets = ['B000000001', 'B000000002', 'B000000003']
        spider.asin = spider.targets[0]
        spider.capture, spider.run_id, spider.dsn = a, a.run_dir.name, self.dsn
        spider.batch_started = time.monotonic()
        spider.settings = Settings({'HW1_EXECUTION_MODE': 'pipeline', 'HW1_BATCH_ID': self.batch,
            'HW1_WORKER_ID': 'worker_01', 'HW1_SESSION_BUDGET': 900, 'HW1_LONG_RUNNING': True,
            'HW1_NAVIGATION_GATE': gate.path, 'HW1_TRANSIENT_RETRIES': 1})
        spider.pilot_lock = a.root/'single_live.lock'
        spider.pilot_lock.write_text(spider.run_id)
        def start_b():
            self.assertEqual(spider.asin, 'B000000002')
            b, _, _ = self.capture(spider.asin, 2, collect=False)
            spider.capture, spider.run_id = b, b.run_dir.name
            yield Request(b.target_url)
        try:
            with patch.object(spider, '_start_pilot', side_effect=start_b):
                requests = list(spider.parse_page(response))
            self.assertIsNotNone(spider.pending_context)
            failure = Failure(BrowserDocumentTimeout(200, 'https://fixture.test/gp/video/servicerestricted'))
            failure.request = requests[0]
            with patch.object(spider, '_start_pilot', return_value=iter([Request(spider.capture.target_url)])), \
                 patch('amazon_pages.spiders.session_batch_spider.time.sleep'):
                self.assertEqual(len(list(spider.on_error(failure))), 1)
            self.assertIsNone(spider.pending_context)
            self.assertEqual([e['result']['outcome'] for e in spider.results], ['success', 'timeout'])
            self.assertEqual(spider.results[-1]['recovery']['action'], 'retry_same_target')
            self.assertEqual(spider.asin, 'B000000002')
            self.assertFalse(spider.capture.pause_path.exists())
            self.assertEqual(gate.health()['terminal_target_counts'], {'normal': 1})
            with psycopg.connect(self.dsn) as conn:
                self.assertEqual(conn.execute('SELECT count(*) FROM crawl.page_evidence').fetchone()[0], 1)
                self.assertEqual(conn.execute("SELECT count(*) FROM crawl.crawl_attempts WHERE outcome='running'").fetchone()[0], 0)
                self.assertEqual(conn.execute("SELECT count(*) FROM crawl.crawl_attempts WHERE outcome='timeout'").fetchone()[0], 1)
        finally:
            if spider.committer:
                spider.committer.close()

    def test_serial_pipeline_results_match_and_b_navigation_overlaps_db_transaction(self):
        from amazon_pages.browser import SeleniumTransport
        from amazon_pages import settings
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                asin=self.path.rsplit('/',1)[-1]
                body=f'<html><input id="ASIN" value="{asin}"><span id="productTitle">Local Chrome</span></html>'.encode()
                self.send_response(200); self.send_header('Content-Type','text/html; charset=utf-8')
                self.send_header('Content-Length',str(len(body))); self.end_headers(); self.wfile.write(body)
            def log_message(self,*args): pass
        server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
        self.server=server
        threading.Thread(target=server.serve_forever,daemon=True).start()
        self.origin=f'http://127.0.0.1:{server.server_port}'
        config=Settings({k:v for k,v in vars(settings).items() if k.isupper()})
        config.setdict({'HW1_SELENIUM_ENABLED':True,'HW1_BROWSER_HEADLESS':True,
            'HW1_BROWSER_PROFILE':str(self.root/'profile'),'DOWNLOAD_DELAY':0})
        crawler=SimpleNamespace(settings=config,spider=None)
        transport=SeleniumTransport(crawler)
        self.transport=transport
        opened = []
        original_open = transport.open
        def open_once():
            original_open()
            opened.append(transport.driver.session_id)
        transport.open = open_once
        sessions = []
        def navigate(capture):
            request=Request(capture.target_url,meta={'asin':capture.target_url.rsplit('/',1)[-1]})
            capture.request_started(request)
            response=transport.process_request(request)
            sessions.append(transport.driver.session_id)
            capture.response_received(request,response)
            return response
        for mode in ('serial','pipeline'):
            with self.subTest(mode=mode):
                with psycopg.connect(self.dsn) as conn: conn.execute('TRUNCATE crawl.crawl_queue CASCADE')
                # Separate capture directories for each mode.
                self.chunk=self.chunk.parent/('chunk_'+mode); self.chunk.mkdir()
                a,ra,ja=self.capture('B000000001',mode+'1',collect=False)
                # File ordering/sequence is independent of the fixture folder name.
                spider=SessionBatchSpider(batch_dir=str(self.chunk))
                spider.targets=['B000000001','B000000002','B000000003']; spider.asin=spider.targets[0]
                spider.capture=a; spider.run_id=a.run_dir.name; spider.dsn=self.dsn
                spider.settings=Settings({'HW1_EXECUTION_MODE':mode,'HW1_BATCH_ID':self.batch,
                    'HW1_WORKER_ID':'worker_01','HW1_SESSION_BUDGET':900,
                    'HW1_PERSISTENT_BROWSER':True,'HW1_RESULT_CHUNK_SIZE':1})
                spider.batch_started=time.monotonic()
                crawler.spider=spider
                ra=navigate(a)
                spider.pilot_lock=a.root/'single_live.lock'; spider.pilot_lock.write_text(spider.run_id)
                entered=threading.Event(); moments={}; original=db.finish_commit_job
                def slow(conn,job,digest,**kwargs):
                    if job['context']['asin']=='B000000001':
                        entered.set(); conn.execute('SELECT pg_sleep(5)')
                    value=original(conn,job,digest,**kwargs)
                    if job['context']['asin']=='B000000001': moments['a_commit']=time.monotonic()
                    return value
                def next_page():
                    if mode=='pipeline': self.assertTrue(entered.wait(3))
                    asin=spider.asin
                    if mode=='pipeline' and asin=='B000000003':
                        self.assertIn('a_commit',moments)  # C cannot bypass the full slot.
                    b,rb,jb=self.capture(asin,mode+asin[-1],collect=False)
                    spider.capture=b; spider.run_id=b.run_dir.name
                    spider.pilot_lock=b.root/'single_live.lock'; spider.pilot_lock.write_text(spider.run_id)
                    rb=navigate(b)
                    if asin=='B000000002': moments['b_navigation']=time.monotonic()
                    yield rb
                try:
                    with patch.object(spider,'_start_pilot',side_effect=next_page),patch.object(db,'finish_commit_job',side_effect=slow):
                        responses=list(spider.parse_page(ra))
                        self.assertEqual(len(responses),1)
                        while responses:
                            responses=list(spider.parse_page(responses[0]))
                    if mode=='pipeline': self.assertLess(moments['b_navigation'],moments['a_commit'])
                    from amazon_pages.utils.state_io import completed_chunk
                    collection, reason, fault = completed_chunk(self.chunk, 0, spider.targets)
                    self.assertEqual(reason, 'selected_products_completed')
                    self.assertIsNone(fault)
                    self.assertEqual([r['result']['outcome'] for r in collection['results']],['success']*3)
                    self.assertEqual([r['asin'] for r in collection['results']],spider.targets)
                    self.assertEqual([r['sequence'] for r in collection['results']], [1,2,3])
                    self.assertEqual(spider.archived_chunks, 2)
                    self.assertEqual(len(spider.results), 1)
                    self.assertEqual(spider.completed_targets,3)
                    with psycopg.connect(self.dsn) as conn:
                        self.assertEqual(conn.execute('SELECT count(*) FROM crawl.page_evidence').fetchone()[0],3)
                        self.assertEqual(conn.execute("SELECT count(*) FROM crawl.crawl_attempts WHERE outcome='running'").fetchone()[0],0)
                finally:
                    if spider.committer: spider.committer.close()
        self.assertEqual(len(opened), 1)
        self.assertEqual(len(sessions), 6)
        self.assertEqual(set(sessions), set(opened))
