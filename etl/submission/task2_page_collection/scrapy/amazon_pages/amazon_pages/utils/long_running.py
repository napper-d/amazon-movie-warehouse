"""Conservative terminal-target classification and configurable source health policy."""
from dataclasses import asdict, dataclass
import math
from urllib.parse import urlsplit


@dataclass(frozen=True)
class HealthPolicy:
    consecutive_failures: int = 5
    window: int = 20
    minimum_samples: int = 10
    network_failure_ratio: float = 0.5
    review_minimum_samples: int = 20
    review_ratio: float = 0.5
    cooldown_seconds: tuple = (120, 300, 900)

    @classmethod
    def load(cls, values=None):
        values = {} if values is None else values
        if not isinstance(values, dict) or set(values) - set(cls.__dataclass_fields__):
            raise ValueError('invalid_long_running_policy_keys')
        policy = cls(**values)
        for key in ('consecutive_failures', 'window', 'minimum_samples', 'review_minimum_samples'):
            if type(getattr(policy, key)) is not int or not 1 <= getattr(policy, key) <= 1000:
                raise ValueError('invalid_health_' + key)
        if max(policy.consecutive_failures, policy.minimum_samples, policy.review_minimum_samples) > policy.window:
            raise ValueError('health_minimum_exceeds_window')
        for key in ('network_failure_ratio', 'review_ratio'):
            value = getattr(policy, key)
            if type(value) not in (int, float) or not math.isfinite(value) or not 0 < value <= 1:
                raise ValueError('invalid_health_' + key)
        delays = policy.cooldown_seconds
        if not isinstance(delays, (list, tuple)) or not 1 <= len(delays) <= 5:
            raise ValueError('invalid_cooldown_seconds')
        if any(type(v) not in (int, float) or not math.isfinite(v) or not 1 <= v <= 3600 for v in delays):
            raise ValueError('invalid_cooldown_seconds')
        if list(delays) != sorted(delays):
            raise ValueError('cooldowns_must_not_decrease')
        return policy

    def values(self):
        return asdict(self)

    def trigger(self, categories):
        streak = 0
        for value in reversed(categories):
            if value != 'transient':
                break
            streak += 1
        if streak >= self.consecutive_failures:
            return 'consecutive_network_failures'
        if (len(categories) >= self.minimum_samples
                and categories.count('transient') / len(categories) >= self.network_failure_ratio):
            return 'network_failure_ratio'
        if (len(categories) >= self.review_minimum_samples
                and categories.count('review') / len(categories) >= self.review_ratio):
            return 'review_page_ratio'
        return None


NETWORK_CODES = {'ERR_CONNECTION_CLOSED', 'ERR_CONNECTION_RESET', 'ERR_CONNECTION_TIMED_OUT',
                 'ERR_TIMED_OUT', 'ERR_NAME_NOT_RESOLVED', 'ERR_INTERNET_DISCONNECTED',
                 'ERR_NETWORK_CHANGED', 'ERR_CONNECTION_ABORTED'}
NETWORK_EXCEPTIONS = {'ConnectionLost', 'ConnectionDone', 'DNSLookupError', 'TCPTimedOutError',
                      'ConnectionRefusedError', 'ConnectError', 'ResponseNeverReceived'}


def transient_result(result):
    """Never turn unknown driver, HTTP restriction, storage or DB errors into skippable pages."""
    if result.get('database_committed') is not True:
        return False
    if result.get('queue_status') in ('error_storage', 'error_dbwrite', 'service_region_unavailable', 'rate_limited') or result.get('outcome') == 'restricted_access':
        return False
    identity = result.get('identity') or {}
    outcome = result.get('outcome')
    exchange = (result.get('exchanges') or [{}])[-1]
    status = exchange.get('http_status') or identity.get('known_http_status')
    if status in (401, 403, 407, 429):
        return False
    final_url = identity.get('known_final_url') or exchange.get('url')
    if final_url:
        final = urlsplit(final_url)
        expected = urlsplit(result.get('target_url', ''))
        if ('/ap/signin' in final.path.lower() or 'validatecaptcha' in final_url.lower()
                or final.path.lower().startswith('/checkpoint/')
                or (expected.hostname and final.hostname != expected.hostname)):
            return False
        if final.path.lower().rstrip('/') == '/gp/video/servicerestricted':
            # A known regional landing address is not a verified page body.
            # Only a committed body-capture timeout on the original origin is
            # eligible for the existing bounded retry/skip health policy.
            diagnostic = identity.get('failure_diagnostic') or {}
            return (bool(expected.hostname) and final.scheme == expected.scheme
                    and final.netloc.lower() == expected.netloc.lower()
                    and status == 200 and outcome == 'timeout'
                    and result.get('queue_status') == 'timeout_error'
                    and identity.get('reason') == 'BrowserDocumentTimeout'
                    and diagnostic.get('error_type') == 'BrowserDocumentTimeout')
    if outcome == 'page_error':
        return status in (408, 500, 502, 503, 504)
    if outcome == 'timeout':
        return True
    if outcome != 'network_error':
        return False
    diagnostic = identity.get('failure_diagnostic') or {}
    browser = exchange.get('browser_capture') or {}
    code = diagnostic.get('browser_error_code') or browser.get('browser_error_code')
    codes = diagnostic.get('document_network_errors', [])
    return (code in NETWORK_CODES or any(c in NETWORK_CODES for c in codes)
            or identity.get('reason') in NETWORK_EXCEPTIONS)
