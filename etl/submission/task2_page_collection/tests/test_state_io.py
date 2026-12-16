"""Real shared handles, exited-worker validation and publication failure isolation."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
from types import SimpleNamespace

from scrapy.settings import Settings
from amazon_pages.spiders.session_batch_spider import SessionBatchSpider
from amazon_pages.utils.state_io import read_json, open_shared, completed_chunk, replace_file
from amazon_pages.utils.live_capture import atomic_json


class StateIOTests(unittest.TestCase):
    def test_held_shared_reader_does_not_block_atomic_replace_or_read_new_partial_bytes(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'collection.json'
            atomic_json(path,{'version':1,'text':'中文'})
            with open_shared(path) as reader:
                atomic_json(path,{'version':2,'text':'新版本'})
                self.assertEqual(json.loads(reader.read().decode('utf-8'))['version'],1)
                self.assertEqual(read_json(path)['version'],2)
            self.assertTrue(path.exists())
            self.assertFalse(list(Path(folder).glob('*.tmp')))

    def test_concurrent_reader_and_writer_keep_complete_documents(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'state.json';atomic_json(path,{'version':0})
            stop=threading.Event();failures=[]
            def read():
                try:
                    while not stop.is_set():
                        self.assertIsInstance(read_json(path)['version'],int)
                except BaseException as exc:
                    failures.append(type(exc).__name__)
            thread=threading.Thread(target=read);thread.start()
            try:
                for n in range(1,31):atomic_json(path,{'version':n})
            finally:
                stop.set();thread.join(5)
            self.assertEqual(failures,[])
            self.assertEqual(read_json(path)['version'],30)

    def test_exited_worker_never_reports_running_or_retry_pending(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            for state in ('running','starting','one_transient_retry_pending'):
                atomic_json(root/'collection.json',{'results':[],'stop_reason':state})
                value,reason,_=completed_chunk(root,0,['B000000001'])
                self.assertEqual(value['stop_reason'],state)
                self.assertEqual(reason,'worker_exited_without_terminal_state')

    def test_fault_marker_overrides_success_and_process_exit_code_zero(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            atomic_json(root/'collection.json',{'results':[{'asin':'B000000001'}],
                'stop_reason':'selected_products_completed'})
            atomic_json(root/'worker_failure.json',{'reason':'worker_result_publication_failed',
                                                   'error':{'type':'PermissionError'}})
            _,reason,fault=completed_chunk(root,0,['B000000001'])
            self.assertEqual(reason,'worker_result_publication_failed')
            self.assertEqual(fault['error']['type'],'PermissionError')

    def test_incomplete_target_set_nonzero_exit_and_corrupt_collection_are_failures(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            atomic_json(root/'collection.json',{'results':[],'stop_reason':'selected_products_completed'})
            self.assertEqual(completed_chunk(root,0,['B000000001'])[1],'worker_exited_with_incomplete_targets')
            self.assertEqual(completed_chunk(root,2,[])[1],'worker_process_failed')
            (root/'collection.json').write_bytes(b'{broken')
            self.assertEqual(completed_chunk(root,0,[])[1],'worker_collection_unreadable')

    def test_serial_result_file_failure_never_rewrites_committed_result_as_db_failure(self):
        spider=SessionBatchSpider()
        spider.settings=Settings({'HW1_EXECUTION_MODE':'serial'})
        spider.dsn='fixture'
        spider.capture=SimpleNamespace(closed=False,attempt_id=1,
            summary=Mock(side_effect=PermissionError('fixture')))
        identity={'outcome':'success','queue_status':'success'}
        with patch('amazon_pages.utils.acquisition_commit.evidence_for',return_value={}), \
             patch('amazon_pages.utils.acquisition_commit.commit_result',return_value={'evidence_id':1}), \
             patch('amazon_pages.utils.db.finish_live_pilot') as rewrite:
            with self.assertRaises(PermissionError):spider._finish(None,identity)
        rewrite.assert_not_called()
        self.assertTrue(spider.capture.closed)

    @unittest.skipUnless(os.name=='nt','Windows replacement backup recovery')
    def test_failed_native_replace_restores_old_backup_without_losing_staged_bytes(self):
        import ctypes
        with tempfile.TemporaryDirectory() as folder:
            old=Path(folder)/'state.json';new=Path(folder)/'staged.json'
            old.write_bytes(b'old');new.write_bytes(b'new')
            real_replace=os.replace
            failure=PermissionError(13,'fixture');failure.winerror=5
            calls=[]
            def move(source,target):
                calls.append((source,target))
                if len(calls)==1:raise failure
                real_replace(source,target)
            def fail_after_backup(destination,source,backup,*args):
                real_replace(destination,backup)
                ctypes.set_last_error(1177)
                return 0
            with patch('amazon_pages.utils.state_io.os.replace',side_effect=move), \
                 patch('amazon_pages.utils.state_io._windows_replace_api',return_value=fail_after_backup):
                with self.assertRaises(PermissionError) as caught:replace_file(new,old)
            self.assertEqual(caught.exception.windows_replace_error,1177)
            self.assertEqual(old.read_bytes(),b'old')
            self.assertEqual(new.read_bytes(),b'new')
            self.assertFalse(list(Path(folder).glob('*.replace-backup')))

    def test_real_scrapy_callback_error_stops_gate_and_preserves_committed_result(self):
        with tempfile.TemporaryDirectory() as folder:
            target=Path(__file__).parent/'fixtures/publication_failure_engine.py'
            result=subprocess.run([sys.executable,str(target),folder],env=os.environ.copy(),
                stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,encoding='utf-8',
                timeout=35,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            self.assertEqual(result.returncode,0,result.stderr[-2500:]+result.stdout[-1000:])
            data=read_json(Path(folder)/'acceptance.json')
            self.assertEqual(data['finish_reason'],'worker_result_publication_failed')
            self.assertEqual(len(data['requests']),1)
            self.assertTrue(data['committed_result_preserved'])


if __name__=='__main__':
    unittest.main()
