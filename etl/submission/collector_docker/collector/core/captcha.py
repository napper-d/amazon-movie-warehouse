"""Bounded text-image CAPTCHA operations in the existing Selenium session."""
import gzip
import hashlib
from io import BytesIO
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import urljoin, urlsplit

from parsel import Selector
from protego import Protego

from collector.core.utils.live_capture import atomic_bytes, atomic_json, now

VERSION = "amazoncaptcha-image-per-target-v2"
ACTION_PATHS = {"/errors/validateCaptcha", "/errors_page/validateCaptcha"}


class CaptchaEvidenceError(OSError):
    def __init__(self, response):
        super().__init__("captcha_intermediate_evidence_commit_failed")
        self.http_status, self.final_url = response.status, response.url


class CaptchaStorageError(OSError):
    def __init__(self, response):
        super().__init__("captcha_local_storage_failed")
        self.http_status, self.final_url = response.status, response.url


def image_form(response, origin):
    """Reject simple-button, login, WAF and unrelated image forms."""
    if response.status != 200 or urlsplit(response.url).netloc != origin:
        return None
    forms = Selector(text=response.text).css("form")
    if len(forms) != 1:
        return None
    form = forms[0]
    action = urljoin(response.url, form.attrib.get("action", ""))
    parsed, source = urlsplit(action), urlsplit(response.url)
    if (parsed.scheme != source.scheme or parsed.netloc != origin or parsed.username or parsed.password
            or parsed.path not in ACTION_PATHS or form.attrib.get("onsubmit")
            or form.attrib.get("method", "get").lower() not in ("get", "post")):
        return None
    visible = [f for f in form.css("input") if f.attrib.get("type", "text").lower() != "hidden"]
    buttons = form.css("button")
    if (len(visible) != 1 or visible[0].attrib.get("id") != "captchacharacters"
            or visible[0].attrib.get("type", "text").lower() != "text"
            or len(form.css("img")) != 1 or len(buttons) != 1
            or buttons[0].attrib.get("type", "submit").lower() != "submit"
            or any(k in buttons[0].attrib for k in ("onclick", "formaction", "formmethod", "disabled"))):
        return None
    return action


def form_fingerprint(text):
    form = Selector(text=text).css("form").get()
    return hashlib.sha256((form or "").encode()).hexdigest()


def decode_image(data):
    """Run the actual library locally. No URL fetching and no solver logging."""
    from amazoncaptcha import AmazonCaptcha
    return AmazonCaptcha(BytesIO(data)).solve(keep_logs=False)


