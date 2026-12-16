"""Recovery orchestration in isolated files; no DB, Chrome or website requests."""
from contextlib import nullcontext, redirect_stdout
from io import StringIO
import hashlib
import json
from pathlib import Path
import tempfile
from unittest.mock import patch
import unittest

from amazon_pages import settings
from amazon_pages.utils import parallel_batch, source_review as review


def product_report(outcome='success'):
    return {'batch_id': 'parallel_fixture', 'selected_products': 1,
        'stop_reason': 'selected_products_completed', 'database_summary_available': True,
        'outcome_counts': {outcome: 1}, 'attempt_summary': [{'attempt_id': 1, 'asin': 'B000000001',
            'outcome': outcome, 'http_status': 200, 'dispatched': True}],
        'evidence': [{'product_id': 'B000000001', 'attempt_id': 1, 'http_status': 200,
            'storage_path': 'fixture.body.gz', 'content_sha256': 'a'*64}]}


class SourceReviewTests(unittest.TestCase):
    def exercise(self, root, outcome='success', new_restriction=False):
        live = root / 'live'
        live.mkdir()
        original = b'{"origin":"www.amazon.com","reason":"restricted_or_login_response"}'
        pause = live / 'source_pause.json'
        pause.write_bytes(original)
        config = root / 'config.json'
        config.write_text('{"workers":8,"limit":10000,"headless":true,"manual_wait_seconds":0}')
        folder = root / 'review'
        folder.mkdir()
        seen = []
        def run(config, *, report_out):
            seen.append(config)
            report_out.update(product_report(outcome))
            marker = {'origin': 'www.amazon.com', 'batch_id': 'parallel_fixture', 'reason':
                'restricted_or_login_response' if new_restriction else 'bounded_parallel_batch_finished_requires_review'}
            pause.write_text(json.dumps(marker))
            return 1 if new_restriction else 0
        with patch.object(settings, 'HW1_PILOT_DIR', str(live)), patch.object(review.runtime, 'ROOT', root), \
             patch.object(parallel_batch, 'run', side_effect=run) as runner, redirect_stdout(StringIO()):
            code = review.review(config, folder)
        self.assertEqual(runner.call_count, 1)
        self.assertEqual((seen[0].workers, seen[0].limit, seen[0].chunk_size), (1, 1, 1))
        self.assertFalse(seen[0].headless)
        self.assertTrue(seen[0].continue_automatic_click)
        self.assertEqual(seen[0].manual_wait_seconds, 300)
        self.assertEqual(seen[0].reviewed_pause_sha256, hashlib.sha256(original).hexdigest())
        self.assertEqual((folder/'previous_source_pause.json').read_bytes(), original)
        return code, json.loads(pause.read_text(encoding='utf-8')), json.loads((folder/'result.json').read_text(encoding='utf-8'))

    def test_success_only_reports_ready_never_starts_bulk(self):
        with tempfile.TemporaryDirectory() as folder:
            code, pause, result = self.exercise(Path(folder))
            self.assertEqual(code, 0)
            self.assertTrue(result['can_start_bulk'])
            self.assertFalse(result['automatic_bulk_resume'])
            self.assertEqual(pause['reason'], 'bounded_parallel_batch_finished_requires_review')

    def test_404_mismatch_and_parse_failure_remain_blocked(self):
        for outcome in ('identity_mismatch', 'page_not_found', 'parse_failed'):
            with self.subTest(outcome=outcome), tempfile.TemporaryDirectory() as folder:
                code, pause, result = self.exercise(Path(folder), outcome)
                self.assertEqual(code, 2)
                self.assertFalse(result['can_start_bulk'])
                self.assertEqual(pause['reason'], 'source_review_not_successful')

    def test_new_restriction_not_overwritten(self):
        with tempfile.TemporaryDirectory() as folder:
            code, pause, result = self.exercise(Path(folder), 'restricted_access', True)
            self.assertEqual(code, 2)
            self.assertEqual(pause['reason'], 'restricted_or_login_response')

    def test_success_requires_status_evidence_and_clean_completion(self):
        for mutate in (lambda r: r.update(cleanup_error_type='OSError'),
                       lambda r: r.update(evidence=[]),
                       lambda r: r['attempt_summary'][0].update(http_status=202),
                       lambda r: r.update(database_summary_available=False)):
            r = product_report()
            mutate(r)
            self.assertFalse(review.successful(r, 0))

    def test_active_task_rejected_before_database_start(self):
        with patch.object(review.runtime, 'load_config'), patch.object(review.runtime, 'validate_files'), \
             patch.object(review.runtime, 'task_api', return_value={'state': 'Running'}), \
             patch.object(review.runtime, 'start_database') as database:
            with self.assertRaisesRegex(review.ReviewFailure, 'collector_already_running'):
                review.prepare(Path('fixture'))
            database.assert_not_called()

    def test_missing_pause_or_existing_lock_does_not_launch(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with patch.object(settings, 'HW1_PILOT_DIR', str(root)), patch.object(parallel_batch, 'run') as run:
                with self.assertRaisesRegex(review.ReviewFailure, 'no_source_pause'):
                    review.review(root/'config.json', root)
                (root/'small_batch.lock').touch()
                with self.assertRaisesRegex(review.ReviewFailure, 'collector_lock_exists'):
                    review.review(root/'config.json', root)
                run.assert_not_called()

    def test_failed_preparation_is_recorded_without_probe(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(review.runtime, 'ROOT', Path(folder)), \
             patch.object(review.runtime, 'controller_lock', return_value=nullcontext()), \
             patch.object(review, 'prepare', side_effect=review.ReviewFailure('collector_already_running')), \
             patch.object(review, 'review') as probe, redirect_stdout(StringIO()):
            self.assertEqual(review.main([]), 1)
            probe.assert_not_called()
            latest = json.loads((Path(folder)/'output/source_review/latest.json').read_text(encoding='utf-8'))
            self.assertFalse(latest['can_start_bulk'])
