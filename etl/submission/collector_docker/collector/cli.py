"""One persistent headless Chrome, fixed assignment, file-only results."""
import argparse
from collections import Counter
import gzip
import json
import os
from pathlib import Path
import shutil
import signal
import sys
import time
from types import SimpleNamespace
from urllib.parse import urlsplit
import uuid

from scrapy.http import Request
from scrapy.settings import Settings
from protego import Protego

from collector.core.browser import SeleniumTransport
from collector.core.utils.live_capture import PilotCapture, atomic_json, now
from collector.core.utils import detect
from collector.storage import Store, VERSION, read_asins, single_writer, verify_bundle
from collector.reclaim import process as reclaim_pending

DEFAULTS = {'node_id': 'local01', 'assignment_id': 'docker400', 'base_url': 'https://www.amazon.com',
    'input': '/input/asins.txt', 'data': '/data', 'package_size': 200, 'max_products': 400,
    'chrome_binary': '/usr/bin/chromium', 'chromedriver': '/usr/bin/chromedriver',
    'download_timeout': 45, 'min_free_gb': 2, 'images': True,
    'amazoncaptcha': True, 'amazoncaptcha_max_operations': 50, 'continue_once': True,
    'allow_no_sandbox': True}


def error_context(exc, root=None, *, browser_start=False):
    """Expose fixed diagnostic categories, never arbitrary WebDriver message content."""
    result = {'error_type': type(exc).__name__}
    if browser_start or type(exc).__name__ == 'SessionNotCreatedException':
        text = str(exc).lower()
        log_text = ''
        if root is not None:
            log = Path(root)/'chromedriver.log'
            result.update(browser_log=str(log), browser_profile=str(Path(root)/'profile'))
            # Only consult this log at the failed open call, not after unrelated errors.
            try:
                with log.open('rb') as stream:
                    head = stream.read(8192)
                    stream.seek(max(0, log.stat().st_size-8192))
                    log_text = (head+stream.read(8192)).decode('utf-8', errors='replace').lower()
            except OSError:
                pass
        if any(p in text for p in ('processsingleton', 'singletonlock', 'profile appears to be in use', 'user data directory is already in use')):
            reason = 'browser_profile_locked'
        elif 'only supports chrome version' in text or 'this version of chromedriver' in text:
            reason = 'browser_driver_version_mismatch'
        elif "can't open display" in text or 'missing x server' in text:
            reason = 'browser_display_unavailable'
        else:
            reason = 'browser_start_failed'
        result['reason'] = reason
        if reason == 'browser_start_failed' and any(p in log_text for p in ('processsingleton', 'singletonlock', 'profile appears to be in use')):
            # Logs can contain older sessions: present this as a hint, not a diagnosis.
            result.update(reason_hint='browser_profile_locked', hint_source='chromedriver_log_may_include_previous_session')
    return result


def config(path, overrides):
    values = json.loads(Path(path).read_text('utf-8-sig')) if path else {}
    if set(values) - set(DEFAULTS):
        raise ValueError('unknown configuration keys')
    c = {**DEFAULTS, **values, **{k: v for k, v in overrides.items() if v is not None}}
    if c['package_size'] != 200:
        raise ValueError('package_size must be 200')
    for k in ('max_products', 'amazoncaptcha_max_operations'):
        if type(c[k]) is not int or c[k] < 1:
            raise ValueError('invalid integer configuration')
    for k in ('images', 'amazoncaptcha', 'continue_once', 'allow_no_sandbox'):
        if type(c[k]) is not bool:
            raise ValueError('invalid boolean configuration')
    if c['amazoncaptcha'] and not c['images']:
        raise ValueError('image CAPTCHA requires images')
    for k in ('download_timeout', 'min_free_gb'):
        if type(c[k]) not in (int, float) or not 0 < c[k] < 10000:
            raise ValueError('invalid timeout or disk reserve')
    u = urlsplit(c['base_url'])
    if (u.scheme not in ('http', 'https') or not u.netloc or u.username or u.password
            or u.path not in ('', '/') or u.query or u.fragment):
        raise ValueError('base_url must be an origin')
    if u.scheme != 'https' and u.hostname not in ('127.0.0.1', 'localhost'):
        raise ValueError('HTTP permitted only for local fixture tests')
    c['base_url'] = c['base_url'].rstrip('/')
    return c


