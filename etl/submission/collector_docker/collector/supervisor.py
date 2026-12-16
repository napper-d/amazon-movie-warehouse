"""Skip sealed failures, cool down, then launch a fresh acquisition process."""
import datetime as dt
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time

from collector.core.utils.live_capture import atomic_json, now
from collector.storage import Store, digest, read_asins, single_writer

RESTARTABLE = {
    'restricted_or_login_response': 'restricted_access',
    'browser_error_requires_review': 'browser_error',
    'redirect_outside_selected_source': 'identity_mismatch',
    'robots_disallow': 'robots_forbidden',
}


def emit(**data):
    print(json.dumps(data), flush=True)


def utcnow():
    return dt.datetime.now(dt.timezone.utc)


def cool_down(c, seconds, stopped):
    """Hold the data lock while checking, waiting and archiving the exact pause.

    No website requests here. A failed attempt must already have COMPLETE and
    a sealed, verified bundle before it can be skipped. Source-wide failures
    with no completed ASIN are left for manual recovery.
    """
    root = Path(c['data']).resolve()
    with single_writer(root):
        store = Store(root, read_asins(c['input']), c['node_id'], c['assignment_id'], c['base_url'])
        if stopped or (root/'STOP').exists():
            store.status('stopped', stop_reason='operator_stop')
            return False
        pause_file = root/'PAUSE.json'
        pause = json.loads(pause_file.read_text('utf-8'))
        record = store.records[-1] if store.records else None
        expected = RESTARTABLE.get(pause.get('reason'))
        capture_id = Path(pause.get('run_dir', '')).name
        if (not record or expected is None or record['outcome'] != expected
                or record['capture_id'] != capture_id):
            raise ValueError('pause has no matching completed skippable ASIN; manual recovery required')
        # Reject an interrupted export rather than dropping the failed attempt.
        if record['capture_id'] not in store.exported:
            raise ValueError('failed ASIN is not sealed; manual recovery required')
        completed = {r['asin'] for r in store.records}
        remaining = [a for a in store.assignment['asins'][:c['max_products']] if a not in completed]
        pause_hash = digest(pause_file)
        schedule_file = root/'AUTO_RESTART.json'
        if schedule_file.exists():
            schedule = json.loads(schedule_file.read_text('utf-8'))
            if (schedule['capture_id'] != capture_id or schedule['pause_sha256'] != pause_hash
                    or schedule['assignment_id'] != c['assignment_id']):
                raise ValueError('cooldown schedule does not match current pause')
        else:
            schedule = {'event': 'cooldown_started', 'scheduled_at': now(),
                        'assignment_id': c['assignment_id'], 'capture_id': capture_id,
                        'skipped_asin': record['asin'], 'reason': pause['reason'],
                        'pause_sha256': pause_hash, 'cooldown_seconds': seconds,
                        'restart_at': (utcnow()+dt.timedelta(seconds=seconds)).isoformat()}
            atomic_json(schedule_file, schedule)
        deadline = dt.datetime.fromisoformat(schedule['restart_at'])
        if deadline.tzinfo is None:
            raise ValueError('cooldown deadline must include timezone')
        if remaining:
            store.status('cooldown', stop_reason=pause['reason'], next_restart_at=schedule['restart_at'],
                         cooldown_seconds=schedule['cooldown_seconds'], skipped_asin=record['asin'])
            emit(**schedule)
            while (delay := (deadline-utcnow()).total_seconds()) > 0:
                if stopped or (root/'STOP').exists():
                    store.status('stopped', stop_reason='operator_stop')
                    emit(event='automatic_restart_cancelled', reason='operator_stop')
                    return False
                from collector.reclaim import process
                process(store)
                time.sleep(min(1, delay))
        if stopped or (root/'STOP').exists():
            store.status('stopped', stop_reason='operator_stop')
            return False
        from collector.cli import wait_for_space
        if not wait_for_space(store, c, stopped):
            store.status('stopped', stop_reason='operator_stop')
            return False
        if digest(pause_file) != pause_hash:
            raise ValueError('pause changed during cooldown; automatic restart cancelled')
        report = store.resume(automatic=True)
        emit(event='automatic_restart', skipped_asin=record['asin'], next_asin=remaining[0] if remaining else None,
             history=report['history'])
        if not remaining:
            store.status('finished', stop_reason='assignment_completed')
        return bool(remaining)


def supervise(c, cooldown_seconds=300):
    """The container stays alive; each restart gets a fresh Python/Chrome process."""
    if type(cooldown_seconds) is not int or not 1 <= cooldown_seconds <= 86400:
        raise ValueError('cooldown_seconds must be an integer from 1 to 86400')
    root = Path(c['data']).resolve()
    stopped, previous = [], {}
    child = None
    def stop(sig, frame):
        stopped.append(sig)
        if child is not None and child.poll() is None:
            child.send_signal(sig)
    # Separate lock prevents two supervisors even while a worker owns data lock.
    with single_writer(root/'supervisor'):
        for sig in (signal.SIGINT, signal.SIGTERM):
            previous[sig] = signal.signal(sig, stop)
        try:
            worker_config = root/'supervisor'/'worker_config.json'
            atomic_json(worker_config, c)
            atomic_json(root/'supervisor'/'policy.json', {'cooldown_seconds': cooldown_seconds,
                        'restartable_reasons': RESTARTABLE, 'enabled_at': now()})
            emit(event='supervisor_started', cooldown_seconds=cooldown_seconds)
            while not stopped:
                if (root/'STOP').exists():
                    with single_writer(root):
                        store = Store(root, read_asins(c['input']), c['node_id'], c['assignment_id'], c['base_url'])
                        store.status('stopped', stop_reason='operator_stop')
                    return 0
                if (root/'PAUSE.json').exists():
                    if not cool_down(c, cooldown_seconds, stopped):
                        return 0
                if stopped:
                    return 0
                child = subprocess.Popen([sys.executable, '-m', 'collector.cli', 'run', '--config', str(worker_config)],
                                         **({'start_new_session': True} if os.name == 'posix' else {}))
                if stopped and child.poll() is None:
                    child.send_signal(stopped[-1])
                code = child.wait()
                if os.name == 'posix':
                    from collector.browser_lifecycle import finish_worker_group
                    finish_worker_group(child.pid)
                child = None
                if stopped:
                    return 0
                if code != 2:
                    with single_writer(root):
                        store = Store(root, read_asins(c['input']), c['node_id'], c['assignment_id'], c['base_url'])
                        from collector.reclaim import process
                        process(store)
                    emit(event='supervisor_finished', worker_exit_code=code)
                    return code
                if not (root/'PAUSE.json').exists():
                    raise ValueError('worker returned paused without PAUSE.json')
            return 0
        finally:
            for sig, handler in previous.items():
                signal.signal(sig, handler)
