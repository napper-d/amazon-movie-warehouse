"""Persistent worker bounds, checkpoint integrity and stopping, without a website/DB."""
import asyncio
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from scrapy.exceptions import CloseSpider
from scrapy.settings import Settings
from amazon_pages.spiders.product_spider import ProductSpider
from amazon_pages.spiders.session_batch_spider import SessionBatchSpider
from amazon_pages.utils.live_capture import atomic_json
from amazon_pages.utils.state_io import completed_chunk, read_json
from amazon_pages.utils.windows_watch import lines


class PersistentBrowserTests(unittest.TestCase):
    def spider(self, root, targets=205, chunk=50):
        spider = SessionBatchSpider(batch_dir=str(root))
        spider.targets = [f'B{i:09d}' for i in range(targets)]
        spider.settings = Settings({'HW1_PERSISTENT_BROWSER': True,
            'HW1_RESULT_CHUNK_SIZE': chunk, 'HW1_SESSION_BUDGET': 900})
        spider.batch_started = time.monotonic()
        spider.run_id = 'fixed'
        spider.capture = SimpleNamespace(run_dir=root/'capture', robots=None,
            pause_path=root/'pause')
        return spider

    def finish(self, spider, index, outcome='success'):
        spider.asin = spider.targets[index]
        atomic_json(spider.capture.run_dir/'result.json', {
            'attempt_id':index+1, 'outcome':outcome, 'database_committed': True})
        with redirect_stdout(StringIO()):
            return list(spider.advance(schedule=False))

    def test_more_than_200_targets_checkpoint_without_losing_results_or_relaunch(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            spider = self.spider(root)
            with patch.object(spider, '_start_pilot', side_effect=AssertionError('no relaunch')):
                for index in range(205):
                    self.finish(spider, index)
                    self.assertLessEqual(len(spider.results), 50)
            current = read_json(root/'collection.json')
            self.assertEqual((current['archived_chunks'], current['completed_attempts']), (4, 205))
            self.assertEqual(len(current['results']), 5)
            self.assertEqual(len(list((root/'collections').glob('*.json'))), 4)
            value, reason, fault = completed_chunk(root, 0, spider.targets)
            self.assertEqual(reason, 'selected_products_completed')
            self.assertIsNone(fault)
            self.assertEqual([row['asin'] for row in value['results']], spider.targets)
            self.assertEqual(spider.completed_targets, 205)

    def test_publication_failure_after_archive_does_not_duplicate_old_results(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            spider = self.spider(root, targets=3, chunk=2)
            self.finish(spider, 0)
            self.finish(spider, 1)
            original = atomic_json
            def publish(path, value):
                if Path(path) == root/'collection.json':
                    raise PermissionError('fixture')
                original(path, value)
            with patch('amazon_pages.spiders.session_batch_spider.atomic_json', side_effect=publish):
                with self.assertRaises(PermissionError):
                    self.finish(spider, 2)
            value, reason, _ = completed_chunk(root, 0, spider.targets)
            self.assertEqual(len(value['results']), 2)
            self.assertNotEqual(reason, 'selected_products_completed')
            self.assertEqual(read_json(root/'collection.json')['archived_chunks'], 0)

    def test_missing_referenced_archive_fails_instead_of_claiming_success(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            atomic_json(root/'collection.json', {'results':[], 'archived_chunks':1,
                'stop_reason':'selected_products_completed'})
            self.assertEqual(completed_chunk(root, 0, [])[1], 'worker_collection_unreadable')

    def test_restriction_after_checkpoint_stops_without_losing_prior_results(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            spider = self.spider(root, targets=4, chunk=2)
            self.finish(spider, 0)
            self.finish(spider, 1)
            self.finish(spider, 2, 'restricted_access')
            value, reason, _ = completed_chunk(root, 0, spider.targets)
            self.assertEqual(reason, 'review_required:restricted_access')
            self.assertEqual(len(value['results']), 3)
            self.assertEqual(value['unstarted_asins'], [spider.targets[3]])

    def test_watch_counts_all_checkpoints_without_reading_resource_samples(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            worker = root/'output/stage18/fixed/worker_01/chunk_00001'
            atomic_json(worker/'collection.json', {'results':[{}], 'completed_attempts':101})
            snapshot = {'progress':{'active_chunks':[str(worker)],
                'attempts_in_finished_chunks':20, 'selected_products':300},
                'telemetry':{'cpu_percent':99}}
            text = '\n'.join(lines(snapshot, root))
            self.assertIn('已结束尝试：121', text)
            self.assertNotIn('资源采样', text)

    def test_long_lane_requires_coordinator_and_respects_frozen_limit(self):
        async def inherited_start(self):
            if False:
                yield None
        async def start(spider):
            return [request async for request in spider.start()]
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            target_file = root/'asins.txt'
            target_file.write_text('\n'.join(f'B{i:09d}' for i in range(205)))
            (root/'small_batch.lock').write_text('fixed')
            spider = SessionBatchSpider(asins_file=str(target_file), batch_dir=str(root))
            spider.settings = Settings({'HW1_SELENIUM_ENABLED':True, 'HW1_BATCH_ID':'fixed',
                'HW1_PILOT_DIR':str(root), 'HW1_PERSISTENT_BROWSER':True,
                'HW1_NAVIGATION_GATE':str(root/'gate'), 'HW1_WORKER_ID':'worker_01',
                'HW1_SESSION_TARGET_LIMIT':205})
            with patch.object(ProductSpider, 'start', inherited_start):
                self.assertEqual(asyncio.run(start(spider)), [])
                spider.settings.set('HW1_SESSION_TARGET_LIMIT', 204)
                with self.assertRaises(CloseSpider):
                    asyncio.run(start(spider))
                spider.settings.set('HW1_PERSISTENT_BROWSER', False)
                with self.assertRaises(CloseSpider):
                    asyncio.run(start(spider))


if __name__ == '__main__':
    unittest.main()