def settings(c, root):
    return Settings({'HW1_SELENIUM_ENABLED': True, 'HW1_BROWSER_HEADLESS': True,
        'HW1_BROWSER_IMAGES': c['images'], 'HW1_CHROME_BINARY': c['chrome_binary'],
        'HW1_CHROMEDRIVER': c['chromedriver'], 'HW1_BROWSER_PROFILE': str(root/'profile'),
        'HW1_BROWSER_NO_SANDBOX': c['allow_no_sandbox'], 'HW1_BROWSER_DISABLE_QUIC': True,
        'HW1_BROWSER_PAGE_LOAD_STRATEGY': 'none', 'HW1_BROWSER_COMMAND_TIMEOUT': 60,
        'HW1_BROWSER_SCRIPT_TIMEOUT': 15, 'DOWNLOAD_TIMEOUT': c['download_timeout'],
        'HW1_SELENIUM_CACHE': str(root/'cache'), 'HW1_BROWSER_MONITOR_DIR': str(root/'telemetry'),
        'HW1_WORKER_ID': c['node_id'], 'HW1_CONTINUE_ONCE': c['continue_once'],
        'HW1_CONTINUE_AUTOMATIC_CLICK': True, 'HW1_AMAZONCAPTCHA_ENABLED': c['amazoncaptcha'],
        'HW1_AMAZONCAPTCHA_MAX_OPERATIONS_PER_WORKER': c['amazoncaptcha_max_operations'],
        # Use Chrome's real default UA: no fixed Windows UA and no identity rotation.
        'USER_AGENT': '', 'HW1_MANUAL_WAIT_SECONDS': 0, 'HW1_BROWSER_OBSERVATION_SECONDS': 0})


def capture_at(root, directory, url, ua):
    capture = PilotCapture(root, directory, url, ua)
    capture.pause_path = root/'PAUSE.json'
    return capture


def wait_for_space(store, c, stopped):
    """Keep the writer alive, seal the tail and consume receipts while offline."""
    reclaim_pending(store)
    reserve = c['min_free_gb'] * 1024**3
    if shutil.disk_usage(store.root).free >= reserve:
        return True
    store.seal(partial=True)
    print(json.dumps({'event': 'waiting_for_disk', 'min_free_gb': c['min_free_gb']}), flush=True)
    while True:
        if stopped or (store.root/'STOP').exists():
            return False
        reclaim_pending(store)
        free = shutil.disk_usage(store.root).free
        if free >= reserve + 256*1024**2:
            store.status('running', stop_reason='disk_space_restored')
            print(json.dumps({'event': 'disk_space_restored', 'free_bytes': free}), flush=True)
            return True
        store.status('waiting_for_disk', stop_reason='disk_reserve_reached', free_bytes=free,
                     resume_free_bytes=int(reserve+256*1024**2))
        time.sleep(5)


