r"""Offline snapshot extraction demo.

Read a local HTML / HTML.gz / WARC / MHTML snapshot and write a readable
Markdown + JSON report without touching PostgreSQL or the network.

Example:
    python -m amazon_pages.utils.offline_extract \
      --input "D:\path\to\snapshot.html" \
      --asin B00005JPS8
"""

from __future__ import annotations

import argparse
import datetime as dt
import gzip
import json
import re
from email import policy
from email.parser import BytesParser
from pathlib import Path
from typing import Any

from parsel import Selector

UTC = dt.timezone.utc

_TASK2_ROOT = Path(__file__).resolve().parents[4]
_DEFAULT_OUT_DIR = _TASK2_ROOT / "output" / "demo"

_ASIN_RE = re.compile(r"\b([A-Z0-9]{10})\b")
_DP_RE = re.compile(r"/dp/([A-Z0-9]{10})", re.IGNORECASE)
_CAPTCHA_MARKERS = (
    "captcha-delivery",
    "awswaf",
    "enter the characters you see below",
    "type the characters you see below",
    "robot check",
)
_ERROR_MARKERS = (
    "this title isn't available",
    "sorry! we couldn't find that page",
)
_MONTHS = {
    "january": 1,
    "february": 2,
    "march": 3,
    "april": 4,
    "may": 5,
    "june": 6,
    "july": 7,
    "august": 8,
    "september": 9,
    "october": 10,
    "november": 11,
    "december": 12,
}


def _clean(value: Any) -> str:
    if isinstance(value, (list, tuple)):
        value = " ".join(str(v) for v in value)
    text = "" if value is None else str(value)
    text = (
        text.replace("\u200e", "")
        .replace("\u200f", "")
        .replace("\xa0", " ")
        .replace("&rlm;", "")
        .replace("&lrm;", "")
    )
    return re.sub(r"\s+", " ", text).strip(" :")


def _first(selector: Selector, xpaths: list[str]) -> tuple[str, str]:
    for xpath in xpaths:
        value = selector.xpath(xpath).get()
        if value:
            return _clean(value), xpath
    return "", ""


def _all_texts(selector: Selector, xpath: str) -> list[str]:
    return [_clean(v) for v in selector.xpath(xpath).getall() if _clean(v)]


def _read_html(path: Path) -> tuple[bytes, dict[str, Any]]:
    name = path.name.lower()
    if name.endswith((".warc", ".warc.gz")):
        from warcio.archiveiterator import ArchiveIterator

        opener = gzip.open if name.endswith(".gz") else open
        with opener(path, "rb") as stream:
            for record in ArchiveIterator(stream):
                if record.rec_type != "response":
                    continue
                content_type = (record.http_headers or {}).get_header("Content-Type", "") or ""
                if "html" not in content_type.lower():
                    continue
                return record.content_stream().read(), {
                    "source_url": record.rec_headers.get_header("WARC-Target-URI") or "",
                    "record_id": record.rec_headers.get_header("WARC-Record-ID") or "",
                    "snapshot_date": record.rec_headers.get_header("WARC-Date") or "",
                    "content_type": content_type,
                }
        raise ValueError(f"WARC 中没有 HTML response: {path}")

    if name.endswith(".mhtml") or name.endswith(".mht"):
        message = BytesParser(policy=policy.default).parsebytes(path.read_bytes())
        for part in message.walk():
            if part.get_content_type() == "text/html":
                return part.get_payload(decode=True) or b"", {
                    "source_url": part.get("Content-Location") or "",
                    "record_id": path.name,
                    "snapshot_date": "",
                    "content_type": part.get_content_type(),
                }
        raise ValueError(f"MHTML 中没有 text/html part: {path}")

    raw = path.read_bytes()
    if name.endswith(".gz"):
        raw = gzip.decompress(raw)
    return raw, {
        "source_url": "",
        "record_id": path.name,
        "snapshot_date": "",
        "content_type": "text/html",
    }


def _detect_asin(selector: Selector, html: str, provided: str | None) -> tuple[str, str]:
    if provided:
        return provided.strip().upper(), "--asin"
    value, xpath = _first(
        selector,
        [
            "//link[contains(@rel, 'canonical')]/@href",
            "//input[contains(@name, '[base][asin]')]/@value",
            "//*[@data-asin][@data-asin!='']/@data-asin",
        ],
    )
    for candidate, location in ((value, xpath),):
        match = _DP_RE.search(candidate) or _ASIN_RE.search(candidate.upper())
        if match:
            return match.group(1).upper(), location
    match = _DP_RE.search(html) or re.search(r'"asin"\s*:\s*"([A-Z0-9]{10})"', html)
    if match:
        return match.group(1).upper(), "regex(html)"
    return "", ""


