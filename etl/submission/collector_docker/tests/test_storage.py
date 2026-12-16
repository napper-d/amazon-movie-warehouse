"""Failure-boundary tests for portable file results; no network or production DB."""
import gzip
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from collector.storage import Store, single_writer, verify_bundle
from collector.core.utils.live_capture import atomic_bytes, atomic_json, now


def sample(store, asin, number):
    import hashlib
    directory = store.root/'captures'/f'{number:032x}'
    directory.mkdir()
    body = f'<html><input id="ASIN" value="{asin}"><span id="productTitle">Fixture</span></html>'.encode()
    path = directory/'snapshot.body.gz'
    atomic_bytes(path, gzip.compress(body, mtime=0))
    atomic_json(directory/'STARTED.json', {'asin': asin, 'started_at': now()})
    response = {'storage_path': str(path), 'body_sha256': hashlib.sha256(body).hexdigest(),
        'received_at': now(), 'http_status': 200, 'url': 'https://www.amazon.com/dp/'+asin,
        'kind': 'product', 'browser_capture': {'snapshot_kind': 'raw_response_html'}}
    return SimpleNamespace(run_dir=directory, target_url=response['url'], product_dispatched=True,
                           last_product_response=response, exchanges=[response])


class StorageTests(unittest.TestCase):
    def setUp(self):
        temp_root = Path(os.getenv('FILECOLLECTOR_TEST_ROOT', str(Path(__file__).resolve().parents[1]/'test-data')))
        temp_root.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=temp_root)
        self.root = Path(self.temp.name)
        self.asins = [f'T{i:09d}' for i in range(1, 401)]
        self.store = Store(self.root, self.asins, 'test', 'assignment', 'https://www.amazon.com')

    def tearDown(self):
        self.temp.cleanup()

    def test_400_two_packages_resume_without_reexport(self):
        for i, asin in enumerate(self.asins, 1):
            self.store.finish(sample(self.store, asin, i), asin, {'outcome': 'success'})
        packages = sorted((self.root/'exports').glob('*/READY.json'))
        self.assertEqual([verify_bundle(p.parent)['record_count'] for p in packages], [200, 200])
        resumed = Store(self.root, self.asins, 'test', 'assignment', 'https://www.amazon.com')
        resumed.seal(partial=True)
        self.assertEqual(len(resumed.records), 400)
        self.assertEqual(len(list((self.root/'exports').glob('*/READY.json'))), 2)
        self.assertFalse(Path(resumed.records[0]['snapshot_path']).is_absolute())

    def test_partial_export_and_corruption_rejected(self):
        self.store.finish(sample(self.store, self.asins[0], 1), self.asins[0], {'outcome': 'success'})
        self.store.seal(partial=True)
        package = next((self.root/'exports').glob('*/READY.json')).parent
        self.assertTrue(verify_bundle(package)['partial'])
        with (package/'bundle.tar').open('ab') as stream:
            stream.write(b'corrupt')
        with self.assertRaises(ValueError):
            verify_bundle(package)

    def test_compact_history_keeps_full_evidence_on_disk_and_in_export(self):
        import tarfile
        cap=sample(self.store,self.asins[0],1)
        cap.exchanges[0]['browser_capture']['large_observation']='evidence'*10000
        record=self.store.finish(cap,self.asins[0],{'outcome':'success'})
        self.assertNotIn('exchanges',self.store.records[0])
        self.assertNotIn('files',self.store.records[0])
        self.assertEqual(self.store.full_record(self.store.records[0]),record)
        resumed=Store(self.root,self.asins,'test','assignment','https://www.amazon.com')
        self.assertNotIn('exchanges',resumed.records[0])
        resumed.seal(partial=True)
        archive=next((self.root/'exports').glob('*/bundle.tar'))
        with tarfile.open(archive) as bundle:
            exported=json.loads(bundle.extractfile('records.jsonl').read())
        self.assertEqual(exported,record)
        self.assertNotIn('_metadata_sha256',exported)
        self.assertEqual(verify_bundle(archive.parent)['record_count'],1)

    def test_pending_metadata_change_cannot_be_hidden_by_rewriting_marker(self):
        from collector.storage import digest
        record=self.store.finish(sample(self.store,self.asins[0],1),self.asins[0],{'outcome':'success'})
        folder=self.root/'captures'/record['capture_id']
        changed={**record,'outcome':'tampered'}
        atomic_json(folder/'metadata.json',changed)
        atomic_json(folder/'COMPLETE.json',{'capture_id':record['capture_id'],
            'metadata_sha256':digest(folder/'metadata.json')})
        with self.assertRaisesRegex(ValueError,'changed since validation'):
            self.store.seal(partial=True)
        self.assertFalse(list((self.root/'exports').glob('*/READY.json')))

    def test_incomplete_is_not_silently_retried(self):
        cap = sample(self.store, self.asins[0], 1)
        atomic_json(cap.run_dir/'DISPATCHED.json', {'at': now()})
        with self.assertRaisesRegex(ValueError, 'incomplete attempt'):
            Store(self.root, self.asins, 'test', 'assignment', 'https://www.amazon.com')
        recovery = Store(self.root, self.asins, 'test', 'assignment', 'https://www.amazon.com', allow_incomplete=True)
        self.assertEqual(len(recovery.recover()), 1)
        self.assertEqual(recovery.records[0]['outcome'], 'interrupted')
        self.assertTrue(recovery.records[0]['product_request_dispatched'])

    def test_reject_assignment_change_and_concurrent_writer(self):
        with self.assertRaises(ValueError):
            Store(self.root, self.asins[:20], 'test', 'assignment', 'https://www.amazon.com')
        with single_writer(self.root):
            with self.assertRaises(ValueError):
                with single_writer(self.root):
                    pass

    def test_saved_snapshot_tampering_blocks_restart(self):
        record = self.store.finish(sample(self.store, self.asins[0], 1), self.asins[0], {'outcome': 'success'})
        (self.root/record['snapshot_path']).write_bytes(b'changed')
        with self.assertRaises(ValueError):
            Store(self.root, self.asins, 'test', 'assignment', 'https://www.amazon.com')

    def test_receiver_reuses_verified_archive_and_detects_local_changes(self):
        from tools.receive_bundle import receive
        record = self.store.finish(sample(self.store, self.asins[0], 1), self.asins[0], {'outcome': 'success'})
        self.store.seal(partial=True)
        source = next((self.root/'exports').glob('*/READY.json')).parent
        target = self.root/'local_archive'
        first = receive(source, target)
        self.assertFalse(first['reused'])
        self.assertFalse(first['database_imported'])
        self.assertTrue(receive(source, target)['reused'])
        (Path(first['directory'])/record['snapshot_path']).write_bytes(b'changed')
        with self.assertRaises(ValueError):
            receive(source, target)


if __name__ == '__main__':
    unittest.main()
