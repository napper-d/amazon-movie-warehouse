"""Shared health, bounded recovery and terminal-target regressions; no external IO."""
import json
import multiprocessing as mp
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from scrapy.http import Request
from scrapy.settings import Settings

from amazon_pages.spiders.session_batch_spider import SessionBatchSpider
from amazon_pages.utils.live_capture import PilotCapture, atomic_json
from amazon_pages.utils.long_running import HealthPolicy, transient_result
from amazon_pages.utils.navigation_gate import NavigationGate, SourcePausedError
from amazon_pages.utils.parallel_batch import Config, worker_settings, load_config
from amazon_pages.utils.stage2_db import ROOT


def failed(outcome='network_error', code='ERR_CONNECTION_CLOSED'):
    return {'outcome': outcome, 'queue_status': 'http_error', 'database_committed': True,
            'attempt_id': 1, 'identity': {'reason': 'WebDriverException',
                'failure_diagnostic': {'browser_error_code': code}}, 'exchanges': []}


def record_process(path, worker):
    gate = NavigationGate(path)
    for i in range(3):
        gate.record_target('B00000000'+str(i), i+1, worker, 'transient')


def region_body_timeout():
    value = failed('timeout', None)
    value.update(target_url='https://www.amazon.com/dp/B000000001/', queue_status='timeout_error')
    value['identity'].update(reason='BrowserDocumentTimeout', known_http_status=200,
        known_final_url='https://www.amazon.com/gp/video/servicerestricted',
        failure_diagnostic={'error_type': 'BrowserDocumentTimeout'})
    return value


