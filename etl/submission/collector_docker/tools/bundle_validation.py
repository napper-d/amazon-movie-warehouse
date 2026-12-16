"""Reuse verified immutable bytes in memory and, optionally, across local runs."""
import copy
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import stat
import tarfile
import time

from collector.storage import safe_file, verify_bundle
from tools.validation_records import ValidationRecords, fingerprint


# Bump only when integrity/identity/publication rules change, not for IO or
# scheduling edits. Legacy policies are bound to the equivalent rules version.
VALIDATION_RULES_VERSION = 1
LEGACY_RULE_POLICIES = {1: (
    'fd6b4f5b7cf1a05ae5b9a4965f1990646b73d9b6e5cf01be72a93507fa94a779',
    '6ab5411f933c884856ff8ea9a86d95333b897be50181f1ebb723722acfce5d44',
)}


if os.name == 'nt':
    # Bind once, rather than constructing a DLL wrapper and structure for every
    # file in every snapshot. Handles and output buffers remain per invocation.
    import ctypes
    from ctypes import wintypes
    class BasicInfo(ctypes.Structure):
        _fields_ = [('creation',ctypes.c_longlong),('access',ctypes.c_longlong),
                    ('write',ctypes.c_longlong),('change',ctypes.c_longlong),('attributes',wintypes.DWORD)]
    _kernel = ctypes.WinDLL('kernel32',use_last_error=True)
    _kernel.CreateFileW.argtypes = [wintypes.LPCWSTR,wintypes.DWORD,wintypes.DWORD,
                                  ctypes.c_void_p,wintypes.DWORD,wintypes.DWORD,wintypes.HANDLE]
    _kernel.CreateFileW.restype = wintypes.HANDLE
    _kernel.GetFileInformationByHandleEx.argtypes = [wintypes.HANDLE,ctypes.c_int,ctypes.c_void_p,wintypes.DWORD]
    _kernel.CloseHandle.argtypes = [wintypes.HANDLE]


def checked_archive_paths(destination, names):
    """Validate each parent once per scan; never reuse directory checks across scans."""
    destination = Path(destination).absolute()
    checked = set()
    result = []
    def directory(path):
        if path in checked:
            return
        info = path.lstat()
        if (not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode)
                or getattr(info,'st_file_attributes',0) & 0x400):
            raise ValueError('archive directory must not be a symlink or reparse point')
        checked.add(path)
    directory(destination)
    for name in names:
        relative = PurePosixPath(name)
        if not name or relative.is_absolute() or '..' in relative.parts or '\\' in name or ':' in name:
            raise ValueError('unsafe bundle path')
        parent = destination
        for component in relative.parts[:-1]:
            parent = parent/component
            directory(parent)
        result.append((name,destination.joinpath(*relative.parts)))
    return result


