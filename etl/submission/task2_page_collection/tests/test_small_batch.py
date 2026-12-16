"""Bounded-batch guard checks; no database or network access."""
import contextlib
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from scrapy.exceptions import CloseSpider
from scrapy.settings import Settings
from scrapy.http import HtmlResponse, Request

from amazon_pages.spiders.product_spider import ProductSpider
from amazon_pages.utils.small_batch import remaining_gap, run_batch, should_continue
from amazon_pages.utils.stage2_db import ROOT
from amazon_pages.utils import detect


@contextlib.contextmanager
def fixture_directory():
    directory = ROOT / "output/stage4/unit_fixtures" / uuid.uuid4().hex
    directory.mkdir(parents=True)
    yield directory  # retain explicitly isolated fixtures for inspection


class SmallBatchTests(unittest.TestCase):
    def test_continue_shopping_validation_gate_is_restricted(self):
        request = Request("https://www.amazon.com/dp/B008OTTU2S/", meta={"asin": "B008OTTU2S"})
        response = HtmlResponse(request.url, request=request, status=200, encoding="utf-8",
            body=b'<html><form action="/errors_page/validateCaptcha"><button>Continue shopping</button></form></html>')
        identity = detect.inspect(response)
        self.assertEqual(identity["outcome"], "restricted_access")
        self.assertEqual(identity["page_kind"], "blocked")
        self.assertFalse(should_continue({"database_committed": True, **identity}))

    def test_only_committed_success_and_actual_notfound_continue(self):
        for outcome in ("success", "page_not_found"):
            self.assertTrue(should_continue({"outcome": outcome, "database_committed": True}))
        for outcome in ("restricted_access", "rate_limited", "identity_mismatch", "timeout", "parse_failed", "page_error"):
            self.assertFalse(should_continue({"outcome": outcome, "database_committed": True}))
        self.assertFalse(should_continue({"outcome": "success", "database_committed": False}))
        self.assertFalse(should_continue({"outcome": "success", "database_committed": True}, pause_exists=True))

    def test_inter_process_gap_never_shortens(self):
        self.assertEqual(remaining_gap(100, 10, current=101), 9)
        self.assertEqual(remaining_gap(100, 10, current=110), 0)
        self.assertEqual(remaining_gap(100, 10, current=120), 0)

    def test_bounds_rejected_before_database_or_files(self):
        for limit, gap, budget in ((0, 10, 900), (21, 10, 900), (10, 1, 900), (10, 10, 0)):
            with self.assertRaises(ValueError):
                run_batch(limit, gap, budget)

    def make_spider(self, root, token=None):
        spider = ProductSpider(asin="B000000000", route="live")
        spider.base_url = "https://www.amazon.com"
        spider.dsn = "test"
        spider.settings = Settings({"HW1_PILOT_DIR": str(root), "HW1_BATCH_ID": token,
            "USER_AGENT": "fixed-test-agent", "RETRY_ENABLED": False, "ROBOTSTXT_OBEY": True,
            "CONCURRENT_REQUESTS": 1, "DOWNLOAD_DELAY": 10})
        return spider

    def test_unrelated_single_cannot_enter_batch(self):
        with fixture_directory() as directory:
            root = Path(directory)
            (root / "small_batch.lock").write_text("owner-token", encoding="utf-8")
            spider = self.make_spider(root)
            with patch("amazon_pages.utils.db.get_pool", side_effect=AssertionError("database_should_not_be_called")):
                with self.assertRaises(CloseSpider) as error:
                    list(spider._start_pilot())
            self.assertEqual(error.exception.reason, "another_small_batch_owns_source")

    def test_matching_child_token_can_reach_single_preflight(self):
        @contextlib.contextmanager
        def connection():
            yield object()
        pool = SimpleNamespace(connection=connection)
        with fixture_directory() as directory:
            root = Path(directory)
            (root / "small_batch.lock").write_text("owner-token", encoding="utf-8")
            spider = self.make_spider(root, "owner-token")
            with patch("amazon_pages.utils.db.get_pool", return_value=pool), \
                 patch("amazon_pages.utils.db.begin_live_pilot", return_value=None) as begin:
                self.assertEqual(list(spider._start_pilot()), [])
                begin.assert_called_once()
            spider.closed("test_finished")
            self.assertFalse((root / "single_live.lock").exists())


if __name__ == "__main__":
    unittest.main()
