"""Local snapshot readers; no network requests are made here.

合规前提（见 task2_page_collection/合规记录.md）：
- web.archive.org / archive.org：本机网络不可达；
- index.commoncrawl.org / data.commoncrawl.org：robots.txt 均为 `Disallow: /`，
  因此本模块**不自动请求这些站点**。

本模块只做两件合规的事：
1. 读取**人工/教师提供的本地快照文件**（html / html.gz / warc.gz），
   转成统一结构交给管线落盘与入库；
2. 提供 Common Crawl **离线 WARC 解析**能力（用于教师提供或本人按授权下载的
   WARC 段），不需要联网。

目录约定（与 Task2_操作指引.md 一致，快照暂存区）：

    task2_page_collection/snapshots/
      manifest.csv          # 列：asin,url,snapshot_date,fetched_by,file
      <任意文件名>           # 网页文件或 WARC 片段

manifest.csv 是唯一入口；没有 manifest 的记录一律视为"无快照"。
"""

from __future__ import annotations

import csv
import datetime as dt
import gzip
import re
from dataclasses import dataclass
from pathlib import Path

from parsel import Selector

UTC = dt.timezone.utc

_HTML_NAMES = ("text/html", "html")


def inspect_local_html(body: bytes, expected_asin: str, http_status: int | None = None, *, final_url: str = '', selector: Selector | None = None) -> dict:
    """Acquisition checks only: restricted/error page first, then main identity.

    Never accepts a recommendation data-asin or a request/redirect URL as identity.
    No movie metadata is extracted. Shared by offline imports and live detection.
    """
    from amazon_pages.utils.detect import _CAPTCHA_MARKERS, _ERROR_MARKERS

    # Empty redirect/error bodies are valid HTTP exchanges. Only the parser
    # receives a placeholder; saved bytes and their hash remain the original.
    if selector is None:
        selector = Selector(body=body or b"<html></html>", type="html")
    lower = body.lower()
    canonical = selector.xpath("//link[@rel='canonical']/@href").get()
    result = {"page_kind": "unrecognized", "outcome": "parse_failed",
              "queue_status": "manual_review", "canonical": canonical,
              "observed_asins": [], "locators": [], "reason": "main_product_structure_missing"}
    from amazon_pages.utils.page_conditions import checkpoint_marker, region_unavailable, VERSION
    result['condition_version'] = VERSION
    if http_status in (401, 403, 429) or any(marker in lower for marker in _CAPTCHA_MARKERS) or checkpoint_marker(selector, final_url):
        return {**result, "page_kind": "blocked", "outcome": "restricted_access",
                "queue_status": "manual_review", "reason": "restricted_page_or_http_status"}
    if selector.xpath("//form[contains(@action,'/ap/signin')] | //input[@id='ap_password']"):
        return {**result, "page_kind": "login", "outcome": "restricted_access",
                "queue_status": "manual_review", "reason": "login_form"}
    if http_status == 404:
        return {**result, "page_kind": "error", "outcome": "page_not_found",
                "queue_status": "http_404", "reason": "recorded_http_404"}
    if any(marker in lower for marker in _ERROR_MARKERS) or (http_status is not None and http_status >= 400):
        return {**result, "page_kind": "error", "outcome": "page_error",
                "reason": "error_content_or_http_status"}
    if http_status == 200 and region_unavailable(selector):
        return {**result, 'page_kind': 'region_unavailable', 'outcome': 'service_region_unavailable',
                'queue_status': 'service_region_unavailable',
                'reason': 'prime_video_service_region_unavailable', 'condition_version': VERSION,
                'template': 'prime_video_service_restricted'}
    paths = (
        "//input[@id='ASIN' or @name='ASIN' or contains(@name,'[base][asin]')]/@value",
        "//div[@id='detailBullets_feature_div']//li[.//span[contains(@class,'a-text-bold')]"
        "[contains(.,'ASIN')]]//span[@class='a-list-item']/span[2]/text()",
    )
    observed = set()
    for path in paths:
        values = [v.strip().upper() for v in selector.xpath(path).getall()]
        valid = [v for v in values if re.fullmatch(r"[A-Z0-9]{10}", v)]
        if valid:
            result["locators"].append({"xpath": path, "values": valid})
            observed.update(valid)
    from amazon_pages.utils.prime_video import primary_video_identity, CLASSIFIER_VERSION
    video = primary_video_identity(selector)
    result["classifier_version"] = CLASSIFIER_VERSION
    if video:
        observed.update(video["observed_asins"])
        result["locators"].extend(video["locators"])
        result["template"] = video["template"]
    result["observed_asins"] = sorted(observed)
    from amazon_pages.utils.japan_redirect import product_asin
    final_asin = product_asin(final_url)
    main_conflict = bool(observed and observed != {expected_asin})
    final_conflict = final_asin is not None and final_asin != expected_asin
    # Canonical is retained as source metadata, not a target-identity veto.
    # Primary page identity and the actual final URL still detect conflicts.
    if main_conflict or final_conflict:
        if http_status == 200 and len(observed) == 1 and (video or selector.xpath("//span[@id='productTitle'][normalize-space()]")):
            page_asin = next(iter(observed))
            return {**result, "page_kind": "product", "outcome": "success", "queue_status": "success",
                    "reason": "product_page_acquired_with_identity_change", "requested_asin": expected_asin,
                    "page_asin": page_asin, "redirect_info": {"requested_asin": expected_asin,
                        "page_asin": page_asin, "final_url": final_url, "final_url_asin": final_asin,
                        "canonical_url": canonical}}
        from amazon_pages.utils.identity_mismatch import alternate_product_proof
        proof = alternate_product_proof(selector, expected_asin, observed, canonical, bool(video))
        if proof:
            result["alternate_product"] = proof
        return {**result, "page_kind": "identity_mismatch", "outcome": "identity_mismatch",
                "reason": ("conflicting_main_asin" if main_conflict else "conflicting_final_url_asin")}
    if video and observed == {expected_asin}:
        return {**result, "page_kind": "product", "outcome": "success",
                "queue_status": "success", "reason": "prime_video_primary_identity_verified"}
    if observed == {expected_asin} and selector.xpath("//span[@id='productTitle'][normalize-space()]"):
        return {**result, "page_kind": "product", "outcome": "success",
                "queue_status": "success", "reason": "main_asin_and_product_structure_verified"}
    # A completed home landing is a known non-product response, not a parser failure.
    from urllib.parse import urlsplit
    landing = urlsplit(final_url)
    home = urlsplit(canonical or '')
    title = ' '.join(selector.css('title::text').getall()).strip().lower()
    if (http_status == 200 and not observed
            and not selector.css('#productTitle')
            and landing.hostname in ('www.amazon.com', 'amazon.com')
            and landing.path in ('', '/', '/gp/homepage.html')
            and home.hostname in ('www.amazon.com', 'amazon.com')
            and home.path in ('', '/')
            and title == 'amazon.com. spend less. smile more.'):
        return {**result, 'page_kind': 'homepage', 'outcome': 'homepage_redirect',
                'queue_status': 'redirect_out', 'reason': 'product_request_landed_on_homepage',
                'homepage_rule_version': 'amazon-homepage-v1', 'final_url': final_url}
    return result


