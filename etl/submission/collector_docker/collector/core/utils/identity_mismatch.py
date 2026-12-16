"""Retain complete alternate US product pages for review, never as target success."""
from collector.core.utils.japan_redirect import product_asin, safe_url

POLICY_VERSION = "alternate-product-review-v2"
US_HOSTS = {"www.amazon.com"}


def alternate_product_proof(selector, expected_asin, observed, canonical, video=False):
    """A coherent different main product is reviewable; it is not an ASIN alias."""
    # Canonical is descriptive metadata, not evidence of the selected variant.
    # Preserve it in identity without requiring it to match the main ASIN.
    if len(observed) != 1 or expected_asin in observed:
        return None
    title = bool(selector.xpath('//span[@id="productTitle"][normalize-space()]'))
    if not title and not video:
        return None
    return {"policy_version": POLICY_VERSION, "primary_asin": next(iter(observed)),
            "structure": "prime_video_detail" if video else "retail_product",
            "target_equivalence": "not_established"}


def can_defer_identity_mismatch(result):
    """Only after original HTTP response, evidence and manual-review state commit."""
    identity = result.get("identity", {})
    proof = identity.get("alternate_product") or {}
    exchange = (result.get("exchanges") or [{}])[-1]
    browser = exchange.get("browser_capture", {})
    requested = result.get("target_url", "")
    expected = product_asin(requested)
    alternate = proof.get("primary_asin")
    urls = [requested, exchange.get("requested_url", ""), exchange.get("url", "")]
    urls.extend(r.get("url", "") for r in browser.get("redirects", []))
    return (result.get("database_committed") is True and result.get("evidence_id") is not None
        and result.get("outcome") == "identity_mismatch" and result.get("queue_status") == "manual_review"
        and identity.get("outcome") == "identity_mismatch"
        and identity.get("reason") == "conflicting_main_asin"
        and proof.get("policy_version") == POLICY_VERSION
        and proof.get("structure") in ("retail_product", "prime_video_detail")
        and proof.get("target_equivalence") == "not_established"
        and expected is not None and alternate is not None and alternate != expected
        and identity.get("observed_asins") == [alternate]
        and all(safe_url(url, US_HOSTS) for url in urls)
        and product_asin(exchange.get("requested_url", "")) == expected
        and product_asin(exchange.get("url", "")) in (expected, alternate)
        and exchange.get("http_status") == 200 and bool(exchange.get("storage_path"))
        and bool(exchange.get("body_sha256"))
        and browser.get("main_document_finished") is True
        and not browser.get("main_document_failed"))