def _parse_json_ld(selector: Selector) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for raw in selector.xpath("//script[@type='application/ld+json']/text()").getall():
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict):
            out.append(data)
        elif isinstance(data, list):
            out.extend(x for x in data if isinstance(x, dict))
    return out


def _find_json_ld_product(json_ld: list[dict[str, Any]]) -> dict[str, Any]:
    for item in json_ld:
        item_type = item.get("@type")
        if item_type == "Product" or (isinstance(item_type, list) and "Product" in item_type):
            return item
    return {}


def _detail_pairs(selector: Selector) -> dict[str, tuple[str, str]]:
    pairs: dict[str, tuple[str, str]] = {}

    for li in selector.xpath(
        "//div[@id='detailBullets_feature_div']//li"
    ):
        label = _clean(
            li.xpath(
                ".//span[contains(@class, 'a-text-bold')][1]"
                "//text()[not(ancestor::script) and not(ancestor::style)]"
            ).getall()
        )
        value = _clean(
            li.xpath(".//text()[not(ancestor::script) and not(ancestor::style)]").getall()
        )
        if not label or not value:
            continue
        value = value.replace(label, "", 1).strip(" :")
        if value:
            pairs[label.rstrip(":").lower()] = (value, "detailBullets")

    for row in selector.xpath(
        "//div[@id='productOverview_feature_div']//tr | "
        "//table[contains(@id,'productDetails')]//tr"
    ):
        cells = row.xpath("./th|./td")
        if len(cells) < 2:
            continue
        label = _clean(
            cells[0].xpath(".//text()[not(ancestor::script) and not(ancestor::style)]").getall()
        )
        value = _clean(
            cells[1].xpath(".//text()[not(ancestor::script) and not(ancestor::style)]").getall()
        )
        if label and value:
            pairs.setdefault(label.rstrip(":").lower(), (value, "details-table"))

    return pairs


def _split_list(value: str) -> list[str]:
    return [_clean(v) for v in re.split(r"\s*,\s*", value) if _clean(v)]


def _parse_date(value: str) -> str:
    text = re.sub(r"\bSept\b", "Sep", value)
    month_match = re.search(
        r"(January|February|March|April|May|June|July|August|September|October|November|December)"
        r"\s+([0-9]{1,2}),\s*([0-9]{4})",
        text,
        flags=re.IGNORECASE,
    )
    if month_match:
        try:
            parsed = dt.date(
                int(month_match.group(3)),
                _MONTHS[month_match.group(1).lower()],
                int(month_match.group(2)),
            )
        except ValueError:
            # Invalid source dates must not discard the remaining page fields.
            return ""
        return parsed.isoformat()
    formats = ("%B %d, %Y", "%b %d, %Y", "%Y-%m-%d", "%Y/%m/%d", "%B %Y", "%b %Y", "%Y")
    for fmt in formats:
        try:
            parsed = dt.datetime.strptime(text, fmt)
        except ValueError:
            continue
        if fmt == "%Y":
            return f"{parsed.year:04d}"
        if fmt in ("%B %Y", "%b %Y"):
            return f"{parsed.year:04d}-{parsed.month:02d}"
        return parsed.date().isoformat()
    return ""


def _classify(html_lower: str, title: str, asin: str) -> tuple[str, str]:
    for marker in _CAPTCHA_MARKERS:
        if marker in html_lower:
            return "restricted_access", marker
    for marker in _ERROR_MARKERS:
        if marker in html_lower:
            return "error", marker
    if title or (asin and asin.lower() in html_lower):
        return "product", ""
    return "unknown", ""


