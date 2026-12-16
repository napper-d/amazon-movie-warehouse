"""Preserve verified Japanese product redirects for review, then continue US work."""
import re
from urllib.parse import urljoin, urlsplit

POLICY_VERSION = "japan-redirect-v1"
REASON = "japan_product_redirect_deferred"
JAPAN_HOSTS = {"www.amazon.co.jp", "amazon.co.jp"}


def product_asin(url):
    try:
        path = urlsplit(url).path
    except ValueError:
        return None
    match = re.search(r"/(?:dp|clp|gp/product|gp/video/detail)/([A-Z0-9]{10})(?:/|$)", path, re.I)
    return match.group(1).upper() if match else None


def safe_url(url, hosts):
    try:
        parsed = urlsplit(url)
        return (parsed.scheme == "https" and parsed.hostname in hosts
                and parsed.port in (None, 443) and not parsed.username and not parsed.password
                and not parsed.path.startswith(("/ap/", "/errors_page/")))
    except ValueError:
        return False


def classify_japan_redirect(response, source_origin, identity):
    """Only complete, matching main-product HTML; never a general domain allowlist."""
    asin = str(response.meta.get("asin", ""))
    if (source_origin != "www.amazon.com" or response.status != 200
            or identity.get("outcome") != "success" or identity.get("page_kind") != "product"
            or set(identity.get("observed_asins", [])) != {asin}
            or response.meta.get("browser_capture", {}).get("main_document_finished") is not True
            or not safe_url(response.request.url, {source_origin}) or product_asin(response.request.url) != asin
            or not safe_url(response.url, JAPAN_HOSTS) or product_asin(response.url) != asin):
        return None
    urls = [response.request.url, response.url]
    urls.extend(response.meta.get("redirect_urls", []))
    urls.extend(r["url"] for r in response.meta.get("browser_capture", {}).get("redirects", []))
    location = response.headers.get(b"Location", b"").decode("latin1")
    if location:
        urls.append(urljoin(response.url, location))
    if not all(safe_url(url, JAPAN_HOSTS | {source_origin}) for url in urls):
        return None
    canonical = identity.get("canonical")
    if canonical and (not safe_url(canonical, JAPAN_HOSTS) or product_asin(canonical) != asin):
        return None
    return {**identity, "page_kind": "identity_mismatch", "outcome": "identity_mismatch",
        "queue_status": "manual_review", "reason": REASON, "redirect_policy_version": POLICY_VERSION,
        "requested_asin": asin, "requested_origin": source_origin,
        "destination_origin": urlsplit(response.url).hostname,
        "source_policy": "retain_existing_response_for_review; do_not_recrawl_or_accept_as_US_success"}


def can_defer_japan(result):
    """Advance only after evidence and manual-review state committed together."""
    identity = result.get("identity", {})
    exchange = (result.get("exchanges") or [{}])[-1]
    asin = identity.get("requested_asin")
    return (result.get("database_committed") is True and result.get("evidence_id") is not None
        and result.get("outcome") == "identity_mismatch" and result.get("queue_status") == "manual_review"
        and identity.get("reason") == REASON
        and identity.get("redirect_policy_version") == POLICY_VERSION
        and identity.get("requested_origin") == "www.amazon.com"
        and identity.get("destination_origin") in JAPAN_HOSTS
        and asin is not None and set(identity.get("observed_asins", [])) == {asin}
        and exchange.get("http_status") == 200 and bool(exchange.get("storage_path"))
        and exchange.get("browser_capture", {}).get("main_document_finished") is True
        and safe_url(exchange.get("url", ""), JAPAN_HOSTS) and product_asin(exchange["url"]) == asin)
