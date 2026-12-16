"""Task 2 采集器中间件。

单页试采启用响应证据记录和来源暂停；Scrapy robots 与下载限速保留。
Scrapy内置重试关闭；robots连接异常最多延迟重试一次，受限信号不会触发身份轮换或继续请求。
"""

from urllib.parse import urljoin, urlsplit

from scrapy.exceptions import IgnoreRequest

from amazon_pages.utils import db, detect
from amazon_pages.utils.live_capture import error_details


class PilotResponseStop(IgnoreRequest):
    def __init__(self, response, reason):
        super().__init__(reason)
        self.response, self.reason = response, reason


class PilotTrafficMiddleware:
    @classmethod
    def from_crawler(cls, crawler):
        self = cls()
        self.crawler = crawler
        return self

    def process_request(self, request):
        spider = self.crawler.spider
        capture = getattr(spider, "capture", None)
        if capture is None:
            return None
        capture.check_pause()
        if request.meta.get("dont_obey_robotstxt"):
            capture.robots_retry_limit = min(1, max(0, self.crawler.settings.getint("HW1_ROBOTS_TRANSIENT_RETRIES", 1)))
        if not request.meta.get("dont_obey_robotstxt"):
            if capture.robots is None or not capture.robots["valid_rules"]:
                raise IgnoreRequest("robots_not_verified")
            if urlsplit(request.url).netloc != capture.origin:
                raise IgnoreRequest("redirect_outside_selected_source")
            if not self.crawler.settings.get("HW1_NAVIGATION_GATE"):
                with db.get_pool(spider.dsn).connection() as conn:
                    db.mark_pilot_dispatch(conn, capture.attempt_id)
        capture.request_started(request)

    def process_response(self, request, response):
        capture = getattr(self.crawler.spider, "capture", None)
        if capture is None:
            return response
        if response.request is None:
            response.request = request
        capture.response_received(request, response)
        if not request.meta.get("dont_obey_robotstxt"):
            result = detect.inspect(response)
            location = response.headers.get(b"Location", b"").decode("latin1")
            login_redirect = "/ap/signin" in urljoin(response.url, location) if location else False
            cross_source = ((location and urlsplit(urljoin(response.url, location)).netloc != capture.origin)
                            or urlsplit(response.url).netloc != capture.origin
                            or any(urlsplit(r["url"]).netloc != capture.origin
                                   for r in request.meta.get("browser_capture", {}).get("redirects", [])))
            if result["page_kind"] in ("blocked", "login") or login_redirect:
                capture.pause("restricted_or_login_response")
                raise PilotResponseStop(response, "restricted_or_login_response")
            if cross_source:
                if self.crawler.settings.getbool("HW1_DEFER_JAPAN_REDIRECT", False):
                    from amazon_pages.utils.japan_redirect import classify_japan_redirect, REASON
                    identity = classify_japan_redirect(response, capture.origin, result)
                    if identity:
                        response.meta["japan_redirect_identity"] = identity
                        capture.event(event="japan_redirect_retained_for_review", url=response.url,
                                      asin=identity["requested_asin"], policy=identity["redirect_policy_version"])
                        raise PilotResponseStop(response, REASON)
                capture.pause("redirect_outside_selected_source")
                raise PilotResponseStop(response, "redirect_outside_selected_source")
        return response

    def process_exception(self, request, exception):
        if getattr(exception, "http_status", None) is None:
            exception.http_status = request.meta.get("known_http_status")
            exception.final_url = request.meta.get("known_final_url")
        capture = getattr(self.crawler.spider, "capture", None)
        if capture is not None:
            capture.event(event="network_or_capture_exception", url=request.url,
                          error_type=type(exception).__name__, error_details=error_details(exception),
                          known_http_status=getattr(exception, "http_status", None),
                          known_final_url=getattr(exception, "final_url", None))
            if request.meta.get("dont_obey_robotstxt") and type(exception).__name__ != "SourcePausedError":
                from amazon_pages.utils.robots_retry import eligible, VERSION
                index = request.meta.get("pilot_exchange_index")
                if isinstance(index, int) and 0 <= index < len(capture.exchanges):
                    capture.exchanges[index].update(failed=True, error_type=type(exception).__name__,
                        browser_capture=request.meta.get("browser_capture", {}),
                        known_http_status=getattr(exception, "http_status", None),
                        robots_retry_index=request.meta.get("robots_retry_index", 0))
                configured = self.crawler.settings.getint("HW1_ROBOTS_TRANSIENT_RETRIES", 1)
                limit = min(1, max(0, configured))
                capture.robots_retry_limit = limit
                if (request.meta.get("robots_retry_index", 0) < limit and eligible(request, exception)
                        and not capture.pause_path.exists()):
                    wait = max(15.0, self.crawler.settings.getfloat("HW1_RETRY_DELAY", 30))
                    capture.event(event="robots_retry_scheduled", url=request.url, policy=VERSION,
                        retry_index=1, wait_seconds=wait, error_type=type(exception).__name__)
                    from twisted.internet import reactor
                    from twisted.internet.task import deferLater
                    # Scrapy keeps this download pending; do not block its reactor or
                    # let RobotsTxtMiddleware cache a failed fetch as no rules.
                    return deferLater(reactor, wait, self._retry_robots, request, capture)
                if not capture.pause_path.exists():
                    capture.pause("robots_download_failed")

    def _retry_robots(self, request, capture):
        from amazon_pages.utils.robots_retry import retry_request, VERSION
        capture.check_pause()
        retried = retry_request(request)
        capture.robots_retries_used = retried.meta["robots_retry_index"]
        capture.event(event="robots_retry_ready", url=request.url, policy=VERSION,
                      retry_index=retried.meta["robots_retry_index"])
        return retried