def extract(path: Path, asin: str | None = None, *, html_bytes: bytes | None = None,
            selector: Selector | None = None) -> dict[str, Any]:
    if html_bytes is None:
        html_bytes, source = _read_html(path)
    else:
        source = dict(source_url='', record_id=path.name, snapshot_date='', content_type='text/html')
    html = html_bytes.decode("utf-8", errors="replace")
    if selector is None:
        selector = Selector(text=html)

    title, title_loc = _first(
        selector,
        [
            "//span[@id='productTitle']/text()",
            "//meta[@property='og:title']/@content",
            "//meta[@name='title']/@content",
            "//title/text()",
        ],
    )
    canonical, canonical_loc = _first(selector, ["//link[contains(@rel, 'canonical')]/@href"])
    asin_value, asin_loc = _detect_asin(selector, html, asin)
    page_kind, marker = _classify(html.lower(), title, asin_value)

    breadcrumbs = []
    for li in selector.xpath("//div[@id='wayfinding-breadcrumbs_feature_div']//li"):
        text = _clean(li.xpath(".//text()").getall())
        if text and text != "›":
            breadcrumbs.append(text)

    details = _detail_pairs(selector)
    json_ld = _parse_json_ld(selector)
    product_ld = _find_json_ld_product(json_ld)

    title_for_edition = title or _clean(product_ld.get("name"))
    edition = ""
    edition_match = re.search(r"\((.*?)\)", title_for_edition)
    if edition_match:
        edition = _clean(edition_match.group(1))

    breadcrumb_text = " > ".join(breadcrumbs)
    media_format = ""
    for token in ("Blu-ray", "DVD", "Prime Video", "Digital", "CD", "Audio CD", "Paperback", "Hardcover"):
        if token.lower() in breadcrumb_text.lower():
            media_format = token
            break

    release_raw = details.get("release date", ("", ""))[0]
    rating, rating_loc = _first(selector, ["//span[@id='acrPopover']/@title"])
    review_count, review_count_loc = _first(
        selector,
        ["//span[@id='acrCustomerReviewText']/text()", "//span[@id='acrCustomerReviewText']/@aria-label"],
    )
    image_url, image_loc = _first(
        selector,
        [
            "//img[@id='landingImage']/@data-old-hires",
            "//img[@id='landingImage']/@src",
            "//meta[@property='og:image']/@content",
        ],
    )

    fields: dict[str, dict[str, Any]] = {}

    def put(
        name: str,
        raw_value: Any,
        location: str,
        normalized_value: Any | None = None,
        confidence: float = 1.0,
    ) -> None:
        if raw_value in (None, "", []):
            return
        fields[name] = {
            "raw_value": raw_value,
            "normalized_value": normalized_value if normalized_value is not None else raw_value,
            "field_location": location,
            "confidence": confidence,
        }

    put("title", title, title_loc or "meta/title", title)
    put("asin", asin_value, asin_loc or "regex(html)", asin_value)
    put("canonical_url", canonical, canonical_loc or "link[rel=canonical]")
    put("category_path", breadcrumbs, "wayfinding-breadcrumbs", breadcrumbs)
    category_signal = ""
    if "Movies & TV" in breadcrumbs or "Movies & TV" in breadcrumb_text:
        category_signal = "movie_or_tv"
    elif "Books" in breadcrumbs or "Books" in breadcrumb_text:
        category_signal = "book"
    elif "CDs & Vinyl" in breadcrumbs or "Music" in breadcrumb_text:
        category_signal = "music"
    elif "Video Games" in breadcrumbs or "Video Games" in breadcrumb_text:
        category_signal = "video_game"
    put("product_type_signal", category_signal, "breadcrumb mapping", category_signal, 0.8)
    put("media_format", media_format, "breadcrumb/title inference", media_format, 0.75)
    put("edition", edition, "title parenthetical", edition, 0.8)
    put("release_date", release_raw, "detailBullets: Release date", _parse_date(release_raw))
    put("genres", _split_list(details.get("genre", ("", ""))[0]), "detailBullets/product overview: Genre")
    put("directors", _split_list(details.get("director", ("", ""))[0]), "detailBullets: Director")
    put("actors", _split_list(details.get("actors", ("", ""))[0]), "detailBullets: Actors")
    put("writers", _split_list(details.get("writers", ("", ""))[0]), "detailBullets: Writers")
    put("contributors", _split_list(details.get("contributor", ("", ""))[0]), "product overview: Contributor")
    put("studio", details.get("studio", ("", ""))[0], "detailBullets: Studio")
    put("run_time", details.get("run time", ("", ""))[0], "detailBullets: Run time")
    put("mpaa_rating", details.get("mpaa rating", ("", ""))[0], "detailBullets: MPAA rating")
    put("video_format_features", details.get("media format", ("", ""))[0], "detailBullets: Media Format")
    put("subtitles", _split_list(details.get("subtitles", ("", ""))[0]), "detailBullets: Subtitles")
    put("languages", _split_list(details.get("language", ("", ""))[0]), "detailBullets: Language")
    put("number_of_discs", details.get("number of discs", ("", ""))[0], "detailBullets: Number of discs")
    rating_value = ""
    rating_match = re.search(r"([0-9.]+)\s+out of\s+5", rating)
    if rating_match:
        rating_value = rating_match.group(1)
    review_count_value = re.sub(r"[^0-9]", "", review_count)
    put("rating", rating, rating_loc or "acrPopover", rating_value or rating)
    put(
        "review_count",
        review_count,
        review_count_loc or "acrCustomerReviewText",
        review_count_value or review_count,
    )
    put("image_url", image_url, image_loc or "landingImage", image_url)
    if product_ld:
        put("json_ld_name", _clean(product_ld.get("name")), "JSON-LD Product.name")
        brand = product_ld.get("brand")
        if isinstance(brand, dict):
            brand = brand.get("name")
        put("json_ld_brand", _clean(brand), "JSON-LD Product.brand")

    return {
        "source_file": str(path),
        "source_url": source.get("source_url", ""),
        "record_id": source.get("record_id", ""),
        "snapshot_date": source.get("snapshot_date", ""),
        "extracted_at": dt.datetime.now(UTC).isoformat(),
        "asin": asin_value,
        "page_kind": page_kind,
        "page_kind_marker": marker,
        "field_count": len(fields),
        "fields": fields,
        "breadcrumbs": breadcrumbs,
        "detail_pairs": {k: v[0] for k, v in sorted(details.items())},
        "json_ld_count": len(json_ld),
    }


