"""Local controller guards, without database or website requests."""
import json
import gzip
import time
import unittest
import uuid
from unittest.mock import patch

from scrapy.http import Request
from scrapy.settings import Settings

from amazon_pages.spiders.session_batch_spider import SessionBatchSpider, should_retry, can_defer, can_advance
from amazon_pages.spiders.product_spider import ProductSpider
from amazon_pages.utils.live_capture import PilotCapture, atomic_json
from amazon_pages.utils.session_batch import run, resume_plan, remaining_plan
from amazon_pages.utils.stage2_db import ROOT


class SessionBatchTests(unittest.TestCase):
    def make(self, outcome, committed=True):
        root = ROOT / "output/stage7/local_tests" / uuid.uuid4().hex
        root.mkdir(parents=True)
        spider = SessionBatchSpider(batch_dir=str(root))
        spider.targets = ["B000000001", "B000000002"]
        spider.asin = spider.targets[0]
        spider.run_id = "fixture_" + uuid.uuid4().hex
        spider.capture = PilotCapture(root, spider.run_id, "https://www.amazon.com/dp/" + spider.asin, "fixture")
        spider.capture.closed = True
        spider.capture.attempt_id = 123
        spider.capture.summary(outcome=outcome, database_committed=committed)
        spider.pilot_lock = root / "single_live.lock"
        spider.pilot_lock.write_text(spider.run_id, encoding="utf-8")
        spider.batch_started = time.monotonic()
        spider.settings = Settings({"HW1_SESSION_BUDGET": 900})
        return spider

    def test_only_committed_success_or404_moves_to_next(self):
        for outcome in ("success", "page_not_found"):
            spider = self.make(outcome)
            with patch.object(spider, "_start_pilot", return_value=iter([Request("https://www.amazon.com/dp/B000000002")])):
                self.assertEqual(len(list(spider.advance())), 1)
            self.assertEqual(spider.asin, "B000000002")
            self.assertIsNone(spider.pilot_lock)

    def test_abnormal_result_stops_without_claiming_more(self):
        for outcome in ("restricted_access", "parse_failed", "timeout", "identity_mismatch", "error_dbwrite"):
            spider = self.make(outcome)
            with patch.object(spider, "_start_pilot", side_effect=AssertionError("must_not_claim_next")):
                self.assertEqual(list(spider.advance()), [])
            self.assertEqual(spider.asin, "B000000001")

    def test_uncommitted_response_stops(self):
        spider = self.make("success", committed=False)
        with patch.object(spider, "_start_pilot", side_effect=AssertionError("must_not_claim_next")):
            self.assertEqual(list(spider.advance()), [])

    def test_budget_stops_before_next_claim(self):
        spider = self.make("success")
        spider.batch_started -= 1000
        with patch.object(spider, "_start_pilot", side_effect=AssertionError("must_not_claim_next")):
            self.assertEqual(list(spider.advance()), [])
        progress = json.loads((spider.batch_dir / "collection.json").read_text(encoding="utf-8"))
        self.assertEqual(progress["stop_reason"], "wall_budget_exhausted")

    def test_bounds_before_database(self):
        for count in (0, 201):
            with self.assertRaises(ValueError):
                run(count)

    def test_storage_resume_keeps_failed_target_and_original_remainder(self):
        folder = ROOT / "output/stage13/plan_tests" / uuid.uuid4().hex
        folder.mkdir(parents=True)
        path = folder / "report.json"
        report = {"finished_at": "fixture", "batch_id": "old", "selected_asins": ["B000000001", "B000000002", "B000000003"],
            "unstarted_asins": ["B000000003"], "results": [{"asin": "B000000002", "result": {
                "outcome": "error_storage", "database_committed": True, "attempt_id": 141}}]}
        atomic_json(path, report)
        old, targets, attempt = resume_plan(path, 2)
        self.assertEqual(targets, ["B000000002", "B000000003"])
        self.assertEqual(attempt, 141)
        for invalid in ({**report, "unstarted_asins": ["B000000001"]},
                        {**report, "finished_at": None}):
            atomic_json(path, invalid)
            with self.assertRaises(ValueError):
                resume_plan(path, 2)

    def test_remaining_plan_preserves_only_untouched_suffix(self):
        folder = ROOT / "output/stage16/plan_tests" / uuid.uuid4().hex
        folder.mkdir(parents=True)
        path = folder / "report.json"
        report = {"finished_at": "fixture", "batch_id": "old", "stop_reason": "deferred_page_limit_reached",
            "selected_asins": ["B000000001", "B000000002", "B000000003"],
            "unstarted_asins": ["B000000002", "B000000003"], "results": [{"asin":"B000000001"}]}
        atomic_json(path,report)
        self.assertEqual(remaining_plan(path,2)[1],report["unstarted_asins"])
        for invalid in ({**report,"unstarted_asins":["B000000003","B000000002"]},
                {**report,"unstarted_asins":["B000000001","B000000003"]},
                {**report,"stop_reason":"review_required:restricted_access"}, {**report,"finished_at":None}):
            atomic_json(path,invalid)
            with self.assertRaises(ValueError):
                remaining_plan(path,2)

    def test_remaining_mode_cannot_mix_with_refetch_or_storage_resume(self):
        for kwargs in ({"asin":"B000000001"}, {"reviewed_attempt":1}, {"resume_report":"old.json"}, {"defer_unrecognized":False}):
            options = {"limit":62,"defer_unrecognized":True,"remaining_report":"old.json",**kwargs}
            with self.assertRaises(ValueError):
                run(**options)

    def test_reused_current_robots_is_checked_for_next_target(self):
        spider = self.make("success")
        rules = spider.batch_dir / "current_robots.gz"
        rules.write_bytes(gzip.compress(b"User-agent: *\nDisallow: /dp/B000000002\n"))
        spider.batch_robots = {"storage_path": str(rules), "valid_rules": True}
        request = Request("https://www.amazon.com/dp/B000000002")
        with patch.object(ProductSpider, "_start_pilot", return_value=iter([request])), \
             patch.object(spider, "_finish") as finish:
            self.assertEqual(list(spider._start_pilot()), [])
        self.assertFalse(spider.capture.robots["allowed_for_target"])
        finish.assert_called_once()

    def test_retry_policy_is_finite_and_excludes_restrictions(self):
        for outcome in ("timeout", "network_error"):
            result = {"outcome": outcome, "database_committed": True}
            self.assertTrue(should_retry(result, 0))
            self.assertFalse(should_retry(result, 1, limit=99))
            self.assertFalse(should_retry(result, 0, paused=True))
        for outcome in ("restricted_access", "rate_limited", "parse_failed", "page_not_found", "error_dbwrite", "error_storage"):
            self.assertFalse(should_retry({"outcome": outcome, "database_committed": True}, 0))
        self.assertTrue(should_retry({"outcome": "page_error", "database_committed": True, "exchanges": [{"http_status": 503}]}, 0))
        self.assertFalse(should_retry({"outcome": "restricted_access", "database_committed": True, "exchanges": [{"http_status": 503}]}, 0))

    def test_one_retry_same_target_and_second_failure_stops(self):
        spider = self.make("timeout")
        spider.settings.set("HW1_TRANSIENT_RETRIES", 1)
        with patch.object(spider, "_start_pilot", return_value=iter([Request(spider.capture.target_url)])), \
             patch("amazon_pages.spiders.session_batch_spider.time.sleep") as sleep:
            self.assertEqual(len(list(spider.advance())), 1)
        self.assertEqual(spider.asin, "B000000001")
        self.assertEqual(spider.retry_index, 1)
        self.assertEqual(spider.reviewed_retry_attempt, 123)
        sleep.assert_called_once_with(30.0)
        with patch.object(spider, "_start_pilot", side_effect=AssertionError("must_not_retry_twice")):
            self.assertEqual(list(spider.advance()), [])

    def test_twenty_targets_complete_once_in_frozen_order(self):
        spider = self.make("success")
        spider.targets = [f"B{i:09d}" for i in range(1, 21)]
        spider.asin = spider.targets[0]
        with patch.object(spider, "_start_pilot", side_effect=lambda: iter([
            Request("https://www.amazon.com/dp/" + spider.asin)])) as start:
            for index, asin in enumerate(spider.targets):
                self.assertEqual(spider.asin, asin)
                spider.run_id = "fixture_" + uuid.uuid4().hex
                spider.capture = PilotCapture(spider.batch_dir, spider.run_id,
                    "https://www.amazon.com/dp/" + asin, "fixture")
                spider.capture.summary(outcome="page_not_found" if index == 7 else "success",
                                       database_committed=True)
                self.assertEqual(len(list(spider.advance())), 1 if index < 19 else 0)
        self.assertEqual(start.call_count, 19)
        self.assertEqual([entry["asin"] for entry in spider.results], spider.targets)
        progress = json.loads((spider.batch_dir / "collection.json").read_text(encoding="utf-8"))
        self.assertEqual(progress["stop_reason"], "selected_products_completed")
        self.assertEqual(progress["unstarted_asins"], [])

    def test_retry_success_continues_without_skipping_target(self):
        spider = self.make("timeout")
        spider.settings.set("HW1_TRANSIENT_RETRIES", 1)
        with patch.object(spider, "_start_pilot", side_effect=lambda: iter([
            Request("https://www.amazon.com/dp/" + spider.asin)])), \
             patch("amazon_pages.spiders.session_batch_spider.time.sleep"):
            self.assertEqual(len(list(spider.advance())), 1)
            spider.capture.summary(outcome="success", database_committed=True)
            self.assertEqual(len(list(spider.advance())), 1)
            self.assertEqual(spider.asin, spider.targets[1])
            self.assertEqual(spider.retry_index, 0)
            self.assertEqual(spider.reviewed_retry_attempt, 0)
            self.assertEqual(list(spider.advance()), [])
        self.assertEqual([entry["asin"] for entry in spider.results],
                         [spider.targets[0], spider.targets[0], spider.targets[1]])
        self.assertEqual([entry["retry_index"] for entry in spider.results], [0, 1, 0])
        self.assertEqual(spider.completed_targets, 2)

    def test_exhausted_budget_does_not_start_retry(self):
        spider = self.make("timeout")
        spider.settings.set("HW1_TRANSIENT_RETRIES", 1)
        spider.batch_started -= 1000
        with patch.object(spider, "_start_pilot", side_effect=AssertionError("must_not_retry")), \
             patch("amazon_pages.spiders.session_batch_spider.time.sleep") as sleep:
            self.assertEqual(list(spider.advance()), [])
        sleep.assert_not_called()
        progress = json.loads((spider.batch_dir / "collection.json").read_text(encoding="utf-8"))
        self.assertEqual(progress["stop_reason"], "wall_budget_exhausted")
        self.assertEqual(progress["unstarted_asins"], [spider.targets[1]])

    def deferred_result(self):
        return {"outcome": "parse_failed", "database_committed": True, "attempt_id": 123,
            "evidence_id": 456, "identity": {"reason": "main_product_structure_missing"},
            "exchanges": [{"http_status": 200, "storage_path": "saved_fixture.body.gz",
                           "browser_capture": {"main_document_finished": True}}]}

    def test_defer_requires_complete_registered_unrecognized_page(self):
        result = self.deferred_result()
        self.assertTrue(can_defer(result))
        self.assertFalse(can_advance(result))
        self.assertTrue(can_advance(result, defer_unrecognized=True))
        self.assertFalse(can_advance(result, paused=True, defer_unrecognized=True))
        for key, value in (("database_committed", False), ("evidence_id", None),
                           ("outcome", "restricted_access"), ("outcome", "identity_mismatch"),
                           ("outcome", "error_storage"), ("outcome", "error_dbwrite"),
                           ("identity", {"reason": "conflicting_main_asin"})):
            self.assertFalse(can_defer({**result, key: value}))
        for exchange in ({"http_status": 429}, {"storage_path": None},
                         {"browser_capture": {"main_document_finished": False}}):
            self.assertFalse(can_defer({**result, "exchanges": [{**result["exchanges"][0], **exchange}]}))

    def test_two_hundred_targets_preserve_deferred_failures_and_continue(self):
        spider = self.make("success")
        spider.settings.set("HW1_DEFER_UNRECOGNIZED", True)
        spider.targets = [f"B{i:09d}" for i in range(1, 201)]
        spider.asin = spider.targets[0]
        with patch.object(spider, "_start_pilot", side_effect=lambda: iter([
            Request("https://www.amazon.com/dp/" + spider.asin)])) as start:
            for index, asin in enumerate(spider.targets):
                self.assertEqual(spider.asin, asin)
                result = self.deferred_result() if index in (12, 37) else {
                    "outcome": "success", "database_committed": True}
                atomic_json(spider.capture.run_dir / "result.json", result)
                self.assertEqual(len(list(spider.advance())), 1 if index < 199 else 0)
        self.assertEqual(start.call_count, 199)
        self.assertEqual(len(spider.results), 200)
        self.assertEqual(sum(e["result"]["outcome"] == "parse_failed" for e in spider.results), 2)
        progress = json.loads((spider.batch_dir / "collection.json").read_text(encoding="utf-8"))
        self.assertEqual(progress["deferred_asins"], [spider.targets[12], spider.targets[37]])
        self.assertEqual(progress["unstarted_asins"], [])
        self.assertEqual(progress["stop_reason"], "selected_products_completed")

    def test_fifth_deferred_page_stops_batch(self):
        spider = self.make("parse_failed")
        spider.settings.set("HW1_DEFER_UNRECOGNIZED", True)
        spider.targets = [f"B{i:09d}" for i in range(1, 11)]
        with patch.object(spider, "_start_pilot", side_effect=lambda: iter([
            Request("https://www.amazon.com/dp/" + spider.asin)])) as start:
            for index in range(5):
                spider.asin = spider.targets[index]
                atomic_json(spider.capture.run_dir / "result.json", self.deferred_result())
                self.assertEqual(len(list(spider.advance())), 1 if index < 4 else 0)
        self.assertEqual(start.call_count, 4)
        progress = json.loads((spider.batch_dir / "collection.json").read_text(encoding="utf-8"))
        self.assertEqual(progress["stop_reason"], "deferred_page_limit_reached")
        self.assertEqual(progress["unstarted_asins"], spider.targets[5:])


if __name__ == "__main__":
    result = unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(SessionBatchTests))
    browser = json.loads((ROOT / "output/stage5/browser_acceptance.json").read_text(encoding="utf-8"))
    passed = result.wasSuccessful() and browser["passed"] and browser["tests_run"] >= 11
    atomic_json(ROOT / "output/stage7/local_acceptance.json", {"passed": passed, "controller_tests": result.testsRun,
        "browser_tests": browser["tests_run"], "amazon_requests": 0, "database_writes": 0})
    raise SystemExit(0 if passed else 1)
