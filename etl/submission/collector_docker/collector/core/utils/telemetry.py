"""Browser stage timings only; system and process resource sampling was removed."""
from contextlib import contextmanager
from datetime import datetime, timezone
from functools import wraps
import json
import os
from pathlib import Path
import time
import uuid
from collector.core.utils.state_io import replace_file



def now():
    return datetime.now(timezone.utc).isoformat()


def write_latest(path, value):
    """Single attempt, no fsync/retry; never change acquisition on diagnostic failure."""
    path = Path(path)
    temp = path.with_name(path.name+'.'+uuid.uuid4().hex+'.tmp')
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')
        replace_file(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def append_event(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a', encoding='utf-8') as stream:
        stream.write(json.dumps(value, ensure_ascii=False)+'\n')


class BrowserStages:
    def __init__(self, directory=None, worker=None):
        self.directory = Path(directory) if directory else None
        self.worker = worker
        self.stack = []
        self.write_errors = 0

    def state(self, **details):
        if self.directory is None:
            return
        try:
            write_latest(self.directory/'browser_state.json',
                {'at': now(), 'pid': os.getpid(), 'worker': self.worker,
                 'diagnostic_write_errors': self.write_errors, **details})
        except Exception:
            self.write_errors += 1

    @contextmanager
    def stage(self, name, request=None, capture=None):
        if self.directory is None:
            yield
            return
        began = time.monotonic()
        item = {'stage': name, 'started_at': now(), 'started_monotonic': began,
                'attempt_id': getattr(capture, 'attempt_id', None),
                'asin': getattr(request, 'meta', {}).get('asin')}
        self.stack.append(item)
        self.state(state='busy', **item)
        error = None
        try:
            yield
        except BaseException as exc:
            error = type(exc).__name__
            raise
        finally:
            event = {'event': 'browser_stage', 'at': now(), 'pid': os.getpid(),
                     'worker': self.worker, **item, 'seconds': round(time.monotonic()-began, 6),
                     'error_type': error}
            try:
                append_event(self.directory/'browser_stages.jsonl', event)
                if request is not None:
                    timings = request.meta.setdefault('browser_stage_timings', [])
                    if len(timings) < 64:
                        timings.append({k:event[k] for k in ('stage','seconds','error_type')})
            except Exception:
                self.write_errors += 1
            self.stack.pop()
            self.state(state='busy' if self.stack else 'idle',
                       **(self.stack[-1] if self.stack else {'stage': 'idle'}))


def observed_stage(name):
    """Instrument an existing transport method without issuing extra driver calls."""
    def decorate(method):
        @wraps(method)
        def call(self, *args, **kwargs):
            request = args[0] if args and hasattr(args[0], 'meta') else None
            if request is not None and hasattr(request, 'request'):
                request = request.request
            with self.stage(name, request):
                return method(self, *args, **kwargs)
        return call
    return decorate
