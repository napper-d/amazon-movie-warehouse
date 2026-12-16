"""Keep Windows awake only while the current full extraction owns its run lock."""
import ctypes
import argparse
import datetime as dt
import json
import msvcrt
import os
from pathlib import Path
import time

import psutil

WORK = Path(__file__).resolve().parents[1] / 'output' / 'full_v6'
STATUS = WORK / 'awake_status.json'


def status(state, **extra):
    temp = STATUS.with_suffix('.tmp')
    temp.write_text(json.dumps(dict(state=state, pid=os.getpid(),
        at=dt.datetime.now().astimezone().isoformat(), **extra), indent=2), encoding='utf-8')
    os.replace(temp, STATUS)


def main():
    # Windows releases this file lock even if this helper is forcibly terminated.
    with (WORK / 'awake_guard.lock').open('a+b') as guard:
        guard.seek(0)
        if not guard.read(1):
            guard.write(b'0')
            guard.flush()
        guard.seek(0)
        try:
            msvcrt.locking(guard.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            return  # Another guard already owns the request.
        run_lock = WORK / 'active.lock'
        if not run_lock.exists():
            status('inactive', reason='no_running_task')
            return
        original = run_lock.read_text(encoding='utf-8')
        owner = json.loads(original)
        process = psutil.Process(owner['pid'])
        if process.name().lower() not in ('java.exe', 'javaw.exe') or abs(process.create_time() - owner['created']) > 5:
            status('inactive', reason='run_owner_mismatch')
            return
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        request = kernel.SetThreadExecutionState
        request.argtypes = [ctypes.c_uint32]
        request.restype = ctypes.c_uint32
        # System required only: let the display follow the usual screen timeout.
        if not request(0x80000001):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            status('active', spoon_pid=owner['pid'])
            while process.is_running() and run_lock.exists():
                if run_lock.read_text(encoding='utf-8') != original:
                    break
                time.sleep(15)
        finally:
            request(0x80000000)
            status('stopped', reason='task_finished_or_spoon_closed')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--work', type=Path, default=WORK)
    args = parser.parse_args()
    WORK = args.work.resolve()
    STATUS = WORK / 'awake_status.json'
    try:
        main()
    except Exception as error:
        status('error', error_type=type(error).__name__)
