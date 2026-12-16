"""Item 处理管线：验证 → 内容去重 → 原始证据落盘 → 证据入库 → 队列状态落地。

顺序与职责见 task2_page_collection/Scrapy采集器搭建规划.md 第 5 节。
失败路径（404/超时/robots/验证页）不产生 Item，在 spider 的 on_error / parse_page
内完成 crawl_attempts 关账和 crawl_queue 状态更新。

注：Scrapy 2.19 起 pipeline 的 spider 参数已弃用，这里统一改用 from_crawler()
获取 crawler（含 settings / logger）。
"""

from __future__ import annotations

import gzip
import logging
from pathlib import Path

from scrapy.exceptions import DropItem

from amazon_pages.utils import db

logger = logging.getLogger(__name__)


class ValidPagePipeline:
    """100：只放行确认过的产品页面（HTTP 200 验证页/错误页已在 spider 拦下）。"""

    def process_item(self, item):
        if item.get("page_kind") != "product":
            raise DropItem(
                f"非产品页面 asin={item['product_id']} kind={item.get('page_kind')}"
            )
        return item


class DedupPipeline:
    """200：内容 sha256 撞库即跳过（spider 端已有同款短路，这里是兜底）。"""

    @classmethod
    def from_crawler(cls, crawler):
        self = cls()
        self.dsn = db.build_dsn(crawler.settings)
        return self

    def process_item(self, item):
        if db.evidence_exists(self.dsn, item["body_sha256"]):
            logger.info("asin=%s pipeline dedup 命中，跳过入库", item["product_id"])
            raise DropItem(f"dedup hit asin={item['product_id']}")
        return item


class RawSavePipeline:
    """300：响应体 gzip 落盘。路径：pages/raw/<年份>/<日期>/<asin>.html.gz"""

    @classmethod
    def from_crawler(cls, crawler):
        self = cls()
        self.pages_root = Path(crawler.settings["HW1_PAGES_DIR"])
        self.pages_root.mkdir(parents=True, exist_ok=True)
        return self

    def process_item(self, item):
        fetched_at = item["fetched_at"]
        out_dir = self.pages_root / f"{fetched_at:%Y}" / f"{fetched_at:%Y%m%d}"
        out_dir.mkdir(parents=True, exist_ok=True)

        asin = item["product_id"]
        path = out_dir / f"{asin}.html.gz"
        if path.exists():  # 同一天重复抓到（理论上被 dedup 拦下）：追加 attempt_id 保证据
            path = out_dir / f"{asin}_{item['attempt_id']}.html.gz"
        path.write_bytes(gzip.compress(bytes(item.pop("body"))))

        item["storage_path"] = str(path)
        item["content_bytes"] = path.stat().st_size
        item["content_type"] = "text/html"
        return item


class PageEvidencePipeline:
    """400：证据指针入库 + 成功尝试关账（crawl_attempts.finished_at / outcome）。"""

    @classmethod
    def from_crawler(cls, crawler):
        self = cls()
        self.dsn = db.build_dsn(crawler.settings)
        return self

    def process_item(self, item):
        evidence_id = db.insert_evidence(
            self.dsn,
            product_id=item["product_id"],
            attempt_id=item["attempt_id"],
            url=item["url"],
            final_url=item["final_url"],
            fetched_at=item["fetched_at"],
            content_sha256=item["body_sha256"],
            storage_path=item["storage_path"],
            content_bytes=item.get("content_bytes"),
            http_status=item.get("http_status"),
            content_type=item.get("content_type"),
            snapshot_date=item.get("snapshot_date"),
            fetched_by=item.get("fetched_by", "live"),
        )
        item["evidence_id"] = evidence_id
        db.close_attempt(
            self.dsn,
            item["attempt_id"],
            http_status=item.get("http_status"),
            outcome="success",
            final_url=item["final_url"],
            finished_at=item["fetched_at"],
            error_message=None,
        )
        return item


class CrawlStatusPipeline:
    """500：队列标记 success（attempt_count 已在 finish_queue 内 +1）。"""

    @classmethod
    def from_crawler(cls, crawler):
        self = cls()
        self.dsn = db.build_dsn(crawler.settings)
        return self

    def process_item(self, item):
        db.finish_queue(
            self.dsn,
            item["product_id"],
            status="success",
            clear_retry=True,
            note=None,
        )
        logger.info(
            "asin=%s 成功 evidence_id=%s 文件=%s",
            item["product_id"], item.get("evidence_id"), item.get("storage_path"),
        )
        return item
