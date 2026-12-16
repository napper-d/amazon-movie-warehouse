"""Reclamation crash recovery, live-writer handoff and retained progress."""
import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from collector.storage import Store, single_writer
from collector.reclaim import PROTOCOL, process, submit
from collector.cli import wait_for_space, DEFAULTS
from collector.core.utils.live_capture import atomic_json
from test_storage import sample


class ReclaimTests(unittest.TestCase):
    def setUp(self):
        parent = Path(os.getenv('FILECOLLECTOR_TEST_ROOT', str(Path(__file__).resolve().parents[1]/'test-data')))
        parent.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=parent)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.asins = ['B000000001','B000000002','B000000003']
        self.c = {**DEFAULTS, 'data':str(self.root), 'node_id':'test','assignment_id':'receipt'}
        self.store = self.load()
        self.store.finish(sample(self.store,self.asins[0],1),self.asins[0],{'outcome':'success'})
        self.store.seal(partial=True)
        self.folder = next((self.root/'exports').iterdir())
        self.ready = json.loads((self.folder/'READY.json').read_text())
        self.receipt = {k:self.ready[k] for k in ('batch_id','sha256','bytes','record_count')}
        self.receipt.update(local_archive_verified=True,local_archive='/local/verified/archive')
        self.request = dict(protocol=PROTOCOL,node_id='test',assignment_id='receipt',receipts=[self.receipt])

    def load(self):
        return Store(self.root,self.asins,'test','receipt','https://www.amazon.com')

    def test_validated_assignment_is_shared_without_rewriting_ledger(self):
        self.submit()
        path=self.folder/'RECLAIMED.json'; before=path.read_bytes()
        from collector.reclaim import load_ledgers
        canonical=self.store.assignment
        ledgers,_=load_ledgers(self.root,canonical)
        stored=next(iter(ledgers.values()))['manifest']['assignment']
        self.assertIs(stored,canonical)
        self.assertIs(stored['asins'],canonical['asins'])
        self.assertEqual(path.read_bytes(),before)

    def test_mismatched_assignment_is_rejected_before_sharing(self):
        self.submit()
        from collector.reclaim import load_ledgers
        different={**self.store.assignment,'asins':['B999999999']}
        with self.assertRaisesRegex(ValueError,'ledger identity differs'):
            load_ledgers(self.root,different)

    def test_store_retains_summary_and_full_inventory_is_revalidated_on_demand(self):
        self.submit()
        path=self.folder/'RECLAIMED.json'; before=path.read_bytes()
        store=self.load(); batch=self.folder.name
        self.assertNotIn('files',store.reclaimed[batch]['manifest'])
        full=store.full_reclaimed_ledger(batch)
        self.assertIn('files',full['manifest'])
        self.assertEqual(path.read_bytes(),before)
        value=json.loads(before)
        entry=next(f for f in value['manifest']['files'] if f['path'].endswith('/metadata.json'))
        entry['sha256']='0'*64
        atomic_json(path,value)
        with self.assertRaisesRegex(ValueError,'metadata changed'):
            store.full_reclaimed_ledger(batch)

    def test_live_reclamation_does_not_cache_full_file_inventory(self):
        atomic_json(self.root/'receipts'/(self.folder.name+'.json'),self.receipt)
        with single_writer(self.root), contextlib.redirect_stdout(io.StringIO()):
            process(self.store)
        cached=self.store.reclaimed[self.folder.name]
        self.assertEqual(cached['state'],'reclaimed')
        self.assertNotIn('files',cached['manifest'])
        self.assertIn('files',json.loads((self.folder/'RECLAIMED.json').read_text())['manifest'])

    def submit(self):
        with contextlib.redirect_stdout(io.StringIO()):
            return submit(self.c,self.request)

    def test_receipt_reclaims_both_copies_and_restart_keeps_progress(self):
        archive_size = (self.folder/'bundle.tar').stat().st_size
        result = self.submit()
        self.assertEqual(result['completed_bundles'],1)
        self.assertGreater(result['acknowledged_freed_bytes'],archive_size)
        self.assertFalse((self.folder/'bundle.tar').exists())
        self.assertFalse((self.root/self.store.records[0]['snapshot_path']).exists())
        self.assertTrue((self.root/'captures'/self.store.records[0]['capture_id']/'metadata.json').exists())
        store = self.load()
        self.assertEqual(len(store.records),1)
        self.assertEqual(len(store.exported),1)
        store.seal(partial=True)
        self.assertEqual(len(list((self.root/'exports').iterdir())),1)
        self.assertEqual(self.submit()['acknowledged_freed_bytes'],result['acknowledged_freed_bytes'])

    def test_stopped_incomplete_capture_does_not_block_sealed_bundle_cleanup(self):
        unfinished=sample(self.store,self.asins[1],2).run_dir
        before={p.name:p.read_bytes() for p in unfinished.iterdir() if p.is_file()}
        (self.root/'STOP').write_text('operator stop')
        result=self.submit()
        self.assertEqual(result['completed_bundles'],1)
        self.assertFalse((self.folder/'bundle.tar').exists())
        self.assertEqual(before,{p.name:p.read_bytes() for p in unfinished.iterdir() if p.is_file()})
        self.assertFalse((unfinished/'COMPLETE.json').exists())
        self.assertEqual((self.root/'STOP').read_text(),'operator stop')
        # Collecting remains strict: cleanup is not implicit capture recovery.
        with self.assertRaisesRegex(ValueError,'incomplete attempt requires explicit recovery'):
            self.load()

    def test_cleanup_does_not_construct_store_or_verify_unrelated_bundles(self):
        self.store.finish(sample(self.store,self.asins[1],2),self.asins[1],{'outcome':'success'})
        self.store.seal(partial=True)
        other=next(p for p in (self.root/'exports').iterdir() if p!=self.folder)
        with (other/'bundle.tar').open('ab') as stream: stream.write(b'unrelated damaged archive')
        from collector.reclaim import verify_bundle
        with patch('collector.storage.Store',side_effect=AssertionError('full history reconstruction')), \
             patch('collector.reclaim.verify_bundle',wraps=verify_bundle) as verify:
            result=self.submit()
        self.assertEqual(result['completed_bundles'],1)
        self.assertEqual(verify.call_count,1)
        self.assertEqual(verify.call_args.args[0],self.folder)
        self.assertTrue((other/'bundle.tar').exists())

    def test_cleanup_refresh_includes_previous_batches_without_new_receipt(self):
        self.submit()
        request=dict(self.request,receipts=[],status_batches=[self.folder.name])
        with contextlib.redirect_stdout(io.StringIO()): result=submit(self.c,request)
        self.assertEqual(result['completed_bundles'],1)
        self.assertEqual(result['queued_bundles'],0)

    def test_incomplete_capture_does_not_relax_confirmed_bundle_integrity(self):
        sample(self.store,self.asins[1],2)
        with (self.folder/'bundle.tar').open('ab') as stream:
            stream.write(b'corrupted')
        with self.assertRaisesRegex(ValueError,'bundle archive integrity'):
            self.submit()
        self.assertTrue((self.folder/'bundle.tar').exists())
        self.assertTrue((self.root/self.store.records[0]['snapshot_path']).exists())

    def test_busy_writer_queues_then_consumes_without_touching_unacknowledged_capture(self):
        second = self.store.finish(sample(self.store,self.asins[1],2),self.asins[1],{'outcome':'success'})
        with single_writer(self.root):
            result = self.submit()
            self.assertEqual(result['queued_bundles'],1)
            self.assertTrue((self.folder/'bundle.tar').exists())
            with contextlib.redirect_stdout(io.StringIO()):
                process(self.store)
        self.assertTrue((self.root/second['snapshot_path']).exists())
        resumed = self.load()
        self.assertEqual(len(resumed.records),2)
        self.assertEqual(len(resumed.exported),1)

    def test_bad_hash_or_identity_never_publishes_receipt(self):
        self.receipt['sha256'] = '0'*64
        with self.assertRaises(ValueError):
            self.submit()
        self.assertFalse((self.root/'receipts').exists())
        self.assertTrue((self.folder/'bundle.tar').exists())
        self.request['assignment_id'] = 'other'
        with self.assertRaises(ValueError):
            self.submit()

    def test_transfer_lock_defers_deletion(self):
        with single_writer(self.root/'transfer'):
            result = self.submit()
        self.assertEqual(result['queued_bundles'],1)
        self.assertTrue((self.folder/'bundle.tar').exists())
        with contextlib.redirect_stdout(io.StringIO()):
            process(self.load())
        self.assertFalse((self.folder/'bundle.tar').exists())

    def test_receiver_waits_for_live_worker_to_finish_queued_cleanup(self):
        with single_writer(self.root), contextlib.redirect_stdout(io.StringIO()):
            with patch('collector.reclaim.time.sleep',side_effect=lambda seconds:process(self.store)):
                result = submit(self.c,self.request,wait_seconds=2)
        self.assertEqual(result['completed_bundles'],1)
        self.assertEqual(result['queued_bundles'],0)

    def test_crash_after_payload_unlink_recovers_without_recrawl_or_reexport(self):
        unlink = Path.unlink
        def interrupted(path,*args,**kwargs):
            if path.name=='bundle.tar':
                raise OSError('fixture crash before archive removal')
            return unlink(path,*args,**kwargs)
        with patch.object(Path,'unlink',interrupted):
            with self.assertRaises(OSError):
                self.submit()
        self.assertTrue((self.folder/'RECLAIMED.json').exists())
        self.assertFalse((self.root/self.store.records[0]['snapshot_path']).exists())
        resumed = self.load()
        with contextlib.redirect_stdout(io.StringIO()):
            process(resumed)
        self.assertFalse((self.folder/'bundle.tar').exists())
        self.assertEqual(len(self.load().records),1)
        self.assertEqual(json.loads((self.folder/'RECLAIMED.json').read_text())['state'],'reclaimed')

    def test_retained_metadata_tampering_blocks_restart(self):
        self.submit()
        metadata = self.root/'captures'/self.store.records[0]['capture_id']/'metadata.json'
        metadata.write_text('{}')
        with self.assertRaises(ValueError):
            self.load()

    def test_unconfirmed_missing_file_still_blocks_restart(self):
        (self.root/self.store.records[0]['snapshot_path']).unlink()
        with self.assertRaises((ValueError,FileNotFoundError)):
            self.load()

    def test_ledger_cannot_target_files_outside_acknowledged_captures(self):
        self.submit()
        path = self.folder/'RECLAIMED.json'
        ledger = json.loads(path.read_text())
        ledger['manifest']['files'].append(dict(path='../outside',bytes=0,sha256='0'*64))
        atomic_json(path,ledger)
        with self.assertRaises(ValueError):
            self.load()

    def test_low_space_seals_tail_processes_receipts_and_resumes(self):
        # This worker owns data. The receiver can only queue its confirmation.
        with single_writer(self.root):
            self.submit()
            checks = []
            def usage(root):
                checks.append(1)
                return SimpleNamespace(free=0 if len(checks)<3 else 10*1024**3)
            with patch('collector.cli.shutil.disk_usage',side_effect=usage), \
                 patch('collector.cli.time.sleep') as sleep, contextlib.redirect_stdout(io.StringIO()):
                self.assertTrue(wait_for_space(self.store,self.c,[]))
            self.assertTrue(sleep.called)
        self.assertFalse((self.folder/'bundle.tar').exists())
        self.assertEqual(json.loads((self.root/'status.json').read_text())['stop_reason'],'disk_space_restored')

    def test_operator_stop_interrupts_low_space_wait(self):
        (self.root/'STOP').write_text('operator')
        with patch('collector.cli.shutil.disk_usage',return_value=SimpleNamespace(free=0)), \
             contextlib.redirect_stdout(io.StringIO()):
            self.assertFalse(wait_for_space(self.store,self.c,[]))
        self.assertTrue((self.root/'STOP').exists())


if __name__=='__main__':
    unittest.main()