@dataclass
class Snapshot:
    asin: str
    target_url: str        # 目标产品页 URL（如 http://www.amazon.com/dp/<ASIN>）
    snapshot_date: dt.date | None
    fetched_by: str        # wayback_snapshot / commoncrawl_snapshot / local_snapshot / teacher_source
    html: bytes            # 解压后的 HTML 正文
    record_id: str         # WARC 记录号或文件名，用于血缘定位


def load_manifest(snapshot_dir: Path) -> dict[str, dict]:
    """读 manifest.csv：{ASIN: {url, snapshot_date, fetched_by, file}}。"""
    manifest_path = snapshot_dir / "manifest.csv"
    if not manifest_path.exists():
        return {}
    out: dict[str, dict] = {}
    with manifest_path.open("r", encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            asin = (row.get("asin") or "").strip().upper()
            if not asin:
                continue
            if asin in out:
                raise ValueError(f"duplicate manifest ASIN: {asin}")
            out[asin] = {
                "url": (row.get("url") or "").strip(),
                "snapshot_date": (row.get("snapshot_date") or "").strip(),
                "fetched_by": (row.get("fetched_by") or "local_snapshot").strip(),
                "file": (row.get("file") or "").strip(),
            }
    return out


def _parse_date(value: str) -> dt.date | None:
    value = value.strip()
    for fmt in ("%Y-%m-%d", "%Y%m%d", "%Y/%m/%d"):
        try:
            return dt.datetime.strptime(value, fmt).date()
        except ValueError:
            continue
    return None


def _read_html_file(path: Path, *, raw: bytes | None = None) -> bytes:
    raw = path.read_bytes() if raw is None else raw
    if path.suffix.lower() == ".gz":
        return gzip.decompress(raw)
    return raw


def _iter_warc_html(path: Path):
    """遍历 WARC/WARC.gz 中的 HTML 响应，产出 (record_id, target_url, html_bytes, date)。"""
    from warcio.archiveiterator import ArchiveIterator

    opener = gzip.open if path.suffix.lower() == ".gz" else open
    with opener(path, "rb") as stream:
        for record in ArchiveIterator(stream):
            if record.rec_type != "response":
                continue
            content_type = (record.http_headers or {}).get_header("Content-Type", "") or ""
            if "html" not in content_type.lower():
                continue
            payload = record.content_stream().read()
            if not payload:
                continue
            target_url = record.rec_headers.get_header("WARC-Target-URI") or ""
            record_id = record.rec_headers.get_header("WARC-Record-ID") or ""
            date = None
            warc_date = record.rec_headers.get_header("WARC-Date")
            if warc_date:
                try:
                    date = dt.datetime.strptime(warc_date[:10], "%Y-%m-%d").date()
                except ValueError:
                    date = None
            yield record_id, target_url, payload, date


def load_snapshot(snapshot_dir: Path, asin: str) -> Snapshot | None:
    """按 manifest 取该 ASIN 的快照；支持 html / html.gz / warc / warc.gz。"""
    manifest = load_manifest(snapshot_dir)
    entry = manifest.get(asin.upper())
    if entry is None:
        return None

    file_path = snapshot_dir / entry["file"] if entry["file"] else None
    if file_path is None or not file_path.exists():
        return None

    fetched_by = entry["fetched_by"] or "local_snapshot"
    snapshot_date = _parse_date(entry["snapshot_date"]) if entry["snapshot_date"] else None

    if file_path.suffix.lower() in (".warc", ".gz") and ".warc" in file_path.name.lower():
        for record_id, target_url, html, date in _iter_warc_html(file_path):
            return Snapshot(
                asin=asin.upper(),
                target_url=entry["url"] or target_url,
                snapshot_date=snapshot_date or date,
                fetched_by=fetched_by,
                html=html,
                record_id=record_id or file_path.name,
            )
        return None

    return Snapshot(
        asin=asin.upper(),
        target_url=entry["url"] or f"http://www.amazon.com/dp/{asin.upper()}",
        snapshot_date=snapshot_date,
        fetched_by=fetched_by,
        html=_read_html_file(file_path),
        record_id=file_path.name,
    )
