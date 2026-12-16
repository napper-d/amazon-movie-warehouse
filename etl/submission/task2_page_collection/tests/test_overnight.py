"""Unattended orchestration against temporary files and fake workers/DB only."""
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from amazon_pages.utils import overnight, parallel_batch as parallel


class FakeCursor:
    def __init__(self, row, rows=None):
        self.row = row
        self.rows = rows or []

    def fetchone(self):
        return self.row

    def fetchall(self):
        return self.rows

    def __iter__(self):
        return iter(())


class FakeConnection:
    def __init__(self, attempted=None):
        self.attempted = attempted if attempted is not None else []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def close(self):
        pass

    def execute(self, query, params=None):
        text = str(query)
        if "SELECT pg_try_advisory_lock" in text:
            row = (True,)
        elif "SELECT (SELECT count(*) FROM crawl.crawl_queue)" in text:
            row = (1000, len(self.attempted), len(self.attempted), 0)
        elif 'SELECT a.attempt_id,a.product_id,a.outcome' in text:
            return FakeCursor(None,[(i,asin,'success',200,{'product_request_dispatched':True})
                for i,asin in enumerate(self.attempted,1)])
        else:
            row = (0,)
        return FakeCursor(row)


class OvernightTests(unittest.TestCase):
    def test_duration_and_explicit_local_deadline(self):
        now = datetime(2026, 10, 24, 2, tzinfo=timezone.utc)
        self.assertEqual(overnight.planned_budget(6, now=now)[0], 21600)
        self.assertEqual(overnight.planned_budget(6, "2026-10-24T08:00", now)[0], 21600)
        self.assertEqual(overnight.planned_budget(6, "2026-10-24T05:00+01:00", now)[0], 7200)
        for hours in (0, -1, 25, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                overnight.planned_budget(hours, now=now)
        with self.assertRaises(ValueError):
            overnight.planned_budget(6, "2026-10-24T01:00", now)

    def test_night_template_and_no_automatic_pause_bypass(self):
        config, _ = overnight.build_config(overnight.ROOT / "scrapy/config/parallel.overnight.json", 6, None, None, None)
        self.assertEqual((config.workers, config.chunk_size, config.global_interval), (8, 50, 1))
        self.assertTrue(config.amazoncaptcha)
        self.assertTrue(config.continue_automatic_click)
        self.assertEqual(config.manual_wait_seconds, 300)
        self.assertEqual(config.amazoncaptcha_max_operations_per_worker, 50)
        self.assertEqual((config.limit, config.budget, config.min_free_gb), (10000, 21600, 10))
        self.assertTrue(config.images and config.defer_japan_redirect)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "bad.json"
            for values in ({"reviewed_pause_sha256": "a" * 64},
                           {"asins_file": "old.txt"}, {"observation_seconds": 10}):
                path.write_text(json.dumps(values))
                with self.assertRaises(ValueError):
                    overnight.build_config(path, 6, None, None, None)

    def test_operator_stop_and_disk_threshold(self):
        with tempfile.TemporaryDirectory() as folder:
            stop = Path(folder) / "STOP"
            config = parallel.Config(stop_file=str(stop), min_free_gb=10)
            with patch.object(parallel.shutil, "disk_usage", return_value=SimpleNamespace(free=11 * 1024 ** 3)):
                self.assertIsNone(parallel.operator_stop_reason(config))
            with patch.object(parallel.shutil, "disk_usage", return_value=SimpleNamespace(free=9 * 1024 ** 3)):
                self.assertEqual(parallel.operator_stop_reason(config), "disk_space_reserve_reached")
            stop.touch()
            self.assertEqual(parallel.operator_stop_reason(config), "operator_stop_file")
        for options in ({"stop_file": True}, {"min_free_gb": -1}, {"min_free_gb": float("nan")}):
            with self.assertRaises(ValueError):
                parallel.Config(**options).validate()

    def test_preflight_preserves_restriction_and_stale_lock(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(overnight.settings, "HW1_PILOT_DIR", folder), \
             patch.object(overnight, "connect") as connect:
            pause = Path(folder) / "source_pause.json"
            original = '{"reason":"restricted_or_login_response"}'
            pause.write_text(original)
            with self.assertRaisesRegex(ValueError, "restricted_source"):
                overnight.preflight(parallel.Config())
            self.assertEqual(pause.read_text(), original)
            connect.assert_not_called()
            pause.write_text('{"reason":"bounded_parallel_batch_finished_requires_review"}')
            Path(folder, "small_batch.lock").touch()
            with self.assertRaisesRegex(ValueError, "collector_lock"):
                overnight.preflight(parallel.Config())
            connect.assert_not_called()

    def run_fake(self, folder, stop_after_launch=False, disk_stop=False):
        root = Path(folder)
        live = root / "live"
        launched = []
        stop = root / "STOP"
        targets = [f"B{i:09d}" for i in range(300)]

        def worker(command, **kwargs):
            chunk = Path(next(value.split("=", 1)[1] for value in command if value.startswith("batch_dir=")))
            asins = (chunk / "asins.txt").read_text().splitlines()
            launched.extend(asins)
            (chunk / "collection.json").write_text(json.dumps({"results": [{'asin':asin} for asin in asins],
                "stop_reason": "selected_products_completed"}))
            if stop_after_launch:
                stop.touch()
            return SimpleNamespace(pid=100 + len(launched), returncode=0, poll=lambda: 0)

        config = parallel.Config(limit=300, chunk_size=50, stop_file=str(stop))
        with patch.object(parallel, "ROOT", root), patch.object(parallel.settings, "HW1_PILOT_DIR", str(live)), \
             patch.object(parallel, "connect", side_effect=lambda **kwargs: FakeConnection(launched)), \
             patch.object(parallel, "selected_targets", return_value=targets), \
             patch.object(parallel, "reconcile_running", return_value=[]), \
             patch.object(parallel.subprocess, "Popen", side_effect=worker):
            if disk_stop:
                with patch.object(parallel, "operator_stop_reason", side_effect=[None, "disk_space_reserve_reached"]):
                    code = parallel.run(config)
            else:
                code = parallel.run(config)
        latest = json.loads((root / "output/stage18/latest.json").read_text(encoding="utf-8"))
        report = json.loads(Path(latest["report"]).read_text(encoding="utf-8"))
        status = json.loads(Path(latest["report"]).with_name("status.json").read_text(encoding="utf-8"))
        self.assertTrue(status["cleanup_ok"], report.get("cleanup_error_details"))
        self.assertEqual(status["state"], "finished")
        self.assertFalse((live / "small_batch.lock").exists())
        return code, report, launched

    def test_one_coordinator_keeps_two_workers_for_the_entire_run(self):
        with tempfile.TemporaryDirectory() as folder:
            code, report, launched = self.run_fake(folder)
            self.assertEqual(code, 0)
            self.assertEqual(len(report["chunks"]), 2)
            self.assertEqual(len(launched), 300)
            self.assertEqual(len(set(launched)), 300)
            self.assertEqual(report["completed_attempts"], 300)
            self.assertTrue(report["navigation_gate"]["spacing_passed"])
            self.assertNotIn('telemetry', report)
            self.assertFalse(list(Path(folder).rglob('resources.jsonl')))

    def test_stop_file_finishes_owned_children_then_stops_new_chunks(self):
        with tempfile.TemporaryDirectory() as folder:
            code, report, launched = self.run_fake(folder, stop_after_launch=True)
            self.assertEqual(code, 1)
            self.assertEqual(report["stop_reason"], "operator_stop_file")
            self.assertEqual(len(launched), 150)
            self.assertEqual(len(report["chunks"]), 1)

    def test_runtime_disk_reserve_stops_before_new_workers(self):
        with tempfile.TemporaryDirectory() as folder:
            code, report, launched = self.run_fake(folder, disk_stop=True)
            self.assertEqual(code, 1)
            self.assertEqual(report["stop_reason"], "disk_space_reserve_reached")
            self.assertEqual(launched, [])

    def test_wrapper_records_restriction_once_without_restart(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(overnight, "ROOT", Path(folder)):
            report = Path(folder) / "report.json"
            report.write_text(json.dumps({"stop_reason": "restricted_or_login_response", "selected_products": 10000,
                "acquired_products": 1, "outcome_counts": {"restricted": 1},
                "attempt_summary": [{"asin": "B000000001", "dispatched": True},
                                    {"asin": "B000000002", "dispatched": False}]}))
            with patch.object(overnight, "preflight", return_value={"running": 0}), \
                 patch.object(overnight, "read_latest", side_effect=[{}, {"batch_id": "fake", "report": str(report)}]), \
                 patch.object(overnight, "run", return_value=1) as run:
                self.assertEqual(overnight.execute(parallel.Config(), "2099-01-01T00:00:00+08:00"), 1)
                run.assert_called_once()
            result = json.loads(Path(folder, "output/overnight/latest.json").read_text(encoding="utf-8"))
            self.assertEqual(result["stop_reason"], "restricted_or_login_response")
            self.assertEqual((result["requested_products"], result["unrequested_products"]), (1, 9999))

    def test_wrapper_failed_preflight_never_starts_or_attaches_old_batch(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(overnight, "ROOT", Path(folder)), \
             patch.object(overnight, "preflight", side_effect=ValueError("restricted_source_requires_manual_review")), \
             patch.object(overnight, "run") as run:
            self.assertEqual(overnight.execute(parallel.Config(), "fixture_end"), 1)
            run.assert_not_called()
            result = json.loads(next(Path(folder, "output/overnight").glob("*/summary.json")).read_text(encoding="utf-8"))
            self.assertEqual(result["state"], "failed")
            self.assertNotIn("report", result)
            self.assertFalse(Path(folder, "output/overnight/latest.json").exists())

    def test_database_outage_summary_does_not_invent_zero_acquisitions(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(overnight, 'ROOT', Path(folder)):
            report = Path(folder) / 'report.json'
            report.write_text(json.dumps({'stop_reason': 'coordinator_failure', 'selected_products': 10000,
                'acquired_products': None, 'outcome_counts': None, 'cleanup_error_type': 'ConnectionTimeout'}))
            with patch.object(overnight, 'preflight', return_value={'running': 0}), \
                 patch.object(overnight, 'read_latest', side_effect=[{}, {'batch_id': 'fake', 'report': str(report)}]), \
                 patch.object(overnight, 'run', return_value=1):
                overnight.execute(parallel.Config(), '2099-01-01T00:00:00+08:00')
            result = json.loads(Path(folder, 'output/overnight/latest.json').read_text(encoding='utf-8'))
            self.assertIsNone(result['requested_products'])
            self.assertIsNone(result['unrequested_products'])
            self.assertIsNone(result['acquired_products'])
            self.assertFalse(result['cleanup_ok'])
            self.assertFalse(result['database_summary_available'])

    def test_coordinator_database_failure_retains_lock_and_unknown_totals(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(parallel, 'ROOT', Path(folder)), \
             patch.object(parallel.settings, 'HW1_PILOT_DIR', str(Path(folder) / 'live')), \
             patch.object(parallel, 'connect', side_effect=ConnectionError('PRIVATE')):
            self.assertEqual(parallel.run(parallel.Config(limit=1)), 1)
            report = json.loads(next(Path(folder, 'output/stage18').glob('parallel_*/report.json')).read_text(encoding='utf-8'))
            self.assertIsNone(report['outcome_counts'])
            self.assertIsNone(report['acquired_products'])
            self.assertFalse(report['database_summary_available'])
            self.assertEqual(report['cleanup_error_type'], 'ConnectionError')
            self.assertTrue(Path(folder, 'live/small_batch.lock').exists())


if __name__ == "__main__":
    unittest.main()