def _format_value(value: Any) -> str:
    if isinstance(value, list):
        return "; ".join(str(v) for v in value)
    return str(value)


def to_markdown(result: dict[str, Any]) -> str:
    lines = [
        "# Offline Snapshot Extraction Demo",
        "",
        "> This report was generated from a local snapshot file. No database write and no network request were performed.",
        "",
        "## Summary",
        "",
        f"- Source file: `{result['source_file']}`",
        f"- Source URL: `{result.get('source_url') or '-'}`",
        f"- ASIN: `{result.get('asin') or '-'}`",
        f"- Page kind: `{result.get('page_kind') or '-'}`",
        f"- Extracted fields: `{result.get('field_count', 0)}`",
        "",
        "## Extracted Fields",
        "",
        "| Field | Normalized value | Raw value | Location | Confidence |",
        "| --- | --- | --- | --- | --- |",
    ]
    for name, field in result["fields"].items():
        lines.append(
            "| "
            + " | ".join(
                [
                    name,
                    _format_value(field.get("normalized_value")),
                    _format_value(field.get("raw_value")),
                    field.get("field_location", ""),
                    str(field.get("confidence", "")),
                ]
            ).replace("|", "\\|")
            + " |"
        )

    lines.extend(["", "## Detail Bullets Seen", ""])
    if result.get("detail_pairs"):
        for key, value in result["detail_pairs"].items():
            lines.append(f"- `{key}`: {value}")
    else:
        lines.append("- No detail bullet pairs found.")

    lines.extend(
        [
            "",
            "## How This Works",
            "",
            "1. Read a local snapshot file; no network request is made.",
            "2. Parse HTML with `parsel`/`lxml`.",
            "3. Prefer stable Amazon anchors: `#productTitle`, `#detailBullets_feature_div`, breadcrumbs, review summary, JSON-LD.",
            "4. Save each extracted field with `raw_value`, `normalized_value`, `field_location`, and confidence.",
            "5. Emit this Markdown plus a machine-readable JSON file for later DB import or parser development.",
        ]
    )
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description="Extract fields from a local snapshot without DB/network.")
    parser.add_argument("--input", required=True, help="HTML/HTML.gz/WARC/MHTML snapshot path")
    parser.add_argument("--asin", help="Expected ASIN; optional, can be auto-detected")
    parser.add_argument("--out-dir", default=str(_DEFAULT_OUT_DIR), help="Output directory")
    parser.add_argument("--stdout", action="store_true", help="Also print JSON to stdout")
    args = parser.parse_args()

    source = Path(args.input).resolve()
    if not source.exists():
        raise SystemExit(f"input not found: {source}")

    result = extract(source, asin=args.asin)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = result.get("asin") or source.stem
    json_path = out_dir / f"{stem}_extract.json"
    md_path = out_dir / f"{stem}_extract.md"
    json_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    md_path.write_text(to_markdown(result), encoding="utf-8")

    print(f"ASIN={result.get('asin') or '-'} page_kind={result.get('page_kind')} fields={result.get('field_count')}")
    print(f"JSON={json_path}")
    print(f"Markdown={md_path}")
    if args.stdout:
        print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