def file_stamp(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError('verified file must remain a regular file')
    change = info.st_ctime_ns
    if os.name == 'nt':
        # Windows st_ctime is creation time. NTFS ChangeTime detects replacement
        # or writes even when a tool restores the previous size and mtime.
        handle = _kernel.CreateFileW(str(path),0x80,7,None,3,0,None)
        if handle == ctypes.c_void_p(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            basic = BasicInfo()
            if not _kernel.GetFileInformationByHandleEx(handle,0,ctypes.byref(basic),ctypes.sizeof(basic)):
                raise ctypes.WinError(ctypes.get_last_error())
            change = basic.change
        finally:
            _kernel.CloseHandle(handle)
    return (info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns,change)


class BundleValidation:
    """Full SHA/member/body checks, with bounded reuse of unchanged local files."""
    def __init__(self,cache_dir=None,*,force_full=False,max_age=7*86400,clock=time.time):
        self.bundles = {}
        self.archives = {}
        self.full_checks = 0
        self.cache_hits = 0
        self.persistent_bundle_hits = 0
        self.persistent_archive_hits = 0
        self.force_full,self.clock = force_full,clock
        self.records_cache = None
        self.compatible_caches = []
        if cache_dir is not None:
            policy=fingerprint(dict(kind='bundle-and-archive-integrity',rules_version=VALIDATION_RULES_VERSION))
            self.records_cache=ValidationRecords(cache_dir,policy,max_age=max_age,clock=clock)
            # Reuse only reviewed equivalent predecessors, preserving their age.
            self.compatible_caches=[ValidationRecords(cache_dir,old,max_age=max_age,clock=clock)
                for old in LEGACY_RULE_POLICIES.get(VALIDATION_RULES_VERSION,())]

    def _saved_record(self, kind, path):
        for cache in [self.records_cache,*self.compatible_caches]:
            if cache is not None:
                saved = cache.load(kind,path)
                if saved is not None:
                    return saved
        return None

    def _save_bundle(self,folder):
        if self.records_cache is not None:
            cached=self.bundles[folder]
            self.records_cache.save('bundle',folder,dict(stamp=fingerprint(cached['stamp']),
                manifest=cached['manifest'],records=cached['records']),verified_at=cached['verified_at'])

    def _source(self, folder):
        folder = Path(folder).absolute()
        if folder.is_symlink():
            raise ValueError('bundle directory must not be a symlink')
        ready = safe_file(folder,'READY.json')
        archive = safe_file(folder,'bundle.tar')
        return (file_stamp(ready),file_stamp(archive),hashlib.sha256(ready.read_bytes()).hexdigest())

    def verify(self, folder):
        folder = Path(folder).absolute()
        before = self._source(folder)
        cached = self.bundles.get(folder)
        if cached:
            if cached['stamp'] != before:
                raise ValueError('bundle changed after validation during this run; retry with intact files')
            self.cache_hits += 1
            return copy.deepcopy(cached['manifest'])
        if self.records_cache is not None and not self.force_full:
            saved=self._saved_record('bundle',folder)
            if saved is not None and saved['data'].get('stamp')==fingerprint(before):
                data=saved['data']
                ready=json.loads((folder/'READY.json').read_text('utf-8'))
                manifest=data.get('manifest')
                if (isinstance(manifest,dict) and manifest.get('batch_id')==ready['batch_id']
                        and manifest.get('record_count')==ready['record_count']):
                    self.bundles[folder]=dict(stamp=before,manifest=manifest,records=data.get('records'),verified_at=saved['verified_at'])
                    self.persistent_bundle_hits+=1
                    return copy.deepcopy(manifest)
        manifest = verify_bundle(folder)
        if self._source(folder) != before:
            raise ValueError('bundle changed while being validated')
        self.bundles[folder] = dict(stamp=before,manifest=copy.deepcopy(manifest),records=None,verified_at=self.clock())
        self.full_checks += 1
        self._save_bundle(folder)
        return manifest

    def records(self, folder):
        folder = Path(folder).absolute()
        manifest = self.verify(folder)
        cached = self.bundles[folder]
        if cached['records'] is None:
            with tarfile.open(folder/'bundle.tar','r:') as archive:
                raw = archive.extractfile('records.jsonl').read()
            if hashlib.sha256(raw).hexdigest() != manifest['records_sha256']:
                raise ValueError('record index changed after bundle validation')
            self.verify(folder)
            cached['records'] = [json.loads(line) for line in raw.splitlines()]
            self._save_bundle(folder)
        return copy.deepcopy(cached['records'])

    def moved(self, source, destination):
        source, destination = Path(source).absolute(),Path(destination).absolute()
        cached = self.bundles[source]
        after = self._source(destination)
        if cached['stamp'] != after:
            raise ValueError('published bundle differs from verified staging files')
        cached['stamp'] = after
        self.bundles[destination] = self.bundles.pop(source)
        self._save_bundle(destination)
        if self.records_cache is not None:
            self.records_cache.discard('bundle',source)

    def archive_snapshot(self, destination, manifest, include_receipt=True):
        destination = Path(destination).absolute()
        if destination.is_symlink():
            raise ValueError('archive directory must not be a symlink')
        names = (['RECEIVED.json'] if include_receipt else [])+['manifest.json','records.jsonl']+[f['path'] for f in manifest['files']]
        return tuple((name,file_stamp(path)) for name,path in checked_archive_paths(destination,names))

    def archive_verified(self, destination, manifest, sha256, *, expected):
        after = self.archive_snapshot(destination,manifest)
        if after != expected:
            raise ValueError('local archive changed while its files were being verified')
        self.archives[Path(destination).absolute()] = (sha256,after)
        if self.records_cache is not None:
            self.records_cache.save('archive',destination,dict(sha256=sha256,manifest=fingerprint(manifest),
                stamp=fingerprint(after)),verified_at=self.clock())

    def archive_reusable(self, destination, manifest, sha256):
        cached = self.archives.get(Path(destination).absolute())
        if cached is None:
            if self.records_cache is not None and not self.force_full:
                saved=self._saved_record('archive',destination)
                if saved is not None:
                    try:
                        after=self.archive_snapshot(destination,manifest)
                    except FileNotFoundError:
                        return False
                    data=saved['data']
                    if (data.get('sha256')==sha256 and data.get('manifest')==fingerprint(manifest)
                            and data.get('stamp')==fingerprint(after)):
                        self.archives[Path(destination).absolute()] = (sha256,after)
                        self.persistent_archive_hits+=1
                        return True
            return False
        if cached != (sha256,self.archive_snapshot(destination,manifest)):
            raise ValueError('local archive changed after verification during this run')
        return True
