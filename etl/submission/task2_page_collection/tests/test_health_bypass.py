"""Temporary Windows mode skips target health writes and transient retries."""
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from scrapy.http import Request
from scrapy.settings import Settings

from amazon_pages.utils.navigation_gate import NavigationGate, SourcePausedError
from amazon_pages.utils.parallel_batch import load_config, Config, worker_settings, worker_cli_settings
from amazon_pages.utils.stage2_db import ROOT
import test_long_running as fixtures


class HealthBypassTests(unittest.TestCase):
    def setup_spider(self, folder, value):
        spider, gate = fixtures.LongRunningTests().make_spider(folder, value)
        spider.settings.setdict({'HW1_SOURCE_HEALTH_ENABLED': False, 'HW1_TRANSIENT_RETRIES': 0})
        gate.configure_long_running({}, enabled=False)
        return spider, gate

    def test_windows_config_disables_statistics_and_retries_through_worker_cli(self):
        config = load_config(ROOT/'scrapy/config/parallel.overnight.json')
        self.assertTrue(config.long_running)
        self.assertFalse(config.source_health_enabled)
        self.assertEqual(config.transient_retries, 0)
        values = worker_settings(config, 'fixture', 'w', Path('.'), Path('gate'), Path('pause'))
        arguments = worker_cli_settings(values)
        encoded = {arguments[i+1].split('=', 1)[0]: arguments[i+1].split('=', 1)[1]
                   for i in range(0, len(arguments), 2)}
        parsed = Settings(encoded)
        self.assertFalse(parsed.getbool('HW1_SOURCE_HEALTH_ENABLED'))
        self.assertEqual(parsed.getint('HW1_TRANSIENT_RETRIES'), 0)
        with self.assertRaises(ValueError):
            Config(source_health_enabled='false').validate()

    def test_success_and_failed_targets_advance_without_health_sql_or_retry(self):
        values = [fixtures.failed(), fixtures.failed('timeout', None),
                  {'outcome': 'success', 'database_committed': True, 'attempt_id': 1},
                  {'outcome': 'page_not_found', 'database_committed': True, 'attempt_id': 1}]
        for mode in ('serial', 'pipeline'):
            for value in values:
                with self.subTest(mode=mode, outcome=value['outcome']), tempfile.TemporaryDirectory() as folder:
                    spider, gate = self.setup_spider(folder, value)
                    spider.settings.set('HW1_EXECUTION_MODE', mode)
                    with patch.object(NavigationGate, 'record_target', side_effect=sqlite3.OperationalError('database is locked')) as record, \
                         patch.object(spider, '_start_pilot', return_value=iter([Request('https://fixture.invalid/')])), \
                         patch('amazon_pages.spiders.session_batch_spider.time.sleep') as sleep:
                        self.assertEqual(len(list(spider.advance())), 1)
                    record.assert_not_called()
                    sleep.assert_not_called()
                    self.assertEqual(spider.asin, 'B000000002')
                    self.assertEqual(spider.retry_index, 0)
                    self.assertEqual(spider.completed_targets, 1)
                    self.assertEqual(gate.health()['terminal_target_counts'], {})
                    self.assertFalse(spider.capture.pause_path.exists())
                    self.assertFalse((Path(folder)/'source_health.json').exists())
                    saved = json.loads((Path(folder)/'collection.json').read_text('utf-8'))
                    self.assertFalse(saved['source_health_enabled'])
                    self.assertEqual(saved['results'][0]['result'], value)

    def test_restrictions_and_write_failures_still_stop(self):
        for value in (fixtures.failed('restricted_access'), fixtures.failed('rate_limited'),
                      fixtures.failed('error_storage'), fixtures.failed('error_dbwrite'),
                      {**fixtures.failed(), 'database_committed': False}):
            with self.subTest(outcome=value['outcome']), tempfile.TemporaryDirectory() as folder:
                spider, gate = self.setup_spider(folder, value)
                with patch.object(NavigationGate, 'record_target', side_effect=AssertionError('health must be disabled')), \
                     patch.object(spider, '_start_pilot', side_effect=AssertionError('must not advance')):
                    self.assertEqual(list(spider.advance()), [])
                self.assertTrue(spider.capture.pause_path.exists())
                self.assertIsNotNone(gate.health()['stopped'])

    def test_disabled_health_preserves_global_spacing_and_stop_file(self):
        with tempfile.TemporaryDirectory() as folder:
            gate = NavigationGate.create(Path(folder)/'gate.sqlite3', .02, 30)
            stop = Path(folder)/'STOP'
            gate.configure_long_running({}, stop, enabled=False)
            gate.acquire('first', 'https://fixture.invalid/1')
            gate.acquire('second', 'https://fixture.invalid/2')
            self.assertTrue(gate.summary()['spacing_passed'])
            self.assertFalse(gate.health()['enabled'])
            stop.touch()
            with self.assertRaisesRegex(SourcePausedError, 'operator_stop_file'):
                gate.acquire('first', 'https://fixture.invalid/3')

    def test_real_scrapy_engine_keeps_failures_and_completes_despite_broken_health_writer(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)/'run'
            process = subprocess.run([sys.executable, str(ROOT/'tests/fixtures/long_running_engine.py'),
                'health_bypass', str(directory)], env=os.environ.copy(), capture_output=True,
                text=True, encoding='utf-8', timeout=45,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
            result = json.loads((directory/'acceptance.json').read_text('utf-8'))
            self.assertEqual(result['website_requests'], 0)
            self.assertEqual(result['database_connections'], 0)
            self.assertEqual(result['outcomes'], ['network_error']*2 + ['success']*6)


if __name__ == '__main__':
    unittest.main()
