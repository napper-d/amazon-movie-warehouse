"""Browser diagnostics remain, without system/process resource sampling."""
from datetime import datetime, timezone, timedelta
from io import StringIO
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from scrapy.http import Request
from amazon_pages.utils import telemetry, windows_watch, windows_runtime


class TelemetryTests(unittest.TestCase):
    def test_stage_visible_while_blocked_records_failure_and_restores_outer_stage(self):
        with tempfile.TemporaryDirectory() as folder:
            stages=telemetry.BrowserStages(folder,'worker_01')
            req=Request('https://fixture.test/',meta={'asin':'B000000001'})
            with stages.stage('request',req):
                with self.assertRaises(TimeoutError):
                    with stages.stage('response_body',req):
                        state=json.loads((Path(folder)/'browser_state.json').read_text('utf-8'))
                        self.assertEqual(state['stage'],'response_body')
                        raise TimeoutError('private')
                self.assertEqual(json.loads((Path(folder)/'browser_state.json').read_text('utf-8'))['stage'],'request')
            events=[json.loads(s) for s in (Path(folder)/'browser_stages.jsonl').read_text('utf-8').splitlines()]
            self.assertEqual(events[0]['error_type'],'TimeoutError')
            self.assertNotIn('private',json.dumps(events))
            self.assertEqual(req.meta['browser_stage_timings'][0]['stage'],'response_body')
            self.assertEqual(json.loads((Path(folder)/'browser_state.json').read_text('utf-8'))['state'],'idle')

    def test_diagnostic_write_failure_keeps_original_result_and_exception(self):
        with patch.object(telemetry,'write_latest',side_effect=PermissionError), \
             patch.object(telemetry,'append_event',side_effect=PermissionError):
            stages=telemetry.BrowserStages('fixture','worker')
            with stages.stage('driver_get'):
                result='success'
            self.assertEqual(result,'success')
            with self.assertRaisesRegex(ValueError,'original'):
                with stages.stage('response_body'):
                    raise ValueError('original')
            self.assertGreater(stages.write_errors,0)

    def test_30_second_watch_ignores_old_resource_samples(self):
        snapshot={'collector':{'state':'Running'},'telemetry':{
            'at':(datetime.now(timezone.utc)-timedelta(minutes=5)).isoformat(),
            'cpu_percent':25,'memory':{'available':1024**3,'percent':75}}}
        fake=SimpleNamespace(ROOT=Path('.'),Failure=windows_runtime.Failure,
                             watch_snapshot=Mock(return_value=snapshot),control=Mock())
        with patch.object(windows_watch.time,'sleep',side_effect=KeyboardInterrupt) as sleep, \
             patch('sys.stdout',new_callable=StringIO) as output:
            self.assertEqual(windows_watch.watch(fake,None,None),0)
        sleep.assert_called_once_with(30)
        fake.control.assert_not_called()
        self.assertNotIn('资源',output.getvalue())
        self.assertNotIn('主机CPU',output.getvalue())
        self.assertIn('每30秒报告',output.getvalue())

    def test_resource_sampler_and_monitor_have_been_removed(self):
        self.assertFalse(hasattr(telemetry, 'ResourceSampler'))
        self.assertFalse(hasattr(telemetry, 'BatchMonitor'))
        self.assertFalse(hasattr(windows_watch, 'telemetry_lines'))


if __name__ == '__main__':
    unittest.main()
