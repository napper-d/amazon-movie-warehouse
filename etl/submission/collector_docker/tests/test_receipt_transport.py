"""Real Linux tar transport through download/archive/receipt/reclaim/restart."""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from collector.storage import Store
from collector.reclaim import submit
from collector.core.utils.live_capture import atomic_json
from test_storage import sample


@unittest.skipUnless(os.name=='posix','Linux fcntl transport integration')
class ReceiptTransportTests(unittest.TestCase):
    def test_incremental_transfer_reclaim_repeat_and_lost_cache_detection(self):
        from tools.pull_results import download, acknowledge_local, REMOTE_PROGRAM
        if os.getenv('FILECOLLECTOR_TEST_ROOT'):
            Path(os.environ['FILECOLLECTOR_TEST_ROOT']).mkdir(parents=True,exist_ok=True)
        with tempfile.TemporaryDirectory(dir=os.getenv('FILECOLLECTOR_TEST_ROOT')) as name:
            root = Path(name)
            remote = root/'remote'
            c = dict(data=str(remote/'data'),node_id='test',assignment_id='transport')
            atomic_json(remote/'config/collector.json',c)
            asins = ['B000000001','B000000002']
            store = Store(remote/'data',asins,'test','transport','https://www.amazon.com')
            for i,asin in enumerate(asins,1):
                store.finish(sample(store,asin,i),asin,{'outcome':'success'})
                store.seal(partial=True)
            def runner(command,stdin=None,stdout=None,check=False):
                return subprocess.run([sys.executable,'-c',REMOTE_PROGRAM],stdin=stdin,stdout=stdout,check=False)
            options = dict(server='127.0.0.1',user='root',port=22,remote_directory=str(remote),
                           node_id='test',assignment_id='transport',cache=root/'local/bundles',
                           min_free_gb=0,max_bundles=1,runner=runner)
            with contextlib.redirect_stdout(io.StringIO()), patch('tools.pull_results.find_ssh_tool',return_value='ssh'):
                first = download(**options)
                self.assertEqual(len(first['transferred']),1)
                request = acknowledge_local(options['cache'],root/'archive',first,root/'receipts.json',0)
                self.assertEqual(submit(c,request)['completed_bundles'],1)
                second = download(**options)
                self.assertEqual(len(second['transferred']),1)
                self.assertNotEqual(first['transferred'],second['transferred'])
                request = acknowledge_local(options['cache'],root/'archive',second,root/'receipts.json',0)
                # This API reports the batches in this request, not every historic
                # receipt. Check the cumulative retained ledgers separately.
                response = submit(c,request)
                self.assertEqual(response['completed_bundles'],len(request['receipts']))
                from collector.reclaim import summary
                self.assertEqual(summary(remote/'data', first['transferred']+second['transferred'])['completed_bundles'],2)
                repeated = download(**options)
                self.assertEqual(repeated['transferred'],[])
                resumed = Store(remote/'data',asins,'test','transport','https://www.amazon.com')
                resumed.seal(partial=True)
                self.assertEqual(len(resumed.records),2)
                self.assertEqual(len(resumed.exported),2)
                self.assertFalse(list((remote/'data/exports').glob('*/bundle.tar')))
                with self.assertRaises(RuntimeError):
                    download(**dict(options,cache=root/'lost-cache/bundles'))
            for ready in (root/'local/bundles').glob('*/READY.json'):
                self.assertTrue((ready.parent/'bundle.tar').exists())
                self.assertTrue((root/'archive'/ready.parent.name/'RECEIVED.json').exists())


if __name__=='__main__':
    unittest.main()