class LongRunningTests(unittest.TestCase):
    def test_known_checkpoint_final_url_never_retries_capture_timeout(self):
        for path in ('/checkpoint/continue', '/checkpoint/validate'):
            result = failed('timeout', None)
            result['target_url'] = 'https://www.amazon.com/dp/B000000001/'
            result['identity']['known_final_url'] = 'https://www.amazon.com' + path
            result['identity']['known_http_status'] = 200
            self.assertFalse(transient_result(result))

    def test_region_body_timeout_is_narrowly_recoverable_without_reclassification(self):
        value = region_body_timeout()
        before = json.dumps(value, sort_keys=True)
        self.assertTrue(transient_result(value))
        self.assertEqual(json.dumps(value, sort_keys=True), before)
        for field, replacement in (('outcome', 'restricted_access'), ('queue_status', 'service_region_unavailable'),
                                   ('queue_status', 'error_storage'), ('queue_status', 'error_dbwrite'),
                                   ('database_committed', False), ('target_url', '')):
            with self.subTest(field=field, replacement=replacement):
                changed = region_body_timeout()
                changed[field] = replacement
                self.assertFalse(transient_result(changed))
        for field, replacement in (('known_http_status', 403), ('known_http_status', 429),
                                   ('known_http_status', None), ('reason', 'ReadTimeoutError'),
                                   ('failure_diagnostic', {}),
                                   ('known_final_url', 'https://www.amazon.co.jp/gp/video/servicerestricted'),
                                   ('known_final_url', 'https://www.amazon.com:444/gp/video/servicerestricted'),
                                   ('known_final_url', 'http://www.amazon.com/gp/video/servicerestricted'),
                                   ('known_final_url', 'https://www.amazon.com/checkpoint/continue'),
                                   ('known_final_url', 'https://www.amazon.com/ap/signin'),
                                   ('known_final_url', 'https://www.amazon.com/errors/validateCaptcha')):
            with self.subTest(field=field, replacement=replacement):
                changed = region_body_timeout()
                changed['identity'][field] = replacement
                self.assertFalse(transient_result(changed))

    def test_region_body_timeout_retries_once_then_defers_in_both_modes(self):
        for mode in ('serial', 'pipeline'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as folder:
                spider, gate = self.make_spider(folder, region_body_timeout())
                spider.settings.set('HW1_EXECUTION_MODE', mode)
                with patch.object(spider, '_start_pilot', return_value=iter([Request(spider.capture.target_url)])), \
                     patch('amazon_pages.spiders.session_batch_spider.time.sleep'):
                    self.assertEqual(len(list(spider.advance())), 1)
                self.assertEqual(spider.asin, 'B000000001')
                self.assertEqual(spider.retry_index, 1)
                self.assertEqual(gate.health()['terminal_target_counts'], {})
                value = region_body_timeout()
                value['attempt_id'] = 2
                atomic_json(spider.capture.run_dir/'result.json', value)
                with patch.object(spider, '_start_pilot', return_value=iter([Request('https://fixture.invalid/')])):
                    self.assertEqual(len(list(spider.advance())), 1)
                self.assertEqual(spider.asin, 'B000000002')
                self.assertFalse(spider.capture.pause_path.exists())
                self.assertEqual(gate.health()['terminal_target_counts'], {'transient': 1})
                stored = json.loads((spider.batch_dir/'collection.json').read_text('utf-8'))
                self.assertEqual([e['result']['outcome'] for e in stored['results']], ['timeout', 'timeout'])
                self.assertEqual([e['recovery']['action'] for e in stored['results']],
                                 ['retry_same_target', 'defer_target'])
                self.assertTrue(all(e['result'].get('evidence_id') is None for e in stored['results']))

    def test_region_failures_still_enter_shared_cooldown(self):
        with tempfile.TemporaryDirectory() as folder:
            spider, gate = self.make_spider(folder, region_body_timeout())
            gate.configure_long_running({'consecutive_failures': 1, 'cooldown_seconds': [1]})
            spider.retry_index = 1
            with patch.object(spider, '_start_pilot', return_value=iter([Request('https://fixture.invalid/')])):
                self.assertEqual(len(list(spider.advance())), 1)
            self.assertEqual(gate.health()['state'], 'cooling')
            self.assertEqual(gate.health()['cooldowns_used'], 1)
            self.assertIsNone(gate.health()['stopped'])

    def test_scrapy_region_recovery_scenarios_without_network_or_database(self):
        for scenario in ('region_body_timeout', 'region_body_recovered', 'region_checkpoint_timeout'):
            with self.subTest(scenario=scenario), tempfile.TemporaryDirectory() as folder:
                directory = Path(folder)/'run'
                env = os.environ.copy()
                env['PYTHONPATH'] = str(ROOT/'scrapy/amazon_pages')
                env['PYTHONIOENCODING'] = 'utf-8'
                process = subprocess.run([sys.executable, str(ROOT/'tests/fixtures/long_running_engine.py'),
                    scenario, str(directory)], env=env, capture_output=True, text=True, encoding='utf-8',
                    timeout=45, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                self.assertEqual(process.returncode, 0, process.stdout + process.stderr +
                    ((directory/'spider.log').read_text('utf-8') if (directory/'spider.log').exists() else ''))
                result = json.loads((directory/'acceptance.json').read_text('utf-8'))
                self.assertEqual(result['website_requests'], 0)
                self.assertEqual(result['database_connections'], 0)

    def test_known_transport_errors_only_and_http_safety(self):
        self.assertTrue(transient_result(failed()))
        self.assertTrue(transient_result(failed('timeout', None)))
        for code in ('ERR_BLOCKED_BY_CLIENT', 'ERR_CERT_AUTHORITY_INVALID', None):
            self.assertFalse(transient_result(failed(code=code)))
        for status in (401, 403, 407, 429):
            value = failed('timeout')
            value['identity']['known_http_status'] = status
            self.assertFalse(transient_result(value))
        for final_url in ('https://www.amazon.com/ap/signin',
                          'https://www.amazon.com/errors/validateCaptcha',
                          'https://www.amazon.co.jp/dp/B000000001/'):
            value = failed('timeout')
            value['target_url'] = 'https://www.amazon.com/dp/B000000001/'
            value['identity']['known_final_url'] = final_url
            self.assertFalse(transient_result(value))
        for status in (408, 500, 502, 503, 504):
            value = failed('page_error')
            value['exchanges'] = [{'http_status': status}]
            self.assertTrue(transient_result(value))
        for outcome in ('restricted_access', 'rate_limited', 'error_storage', 'error_dbwrite', 'browser_interaction_error'):
            self.assertFalse(transient_result(failed(outcome)))
        for field, value in (('database_committed', False), ('queue_status', 'error_dbwrite')):
            self.assertFalse(transient_result({**failed(), field: value}))

    def test_policy_validation_and_config_propagation(self):
        for values in ({'window': True}, {'window': 2}, {'cooldown_seconds': []},
                       {'cooldown_seconds': [120, 1]}, {'network_failure_ratio': float('nan')},
                       {'cooldown_seconds': [0]}, {'unknown': 1}):
            with self.assertRaises(ValueError):
                Config(long_running=True, long_running_policy=values).validate()
        with self.assertRaises(ValueError):
            Config(long_running='true').validate()
        self.assertTrue(worker_settings(Config(long_running=True), 'test', 'w', Path('.'), Path('g'), Path('p'))['HW1_LONG_RUNNING'])
        for name in ('parallel.overnight.json', 'parallel.overnight.linux.json', 'parallel.server.example.json'):
            self.assertTrue(load_config(ROOT/'scrapy/config'/name).long_running)

    def test_historical_gate_remains_readable_without_schema_mutation(self):
        with tempfile.TemporaryDirectory() as folder:
            gate = NavigationGate.create(Path(folder)/'old.sqlite3', .01, 60)
            with gate.connect() as conn:
                conn.execute('DROP TABLE source_health')
            self.assertFalse(gate.summary()['source_health']['enabled'])
            gate.acquire('worker', 'https://fixture.invalid/')
            with gate.connect() as conn:
                self.assertIsNone(conn.execute("SELECT name FROM sqlite_master WHERE name='source_health'").fetchone())

    def test_streak_ratio_and_review_warmup(self):
        policy = HealthPolicy.load()
        self.assertIsNone(policy.trigger(['review']*19))
        self.assertEqual(policy.trigger(['review', 'normal']*10), 'review_page_ratio')
        self.assertEqual(policy.trigger(['normal', 'transient']*5), 'network_failure_ratio')
        self.assertEqual(policy.trigger(['transient']*5), 'consecutive_network_failures')

    def test_shared_idempotent_counts_and_finite_cooling(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'gate.sqlite3'
            first = NavigationGate.create(path, .01, 10000)
            first.configure_long_running({'consecutive_failures': 2, 'cooldown_seconds': [120, 300, 900]})
            second = NavigationGate(path)
            clock = [100.0]
            with patch('amazon_pages.utils.navigation_gate.time.monotonic', side_effect=lambda: clock[0]):
                for cycle, duration in enumerate((120, 300, 900, None)):
                    for index, gate in enumerate((first, second)):
                        gate.record_target(f'B{cycle:08d}{index}', cycle*2+index, 'w'+str(index), 'transient')
                    state = first.health()
                    if duration is None:
                        self.assertTrue(state['stopped'].startswith('source_health_recovery_exhausted:'))
                        break
                    self.assertEqual(state['cooldown_remaining_seconds'], duration)
                    # Duplicate callbacks and a late in-flight failure cannot multiply cooling.
                    second.record_target(f'B{cycle:08d}1', cycle*2+1, 'w2', 'transient')
                    clock[0] += 1
                    second.record_target(f'L{cycle:09d}', 100+cycle, 'w2', 'transient')
                    self.assertEqual(first.health()['cooldowns_used'], cycle+1)
                    clock[0] += duration
                self.assertEqual(len(first.health()['cooldown_events']), 3)
                with self.assertRaises(SourcePausedError):
                    second.acquire('w2', 'https://fixture.invalid/')

    def test_cooling_blocks_all_workers_and_stop_file_interrupts(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'gate.sqlite3'
            stop = Path(folder)/'STOP'
            gate = NavigationGate.create(path, .01, 1000)
            gate.configure_long_running({'consecutive_failures': 1}, stop)
            gate.record_target('A', 1, 'w1', 'transient')
            with patch('amazon_pages.utils.navigation_gate.time.sleep', side_effect=lambda _: stop.touch()):
                with self.assertRaisesRegex(SourcePausedError, 'operator_stop_file'):
                    NavigationGate(path).acquire('w2', 'https://fixture.invalid/')
            self.assertEqual(gate.summary()['admissions'], [])

    def test_cooling_respects_deadline_and_manual_pause(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'gate.sqlite3'
            gate = NavigationGate.create(path, .01, 100)
            gate.configure_long_running({'consecutive_failures': 1})
            gate.record_target('A', 1, 'w1', 'transient')
            with gate.connect() as conn:
                conn.execute('UPDATE control SET deadline=0')
            with self.assertRaisesRegex(SourcePausedError, 'batch_deadline'):
                gate.acquire('w2', 'https://fixture.invalid/')
            pause = Path(folder)/'source_pause.json'
            pause.write_text('{}')
            with self.assertRaisesRegex(SourcePausedError, 'shared_source_pause'):
                gate.acquire('w2', 'https://fixture.invalid/', pause)

    def test_admission_resumes_after_cooling_with_original_spacing(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'gate.sqlite3'
            gate = NavigationGate.create(path, 1, 1000)
            gate.configure_long_running({'consecutive_failures': 1, 'cooldown_seconds': [1]})
            clock = [time.monotonic()]
            with patch('amazon_pages.utils.navigation_gate.time.monotonic', side_effect=lambda: clock[0]), \
                 patch('amazon_pages.utils.navigation_gate.time.sleep', side_effect=lambda seconds: clock.__setitem__(0, clock[0]+max(.01, seconds))):
                gate.record_target('A', 1, 'w1', 'transient')
                before = clock[0]
                gate.acquire('w2', 'https://fixture.invalid/')
                self.assertGreaterEqual(clock[0]-before, 1)
                gate.acquire('w1', 'https://fixture.invalid/')
                self.assertTrue(gate.summary()['spacing_passed'])

    def test_two_processes_register_same_targets_once(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'gate.sqlite3'
            gate = NavigationGate.create(path, .01, 60)
            gate.configure_long_running({'consecutive_failures': 3})
            context = mp.get_context('spawn')
            children = [context.Process(target=record_process, args=(str(path), str(i))) for i in range(2)]
            for child in children:
                child.start()
            for child in children:
                child.join(30)
                if child.is_alive():
                    child.terminate()
                    child.join(10)
                self.assertEqual(child.exitcode, 0)
            self.assertEqual(gate.health()['terminal_target_counts'], {'transient': 3})
            self.assertEqual(gate.health()['cooldowns_used'], 1)

    def make_spider(self, folder, value):
        root = Path(folder)
        gate = NavigationGate.create(root/'gate.sqlite3', .01, 60)
        gate.configure_long_running({})
        spider = SessionBatchSpider(batch_dir=str(root))
        spider.targets = ['B000000001', 'B000000002']
        spider.asin, spider.run_id, spider.batch_started = spider.targets[0], 'fixed', time.monotonic()
        spider.capture = PilotCapture(root, 'capture', 'https://www.amazon.com/dp/'+spider.asin, 'fixed')
        spider.capture.closed = True
        spider.settings = Settings({'HW1_LONG_RUNNING': True, 'HW1_TRANSIENT_RETRIES': 1,
            'HW1_NAVIGATION_GATE': str(root/'gate.sqlite3'), 'HW1_SESSION_BUDGET': 60,
            'HW1_DEFER_UNRECOGNIZED': True, 'HW1_DEFERRED_PAGE_LIMIT': 1})
        atomic_json(spider.capture.run_dir/'result.json', value)
        return spider, gate

    def test_one_retry_then_skip_preserves_failure_and_counts_once(self):
        with tempfile.TemporaryDirectory() as folder:
            value = failed()
            spider, gate = self.make_spider(folder, value)
            with patch.object(spider, '_start_pilot', return_value=iter([Request('https://fixture.invalid/')])), \
                 patch('amazon_pages.spiders.session_batch_spider.time.sleep'):
                self.assertEqual(len(list(spider.advance())), 1)
            self.assertEqual(gate.health()['terminal_target_counts'], {})
            self.assertEqual(spider.retry_index, 1)
            with patch.object(spider, '_start_pilot', return_value=iter([Request('https://fixture.invalid/')])):
                self.assertEqual(len(list(spider.advance())), 1)
            self.assertEqual(spider.asin, 'B000000002')
            self.assertEqual(gate.health()['terminal_target_counts'], {'transient': 1})
            self.assertFalse(spider.capture.pause_path.exists())
            stored = json.loads((spider.batch_dir/'collection.json').read_text())
            self.assertEqual([r['result']['outcome'] for r in stored['results']], ['network_error']*2)

    def test_unknown_failure_restriction_or_uncommitted_still_stops(self):
        for value in (failed(code=None), failed('restricted_access'), failed('rate_limited'),
                      failed('error_storage'), failed('error_dbwrite'), {**failed(), 'database_committed': False}):
            with self.subTest(value=value), tempfile.TemporaryDirectory() as folder:
                spider, gate = self.make_spider(folder, value)
                with patch.object(spider, '_start_pilot', side_effect=AssertionError('must not request next')):
                    self.assertEqual(list(spider.advance()), [])
                self.assertTrue(spider.capture.pause_path.exists())
                self.assertIsNotNone(gate.health()['stopped'])

    def test_safe_saved_unknown_page_does_not_hit_old_absolute_cap(self):
        value = {'attempt_id': 1, 'outcome': 'parse_failed', 'database_committed': True, 'evidence_id': 1,
                 'identity': {'reason': 'main_product_structure_missing'}, 'exchanges': [{
                     'http_status': 200, 'storage_path': 'fixed.gz', 'body_sha256': 'fixed',
                     'browser_capture': {'main_document_finished': True}}]}
        with tempfile.TemporaryDirectory() as folder:
            spider, gate = self.make_spider(folder, value)
            with patch.object(spider, '_start_pilot', return_value=iter([Request('https://fixture.invalid/')])):
                self.assertEqual(len(list(spider.advance())), 1)
            self.assertEqual(gate.health()['terminal_target_counts'], {'review': 1})
            self.assertFalse(spider.capture.pause_path.exists())


if __name__ == '__main__':
    unittest.main()