def solve_image(data):
    # The library has no execution deadline; isolate CPU work in a bounded child.
    if not 0 < len(data) <= 2 * 1024 * 1024:
        return None
    from collector.core.utils.python_runtime import child_python
    result = subprocess.run([child_python(), "-m", "collector.core.captcha"], input=data,
                            capture_output=True, timeout=10, check=False,
                            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    value = result.stdout.decode("ascii", errors="replace").strip()
    return value if result.returncode == 0 and re.fullmatch(r"[A-Z]{6}", value) else None


def handle(transport, original, response):
    """One operation per target; independently configured quota per browser worker."""
    from selenium.webdriver.common.by import By
    from collector.core.utils import detect
    from scrapy.http import HtmlResponse

    capture = transport.crawler.spider.capture
    action = image_form(response, capture.origin)
    if action is None:
        return response
    settings = getattr(transport.crawler, 'settings', None)
    limit = settings.getint('HW1_AMAZONCAPTCHA_MAX_OPERATIONS_PER_WORKER', 1) if settings is not None else 1
    if type(limit) is not int or not 1 <= limit <= 200:
        raise ValueError('invalid_captcha_worker_operation_limit')
    target = (capture.origin, original.meta['asin'])
    targets = getattr(transport, 'captcha_targets', set())
    used = getattr(transport, 'captcha_operations', 0)
    if target in targets or used >= limit:
        response.meta.setdefault('browser_capture', {})['image_captcha_skip'] = {
            'reason': 'target_already_attempted' if target in targets else 'worker_operation_limit_reached',
            'operations_used': used, 'operation_limit': limit}
        return response
    transport.captcha_targets = targets | {target}
    transport.captcha_operations = used + 1
    state = {"policy_version": VERSION, "started_at": now(), "attempted": True,
             "recognized": False, "submitted": False, "target_revisits": 0,
             "worker_operation_number": used + 1, "worker_operation_limit": limit}
    journal = capture.run_dir / "image_captcha.json"
    final, follow = response, None
    response.meta.setdefault("browser_capture", {})["image_captcha"] = {
        "policy_version": VERSION, "journal_path": str(journal)}
    try:
        rules = capture.robots
        if not rules or not rules.get("valid_rules") or not Protego.parse(
                gzip.decompress(Path(rules["storage_path"]).read_bytes()).decode("utf-8")
                ).can_fetch(action, capture.ua):
            state["status"] = "robots_not_permitted"
            return response
        capture.check_pause()
        try:
            transport.preserve_intermediate(response.request, response, "before_image_captcha")
        except Exception as exc:
            capture.pause("captcha_evidence_commit_failed")
            raise CaptchaEvidenceError(response) from exc
        state["initial_capture_id"] = capture.last_product_response.get("registered_capture_id")
        current = HtmlResponse(transport.driver.current_url, body=transport.driver.page_source.encode("utf-8"),
                               encoding="utf-8", request=original)
        fingerprint = form_fingerprint(current.text)
        if image_form(current, capture.origin) != action:
            state["status"] = "page_changed_before_recognition"
            return response
        # Screenshot the loaded element; never refetch its URL outside the browser.
        image = transport.driver.find_element(By.CSS_SELECTOR, "form img").screenshot_as_png
        path = capture.run_dir / "image_captcha.png"
        atomic_bytes(path, image)
        state.update(image_path=str(path), image_sha256=hashlib.sha256(image).hexdigest(),
                     image_source="loaded_browser_element_screenshot")
        answer = solve_image(image)
        if answer is None:
            state["status"] = "not_solved"
            return response
        state["recognized"] = True
        field = transport.driver.find_element(By.ID, "captchacharacters")
        field.clear()
        field.send_keys(answer)
        follow = transport.step_request(original, action, "one_image_captcha_submit")

        def submit():
            live = HtmlResponse(transport.driver.current_url, body=transport.driver.page_source.encode("utf-8"),
                                encoding="utf-8", request=original)
            if (live.url != current.url or image_form(live, capture.origin) != action
                    or form_fingerprint(live.text) != fingerprint):
                raise ValueError("captcha_form_changed_during_navigation_wait")
            state["submitted"] = True
            atomic_json(journal, state)
            transport.driver.find_element(By.CSS_SELECTOR, "form button").click()

        transport.driver.execute_cdp_cmd("Network.setBlockedURLs", {
            "urls": [p for p in transport.blocked_urls if "validateCaptcha" not in p]})
        try:
            final = transport.navigate(follow, submit)
            identity = detect.inspect(final)
            if (identity["page_kind"] == "unrecognized"
                    and final.status == 200 and urlsplit(final.url).netloc == capture.origin
                    and not final.meta["browser_capture"].get("navigation_error_type")):
                try:
                    transport.preserve_intermediate(follow, final, "after_image_captcha_landing")
                except Exception as exc:
                    raise CaptchaEvidenceError(final) from exc
                state["target_revisits"] = 1
                follow = transport.step_request(original, capture.target_url, "one_post_captcha_asin_visit")
                final = transport.navigate(follow)
            state.update(status="submitted", final_http_status=final.status,
                         final_outcome=detect.inspect(final)["outcome"])
        finally:
            transport.driver.execute_cdp_cmd("Network.setBlockedURLs", {"urls": transport.blocked_urls})
        original.meta.update(final.request.meta)
        final.request = original
        return final
    except CaptchaEvidenceError:
        state["status"] = "evidence_commit_failed"
        capture.pause("captcha_evidence_commit_failed")
        raise
    except OSError as exc:
        state.update(status="storage_failed", error_type=type(exc).__name__)
        capture.pause("image_captcha_storage_failed")
        raise CaptchaStorageError(final) from exc
    except Exception as exc:
        state.update(status="operation_failed", error_type=type(exc).__name__)
        capture.pause("image_captcha_operation_failed")
        if follow is not None:
            exc.http_status = getattr(exc, "http_status", None) or follow.meta.get("known_http_status")
            exc.final_url = getattr(exc, "final_url", None) or follow.meta.get("known_final_url")
            raise
        return response
    finally:
        state["finished_at"] = now()
        # Do not log recognized text, cookies or hidden fields.
        final.meta.setdefault("browser_capture", {})["image_captcha"] = state
        final.meta["browser_capture"]["captcha_action"] = (
            "one_image_captcha_submit" if state["submitted"] else "image_captcha_not_submitted")
        try:
            atomic_json(journal, state)
        except OSError as exc:
            capture.pause("image_captcha_storage_failed")
            raise CaptchaStorageError(final) from exc


if __name__ == "__main__":
    data = sys.stdin.buffer.read(2 * 1024 * 1024 + 1)
    if len(data) > 2 * 1024 * 1024:
        raise SystemExit(2)
    print(decode_image(data))
