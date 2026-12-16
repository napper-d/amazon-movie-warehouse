"""One delayed robots navigation retry for recorded transient connection failures."""
from urllib.parse import urlsplit

from twisted.internet.error import (ConnectionLost, DNSLookupError, TCPTimedOutError,
                                    TimeoutError as TwistedTimeoutError)

VERSION = "robots-network-retry-v2"
NETWORK_ERRORS = {"ERR_CONNECTION_CLOSED", "ERR_CONNECTION_RESET", "ERR_TIMED_OUT",
                  "ERR_CONNECTION_TIMED_OUT", "ERR_EMPTY_RESPONSE", "ERR_NETWORK_CHANGED",
                  "ERR_NAME_NOT_RESOLVED", "ERR_INTERNET_DISCONNECTED"}
STALE_META = {"pilot_exchange_index", "browser_capture", "known_http_status", "known_final_url",
              "navigation_admission", "document_deadline_monotonic", "redirect_urls", "redirect_times",
              "redirect_reasons", "download_latency"}


def eligible(request, exception):
    """No HTTP response, no restriction signal, no storage/driver-control retry."""
    if (not request.meta.get("dont_obey_robotstxt") or urlsplit(request.url).path != "/robots.txt"
            or getattr(exception, "http_status", None) is not None
            or request.meta.get("known_http_status") is not None):
        return False
    browser = request.meta.get("browser_capture", {})
    if browser.get("final_document") is not None:
        return False
    for record in browser.get("redirects", []) + browser.get("document_requests", []):
        parsed = urlsplit(record.get("url", ""))
        if (parsed.netloc != urlsplit(request.url).netloc
                or parsed.path.startswith(("/ap/", "/errors_page/", "/checkpoint/", "/gp/video/servicerestricted"))):
            return False
    errors = {browser.get("browser_error_code")}
    errors.update((f.get("errorText") or "").removeprefix("net::")
                  for f in browser.get("network_failures", []) if f.get("type") == "Document")
    if (errors & NETWORK_ERRORS
            and type(exception).__name__ in ("WebDriverException", "TimeoutException", "BrowserStatusUnavailable")):
        return True
    # A Selenium page-load timeout is distinct from local WebDriver HTTP timeouts.
    if (type(exception).__name__ == "TimeoutException" and browser.get("document_requests")
            and browser.get("navigation_error_type") == "TimeoutException"):
        return True
    return isinstance(exception, (ConnectionLost, DNSLookupError, TCPTimedOutError, TwistedTimeoutError))


def retry_request(request):
    meta = {key: value for key, value in request.meta.items() if key not in STALE_META}
    meta.update(robots_retry_index=request.meta.get("robots_retry_index", 0) + 1, dont_retry=True)
    return request.replace(meta=meta, dont_filter=True)
