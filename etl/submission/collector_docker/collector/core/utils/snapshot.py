"""Frozen acquisition-only identity classifier; no offline import or database code."""
import re
from parsel import Selector

def inspect_local_html(body: bytes, expected_asin: str, http_status: int | None = None, *, final_url: str = '') -> dict:
    """Acquisition checks only: restricted/error page first, then main identity.

    Never accepts a recommendation data-asin or a request/redirect URL as identity.
    No movie metadata is extracted. Shared by offline imports and live detection.
    """
    from collector.core.utils.detect import _CAPTCHA_MARKERS, _ERROR_MARKERS

    # Empty redirect/error bodies are valid HTTP exchanges. Only the parser
    # receives a placeholder; saved bytes and their hash remain the original.
    selector = Selector(body=body or b"<html></html>", type="html")
    lower = body.lower()
    canonical = selector.xpath("//link[@rel='canonical']/@href").get()
    result = {"page_kind": "unrecognized", "outcome": "parse_failed",
              "queue_status": "manual_review", "canonical": canonical,
              "observed_asins": [], "locators": [], "reason": "main_product_structure_missing"}
    from collector.core.utils.page_conditions import checkpoint_marker, region_unavailable, VERSION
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
    from collector.core.utils.prime_video import primary_video_identity, CLASSIFIER_VERSION
    video = primary_video_identity(selector)
    result["classifier_version"] = CLASSIFIER_VERSION
    if video:
        observed.update(video["observed_asins"])
        result["locators"].extend(video["locators"])
        result["template"] = video["template"]
    result["observed_asins"] = sorted(observed)
    from collector.core.utils.japan_redirect import product_asin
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
        from collector.core.utils.identity_mismatch import alternate_product_proof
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
