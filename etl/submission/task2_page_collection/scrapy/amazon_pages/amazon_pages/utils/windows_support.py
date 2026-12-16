"""Windows process identity and narrowly owned database-supervisor recovery."""
import ctypes
from ctypes import wintypes
from datetime import datetime
import hashlib
import json
from pathlib import Path
import time
import uuid


def process_identity(pid):
    """PID + executable + creation time. Access denial is not proof of exit."""
    api = ctypes.WinDLL('kernel32', use_last_error=True)
    api.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    api.OpenProcess.restype = wintypes.HANDLE
    api.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = api.OpenProcess(0x1000, False, int(pid))
    if not handle:
        if ctypes.get_last_error() in (87, 1168):
            return None
        raise OSError('process_identity_unavailable')
    try:
        code = wintypes.DWORD()
        api.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        if not api.GetExitCodeProcess(handle, ctypes.byref(code)):
            raise OSError('process_exit_state_unavailable')
        if code.value != 259:
            return None
        size = wintypes.DWORD(32768)
        name = ctypes.create_unicode_buffer(size.value)
        api.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                                  wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
        if not api.QueryFullProcessImageNameW(handle, 0, name, ctypes.byref(size)):
            raise OSError('process_executable_unavailable')
        fields = [wintypes.FILETIME() for _ in range(4)]
        api.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
        if not api.GetProcessTimes(handle, *(ctypes.byref(v) for v in fields)):
            raise OSError('process_creation_time_unavailable')
        ticks = fields[0].dwLowDateTime + (fields[0].dwHighDateTime << 32)
        return {'pid': int(pid), 'executable': str(Path(name.value).resolve()),
                'created_epoch': ticks / 10000000 - 11644473600}
    finally:
        api.CloseHandle(handle)


def verified_orphan(runtime, config):
    """Accept only the original cluster/process recorded by this project's supervisor."""
    root = runtime.ROOT / 'output/windows_runtime'
    state_file = root / 'database.status.json'
    state = json.loads(state_file.read_text(encoding='utf-8'))
    folder = Path(state['log_dir']).resolve()
    if (not runtime.inside(folder, root/'database') or folder.parent != (root/'database').resolve()
            or not runtime.re.fullmatch(r'[0-9a-f]{32}', folder.name)):
        raise ValueError('database_record_ownership_unverified')
    if process_identity(state['pid']) is not None:
        raise ValueError('previous_database_supervisor_still_alive')
    # Read only the first four lines; later pid-file lines can use a local encoding.
    lines = (runtime.local_path(config.postgres_data)/'postmaster.pid').read_bytes().splitlines()
    pid, directory, epoch, port = int(lines[0]), lines[1].decode('utf-8'), int(lines[2]), int(lines[3])
    if (pid != state['postgres_pid'] or Path(directory).resolve() != runtime.local_path(config.postgres_data)
            or port != config.postgres_port):
        raise ValueError('database_cluster_identity_changed')
    identity = process_identity(pid)
    if (identity is None or Path(identity['executable']) != runtime.local_path(config.postgres_bin)/'postgres.exe'
            or abs(identity['created_epoch']-epoch) > 3):
        raise ValueError('database_process_identity_changed')
    expected = state.get('postgres_identity')
    if expected:
        if identity != expected:
            raise ValueError('database_pid_reused')
    elif abs(datetime.fromisoformat(state['started_at']).timestamp()-identity['created_epoch']) > 60:
        raise ValueError('legacy_database_start_time_unverified')
    return {'identity': identity, 'old_supervisor_pid': state['pid'], 'old_token': folder.name,
            'state_sha256': hashlib.sha256(state_file.read_bytes()).hexdigest()}


def prepare_adoption(runtime, config):
    """Archive only a verified stale ownership lock; never stop or restart PostgreSQL."""
    root = runtime.ROOT / 'output/windows_runtime'
    proof = verified_orphan(runtime, config)
    lock = root/'database_process.lock'
    if lock.exists() and lock.read_text(encoding='utf-8').strip() != proof['old_token']:
        raise ValueError('database_lock_owner_changed')
    audit = root/'database_recovery'/uuid.uuid4().hex
    audit.mkdir(parents=True)
    runtime.atomic(audit/'review.json', {**proof, 'at': runtime.now(),
        'previous_status': json.loads((root/'database.status.json').read_text(encoding='utf-8')),
        'action': 'adopt_existing_database_without_restart', 'postgres_restarted': False})
    # Recheck immediately before the only filesystem mutation to the old lock.
    if verified_orphan(runtime, config) != proof:
        raise ValueError('database_identity_changed_during_review')
    if lock.exists():
        if lock.read_text(encoding='utf-8').strip() != proof['old_token']:
            raise ValueError('database_lock_owner_changed')
        lock.replace(audit/'previous_database_process.lock')
    return proof


def prepare_stopped_lock(runtime, config):
    root = runtime.ROOT/'output/windows_runtime'
    lock = root/'database_process.lock'
    if not lock.exists():
        return
    state = json.loads((root/'database.status.json').read_text(encoding='utf-8'))
    folder = Path(state['log_dir']).resolve()
    if (folder.parent != (root/'database').resolve() or not runtime.re.fullmatch(r'[0-9a-f]{32}',folder.name)
            or process_identity(state['pid']) is not None
            or process_identity(state['postgres_pid']) is not None
            or lock.read_text(encoding='utf-8').strip() != folder.name
            or runtime.postgres_running(config)):
        raise ValueError('stopped_database_lock_not_owned')
    audit = root/'database_recovery'/uuid.uuid4().hex
    audit.mkdir(parents=True)
    runtime.atomic(audit/'review.json', {'action':'archive_stopped_owned_database_lock',
        'at':runtime.now(),'previous_status':state})
    if lock.read_text(encoding='utf-8').strip() != folder.name:
        raise ValueError('database_lock_owner_changed')
    lock.replace(audit/'previous_database_process.lock')


def wait_existing(identity, record, state_file, runtime):
    """Monitor an adopted process without claiming it is a Popen child."""
    last = 0
    while True:
        current = process_identity(identity['pid'])
        if current != identity:
            return 1  # Exit reason unknown; use the existing finite recovery policy.
        if time.monotonic()-last >= 10:
            record['heartbeat_at'] = runtime.now()
            runtime.atomic(state_file, record)
            last = time.monotonic()
        time.sleep(1)


def wait_child(child, record, state_file, runtime):
    if not hasattr(child,'poll'):  # Small deterministic process doubles in unit tests.
        return child.wait()
    identity = process_identity(child.pid)
    if identity is not None:
        record['postgres_identity'] = identity
    last = 0
    while child.poll() is None:
        if time.monotonic()-last >= 10:
            record['heartbeat_at'] = runtime.now()
            runtime.atomic(state_file,record)
            last = time.monotonic()
        time.sleep(1)
    return child.wait()
