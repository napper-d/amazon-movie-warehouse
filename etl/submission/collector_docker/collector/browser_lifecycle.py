"""Linux worker process-group cleanup and conservative stale profile-lock archival."""
import json
import os
from pathlib import Path
import signal
import time
import uuid


def group_members(group):
    members = []
    for entry in Path('/proc').iterdir():
        if not entry.name.isdigit():
            continue
        try:
            fields = (entry/'stat').read_text().rsplit(')', 1)[1].split()
            # Include descendants that create their own process group in this session.
            if fields[0] != 'Z' and int(fields[3]) == group:
                members.append(int(entry.name))
        except (OSError, ValueError, IndexError):
            continue
    return members


def finish_worker_group(group):
    """Called after wait() for a worker launched in its own session; never our group."""
    if os.name != 'posix':
        return
    if group <= 1 or group in (os.getpgrp(), os.getsid(0)):
        raise ValueError('refusing to clean supervisor process group')
    for sig, timeout in ((signal.SIGTERM, 5), (signal.SIGKILL, 5)):
        if not group_members(group):
            return
        for pid in group_members(group):
            try:
                if os.getsid(pid) == group:
                    os.kill(pid, sig)
            except ProcessLookupError:
                continue
        deadline = time.monotonic()+timeout
        while group_members(group) and time.monotonic() < deadline:
            time.sleep(.1)
    if group_members(group):
        raise ValueError('previous browser worker group did not exit')


def prepare_profile(root):
    """Must hold the assignment data lock. Archive locks only with no profile owner."""
    if os.name != 'posix':
        return
    profile = (Path(root)/'profile').resolve()
    expected = '--user-data-dir='+str(profile)
    for entry in Path('/proc').iterdir():
        if not entry.name.isdigit():
            continue
        try:
            args = (entry/'cmdline').read_bytes().decode(errors='replace').split('\0')
        except FileNotFoundError:
            continue
        if expected in args:
            raise ValueError('browser profile still has a live owner; refusing to remove locks')
    paths = [profile/name for name in ('SingletonLock','SingletonCookie','SingletonSocket')]
    paths = [p for p in paths if p.exists() or p.is_symlink()]
    if not paths:
        return
    backup = Path(root)/'browser-lock-backups'/uuid.uuid4().hex
    backup.mkdir(parents=True)
    for path in paths:
        path.rename(backup/path.name)
    print(json.dumps({'event':'stale_browser_locks_archived','backup':str(backup),
                      'files':[p.name for p in paths]}), flush=True)
