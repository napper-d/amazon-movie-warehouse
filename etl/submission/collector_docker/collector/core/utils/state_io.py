"""Read atomically published state without blocking Windows rename/replacement."""
from functools import lru_cache
import json
import os
from pathlib import Path
import time
import uuid


@lru_cache(maxsize=1)
def _windows_file_api():
    import ctypes
    from ctypes import wintypes
    library = ctypes.WinDLL('kernel32', use_last_error=True)
    create = library.CreateFileW
    create.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                       wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    create.restype = wintypes.HANDLE
    close = library.CloseHandle
    close.argtypes = (wintypes.HANDLE,)
    close.restype = wintypes.BOOL
    return create, close


def open_shared(path):
    """Binary read handle sharing READ/WRITE/DELETE; never delete on close."""
    path = Path(path)
    if os.name != 'nt':
        return path.open('rb')
    import ctypes
    import msvcrt
    from ctypes import wintypes
    create, close = _windows_file_api()
    # GENERIC_READ, FILE_SHARE_READ|WRITE|DELETE, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL.
    handle = create(str(path.resolve()), 0x80000000, 0x7, None, 3, 0x80, None)
    if handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except BaseException:
        close(handle)
        raise
    try:
        return os.fdopen(fd, 'rb')
    except BaseException:
        os.close(fd)
        raise


def read_json(path):
    # ReplaceFileW can expose a very brief missing-name window. Bound the
    # observation retry; a genuinely missing file remains missing to callers.
    for attempt in range(5):
        try:
            with open_shared(path) as stream:
                return json.loads(stream.read().decode('utf-8-sig'))
        except OSError as error:
            transient = isinstance(error, FileNotFoundError) or (
                isinstance(error, PermissionError) and getattr(error, 'winerror', None) in (5,32,33))
            if not transient or attempt == 4:
                raise
            time.sleep((.01,.03,.1,.2)[attempt])


@lru_cache(maxsize=1)
def _windows_replace_api():
    import ctypes
    from ctypes import wintypes
    replace = ctypes.WinDLL('kernel32', use_last_error=True).ReplaceFileW
    replace.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR,
                        wintypes.DWORD, wintypes.LPVOID, wintypes.LPVOID)
    replace.restype = wintypes.BOOL
    return replace


def replace_file(source, destination):
    """Keep atomic replacement; use Windows replacement API for compatible open readers."""
    try:
        os.replace(source, destination)
    except PermissionError as original:
        if (os.name != 'nt' or getattr(original, 'winerror', None) not in (5,32,33)
                or not Path(destination).is_file()):
            raise
        import ctypes
        # MoveFileEx (os.replace) may reject an open destination even when
        # DELETE is shared. ReplaceFileW supports the shared-read case.
        backup = Path(destination).with_name(Path(destination).name+'.'+uuid.uuid4().hex+'.replace-backup')
        if _windows_replace_api()(str(Path(destination).resolve()),str(Path(source).resolve()),
                                  str(backup.resolve()),0,None,None):
            try:
                backup.unlink(missing_ok=True)
            except OSError:
                # Published bytes already succeeded. Keep an old diagnostic
                # copy if another reader still prevents its removal.
                pass
            return
        original.windows_replace_error = ctypes.get_last_error()
        # Some ReplaceFile errors may move the old file to its backup name.
        # Restore only a missing destination; never overwrite published bytes.
        if backup.exists() and not Path(destination).exists():
            try:
                os.replace(backup,destination)
            except OSError as restore_error:
                original.windows_restore_error = type(restore_error).__name__
        if backup.exists():
            original.windows_replace_backup = str(backup)
        raise original from None


def completed_chunk(chunk, returncode, targets):
    """An exited process with stale progress is a failure, never still 'running'."""
    chunk = Path(chunk)
    fault = None
    try:
        value = read_json(chunk/'collection.json')
        if not isinstance(value, dict) or not isinstance(value.get('results'), list):
            raise ValueError('invalid_collection_shape')
        archived = value.get('archived_chunks', 0)
        if type(archived) is not int or not 0 <= archived <= 253059:
            raise ValueError('invalid_collection_archive_count')
        if archived:
            collections = [read_json(chunk/'collections'/f'chunk_{i:05d}.json')
                           for i in range(1, archived+1)] + [value]
            value = dict(value)
            for key in ('results', 'deferred_asins', 'japan_redirect_asins', 'identity_mismatch_asins'):
                if any(not isinstance(part.get(key, []), list) for part in collections):
                    raise ValueError('invalid_collection_archive_shape')
                value[key] = [entry for part in collections for entry in part.get(key, [])]
        if 'completed_attempts' in value and value['completed_attempts'] != len(value['results']):
            raise ValueError('collection_attempt_count_mismatch')
    except (OSError, ValueError, TypeError) as exc:
        value = {'results': [], 'stop_reason': 'worker_collection_unreadable',
                 'collection_error_type': type(exc).__name__}
    reported = value.get('stop_reason')
    reason = reported
    try:
        if not (chunk/'worker_failure.json').is_file():
            raise FileNotFoundError
        fault = read_json(chunk/'worker_failure.json')
        if not isinstance(fault, dict) or not isinstance(fault.get('reason'), str):
            raise ValueError('invalid_failure_record')
        reason = fault['reason']
    except FileNotFoundError:
        pass
    except (OSError, ValueError, TypeError) as exc:
        reason = 'worker_failure_record_unreadable'
        fault = {'error_type': type(exc).__name__}
    if not reason or reason in ('starting', 'running', 'one_transient_retry_pending'):
        reason = 'worker_exited_without_terminal_state'
    if returncode and reason == 'selected_products_completed':
        reason = 'worker_process_failed'
    if reason == 'selected_products_completed':
        completed = {entry.get('asin') for entry in value['results'] if isinstance(entry, dict)}
        if not set(targets).issubset(completed):
            reason = 'worker_exited_with_incomplete_targets'
    return value, reason, fault