def run(c):
    root = Path(c['data']).resolve()
    asins = read_asins(c['input'])
    with single_writer(root):
        store = Store(root, asins, c['node_id'], c['assignment_id'], c['base_url'])
        from collector.memory_observation import sample as memory_sample
        memory_sample(root, 'history_loaded', len(store.records))
        if (root/'PAUSE.json').exists():
            raise ValueError('PAUSE.json exists; use resume after review, then run to continue remaining ASINs')
        if (root/'STOP').exists():
            store.status('stopped', reason='STOP file exists')
            return 0
        store.seal()  # Complete an export interrupted before READY publication.
        completed = {r['asin'] for r in store.records}
        remaining = [a for a in asins[:c['max_products']] if a not in completed]
        if not remaining:
            store.seal(partial=True)
            reclaim_pending(store)
            store.status('finished')
            return 0
        stop = []
        previous = {}
        for sig in (signal.SIGINT, signal.SIGTERM):
            previous[sig] = signal.signal(sig, lambda s, f: stop.append(s))
        host = SimpleNamespace(capture=None)
        transport = SeleniumTransport(SimpleNamespace(settings=settings(c, root), spider=host))
        failure = None
        failure_context = None
        opening_browser = False
        reason = 'assignment_completed'
        try:
            if not wait_for_space(store, c, stop):
                reason = 'operator_stop'
                return 0
            opening_browser = True
            from collector.browser_lifecycle import prepare_profile
            prepare_profile(root)
            transport.open()
            opening_browser = False
            memory_sample(root, 'browser_opened', len(store.records))
            ua = transport.ua_observation.get('value') or transport.driver.execute_script('return navigator.userAgent')
            transport.crawler.settings.set('USER_AGENT', ua, priority='cmdline')
            atomic_json(root/'effective_config.json', {**c, 'browser_version': transport.driver.capabilities.get('browserVersion'),
                'actual_user_agent': ua, 'browser_session': transport.driver.session_id,
                'global_rate_limiter': False, 'database': False, 'started_at': now()})
            # robots fetched once in the same browser/session; product attempts remain separate.
            control = root/'control'
            control.mkdir(exist_ok=True)
            robot = capture_at(control, 'robots_'+uuid.uuid4().hex, c['base_url']+'/dp/'+remaining[0], ua)
            robot.pause_path = root/'PAUSE.json'
            host.capture = robot
            request = Request(c['base_url']+'/robots.txt', meta={'dont_obey_robotstxt': True})
            robot.request_started(request)
            response = transport.process_request(request)
            robot.response_received(response.request, response)
            if not robot.robots or not robot.robots['valid_rules']:
                raise ValueError('robots unavailable or invalid')
            rules = Protego.parse(response.body.decode('utf-8', errors='replace'))
            robots_record = robot.robots
            for asin in remaining:
                if stop or (root/'STOP').exists():
                    reason = 'operator_stop'
                    break
                if (root/'PAUSE.json').exists():
                    reason = 'source_paused'
                    break
                if not wait_for_space(store, c, stop):
                    reason = 'operator_stop'
                    break
                cap = capture_at(root/'captures', uuid.uuid4().hex, c['base_url']+'/dp/'+asin, ua)
                cap.pause_path = root/'PAUSE.json'
                cap.attempt_id = cap.run_dir.name  # Local identifier, never a PostgreSQL primary key.
                cap.product_dispatched = False
                atomic_json(cap.run_dir/'STARTED.json', {'asin': asin, 'started_at': now(), 'capture_id': cap.run_dir.name})
                shutil.copyfile(robots_record['storage_path'], cap.run_dir/'robots.body.gz')
                cap.robots = {**robots_record, 'storage_path': str(cap.run_dir/'robots.body.gz'),
                    'target_url': cap.target_url, 'allowed_for_target': rules.can_fetch(cap.target_url, ua)}
                host.capture = cap
                fatal = False
                if not cap.robots['allowed_for_target']:
                    identity = {'page_kind': 'robots', 'outcome': 'robots_forbidden', 'reason': 'robots_disallow'}
                    cap.pause('robots_disallow')
                else:
                    request = Request(cap.target_url, meta={'asin': asin, 'dont_retry': True})
                    cap.request_started(request)
                    try:
                        response = transport.process_request(request)
                        cap.response_received(response.request, response)
                        identity = detect.inspect(response)
                        if urlsplit(response.url).netloc != cap.origin:
                            from collector.core.utils.japan_redirect import classify_japan_redirect
                            regional = classify_japan_redirect(response, cap.origin, identity)
                            identity = regional or {'page_kind': 'identity_mismatch', 'outcome': 'identity_mismatch',
                                'reason': 'redirect_outside_selected_source'}
                            if not regional:
                                cap.pause('redirect_outside_selected_source')
                        if identity['page_kind'] in ('blocked', 'login'):
                            cap.pause('restricted_or_login_response')
                    except OSError as exc:
                        # Known browser network failures are skippable; filesystem errors are not.
                        from collector.core.browser import BrowserStatusUnavailable
                        if not isinstance(exc, (BrowserStatusUnavailable, TimeoutError)):
                            raise
                        identity = {'outcome': 'timeout' if isinstance(exc, TimeoutError) else 'network_error', 'page_kind': 'network_error',
                            'reason': type(exc).__name__, 'known_http_status': getattr(exc, 'http_status', None),
                            'known_final_url': getattr(exc, 'final_url', None)}
                    except Exception as exc:
                        transient = isinstance(exc, TimeoutError) or type(exc).__name__ == 'TimeoutException'
                        identity = {'outcome': 'timeout' if transient else 'browser_error', 'page_kind': 'error',
                            'reason': type(exc).__name__, 'known_http_status': getattr(exc, 'http_status', None),
                            'known_final_url': getattr(exc, 'final_url', None)}
                        fatal = not transient
                        if fatal:
                            cap.pause('browser_error_requires_review')
                record = store.finish(cap, asin, identity)
                if len(store.records) % 200 == 0:
                    memory_sample(root, 'capture_boundary', len(store.records))
                print(json.dumps({'event': 'capture_complete', 'sequence': record['sequence'],
                    'asin': asin, 'outcome': record['outcome'], 'completed': len(store.records)}), flush=True)
                if fatal or (root/'PAUSE.json').exists():
                    reason = 'source_paused'
                    break
            store.seal(partial=True)
            reclaim_pending(store)
        except BaseException as exc:
            failure = type(exc).__name__
            failure_context = error_context(exc, root if opening_browser else None, browser_start=opening_browser)
            print(json.dumps({'event': 'runtime_error', **failure_context}), file=sys.stderr, flush=True)
            reason = 'runtime_failure'
            store.seal(partial=True)
            raise
        finally:
            try:
                transport.close()
            finally:
                state = ('failed' if failure else 'paused' if (root/'PAUSE.json').exists()
                         else 'stopped' if reason in ('operator_stop', 'disk_reserve_reached') else 'finished')
                store.status(state,
                    stop_reason=reason, error_type=failure, error_context=failure_context)
                print(json.dumps({'event': 'run_finished', 'state': state,
                    'stop_reason': reason, 'completed': len(store.records),
                    'error_type': failure}), flush=True)
                for sig, handler in previous.items():
                    signal.signal(sig, handler)
        return 2 if (root/'PAUSE.json').exists() else 0


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('action', choices=('run', 'supervise', 'check', 'status', 'verify', 'recover', 'resume', 'selftest', 'reclaim'),
                   help='resume archives PAUSE/STOP without website requests; run starts remaining work')
    p.add_argument('--config')
    for key in ('input', 'data', 'node_id', 'assignment_id', 'base_url', 'chrome_binary', 'chromedriver'):
        p.add_argument('--'+key.replace('_', '-'))
    p.add_argument('--max-products', type=int)
    p.add_argument('--cooldown-seconds', type=int, default=300,
                   help='supervise: wait this many seconds after a sealed fatal ASIN (default 300)')
    args = vars(p.parse_args())
    action, path = args.pop('action'), args.pop('config')
    cooldown_seconds = args.pop('cooldown_seconds')
    try:
        c = config(path, args)
        if action == 'run':
            return run(c)
        if action == 'supervise':
            from collector.supervisor import supervise
            return supervise(c, cooldown_seconds)
        if action == 'reclaim':
            from collector.reclaim import submit
            print(json.dumps(submit(c, json.load(sys.stdin), wait_seconds=15)), flush=True)
            return 0
        if action == 'check':
            values = read_asins(c['input'])
            print(json.dumps({'valid': True, 'input_count': len(values), 'selected': min(len(values), c['max_products']),
                'package_size': 200, 'database': False, 'global_rate_limiter': False, 'config': c}, ensure_ascii=False))
        elif action == 'status':
            print((Path(c['data'])/'status.json').read_text('utf-8'))
        elif action == 'verify':
            root = Path(c['data']).resolve()
            with single_writer(root):
                store = Store(root, read_asins(c['input']), c['node_id'], c['assignment_id'], c['base_url'])
                reports = [store.reclaimed[p.parent.name]['manifest'] if p.parent.name in store.reclaimed
                           else verify_bundle(p.parent) for p in sorted(root.glob('exports/*/READY.json'))]
            if not reports:
                raise ValueError('no sealed bundles found')
            ids = [i for r in reports for i in r['capture_ids']]
            if len(ids) != len(set(ids)):
                raise ValueError('duplicate capture across bundles')
            print(json.dumps({'valid': True, 'bundles': len(reports), 'records': len(ids),
                'counts': [r['record_count'] for r in reports], 'reclaimed_bundles': len(store.reclaimed)}))
        elif action == 'recover':
            root = Path(c['data']).resolve()
            with single_writer(root):
                store = Store(root, read_asins(c['input']), c['node_id'], c['assignment_id'],
                    c['base_url'], allow_incomplete=True)
                print(json.dumps({'recovered': store.recover(), 'website_requests': 0}))
        elif action == 'resume':
            root = Path(c['data']).resolve()
            if not (root/'assignment.json').is_file():
                raise ValueError('resume requires an existing assignment data directory')
            with single_writer(root):
                store = Store(root, read_asins(c['input']), c['node_id'], c['assignment_id'], c['base_url'])
                if shutil.disk_usage(root).free < c['min_free_gb'] * 1024**3:
                    raise ValueError('disk reserve reached; pause/stop retained')
                print(json.dumps(store.resume()), flush=True)
        else:
            from collector.selftest import main as selftest
            return selftest(c)
        return 0
    except Exception as exc:
        # Config/state messages are controlled; never expose browser response/cookie data.
        print(json.dumps({**error_context(exc), 'detail': str(exc) if isinstance(exc, ValueError) else None}), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
