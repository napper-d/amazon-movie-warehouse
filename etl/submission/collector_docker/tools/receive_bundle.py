"""Verify and publish one downloaded bundle locally; no database mutation."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import sys
import tarfile
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from collector.storage import digest, safe_file, sync_dir
from collector.core.utils.live_capture import atomic_json
from tools.bundle_validation import BundleValidation, checked_archive_paths


def receive(source, archive_root, *, verification=None, workers=4):
    if type(workers) is not int or not 1 <= workers <= 8:
        raise ValueError('archive workers must be between 1 and 8')
    started = time.monotonic()
    timings = {}
    def measured(name, action):
        before = time.monotonic()
        result = action()
        timings[name] = timings.get(name,0) + time.monotonic()-before
        return result
    def result(**values):
        timings['total_seconds'] = time.monotonic()-started
        return dict(values,timings={k:round(v,4) for k,v in timings.items()})
    verification = verification if verification is not None else BundleValidation()
    manifest = measured('source_validation_seconds',lambda:verification.verify(source))
    batch = manifest['batch_id']
    if not batch or any(ch not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-' for ch in batch):
        raise ValueError('invalid batch identifier')
    archive_root.mkdir(parents=True, exist_ok=True)
    dest = archive_root/batch
    if dest.is_symlink():
        raise ValueError('archive directory must not be a symlink')
    ready = json.loads((source/'READY.json').read_text('utf-8'))
    if measured('reuse_check_seconds',lambda:verification.archive_reusable(dest,manifest,ready['sha256'])):
        return result(directory=str(dest.resolve()),reused=True,database_imported=False)
    if dest.exists():
        before = measured('snapshot_seconds',lambda:verification.archive_snapshot(dest,manifest))
        receipt = json.loads((dest/'RECEIVED.json').read_text('utf-8'))
        expected = json.loads((source/'READY.json').read_text('utf-8'))['sha256']
        if receipt['archive_sha256'] != expected:
            raise ValueError('existing archive has a different source digest')
        if digest(dest/'records.jsonl') != manifest['records_sha256']:
            raise ValueError('existing local record index changed')
        if json.loads((dest/'manifest.json').read_text('utf-8')) != manifest:
            raise ValueError('existing local manifest changed')
        # Same full readback and before/after identity checks, with bounded IO
        # parallelism and one parent-directory check per scan.
        targets = dict(checked_archive_paths(dest,[f['path'] for f in manifest['files']]))
        def check_existing(f):
            path = targets[f['path']]
            if path.stat().st_size != f['bytes'] or digest(path) != f['sha256']:
                raise ValueError('existing local archive changed')
        def check_all():
            with ThreadPoolExecutor(max_workers=workers,thread_name_prefix='archive-recheck') as pool:
                for _ in pool.map(check_existing,manifest['files']):
                    pass
        measured('payload_verification_seconds',check_all)
        timings.update(files=len(manifest['files'])+2,workers=workers)
        verification.verify(source)
        measured('snapshot_and_cache_seconds',lambda:verification.archive_verified(dest,manifest,ready['sha256'],expected=before))
        return result(directory=str(dest.resolve()),reused=True,database_imported=False)
    staged = archive_root/(batch+'.partial.'+uuid.uuid4().hex)
    staged.mkdir()
    prepare_started = time.monotonic()
    with tarfile.open(source/'bundle.tar', 'r:') as archive:
        members = archive.getmembers()
    # The source verifier already requires unique regular members. Check again
    # here so no worker can write a link or a path outside the staging directory.
    names = [member.name for member in members]
    if len(set(names)) != len(names) or any(not member.isfile() for member in members):
        raise ValueError('bundle must contain unique regular files only')
    for parent in sorted({str(Path(name).parent).replace('\\','/') for name in names}):
        safe_file(staged,parent+'/__directory_check__').parent.mkdir(parents=True,exist_ok=True)
    targets = dict(checked_archive_paths(staged,names))
    timings['path_preparation_seconds'] = time.monotonic()-prepare_started
    timings['files'] = len(members)
    timings['workers'] = min(workers,len(members))
    def write_group(group):
        sync_seconds = 0
        # TarFile seek positions are not thread safe: every worker owns its reader.
        with tarfile.open(source/'bundle.tar','r:') as archive:
            for member in group:
                with archive.extractfile(member) as incoming, targets[member.name].open('xb') as outgoing:
                    shutil.copyfileobj(incoming,outgoing)
                    outgoing.flush()
                    before_sync = time.monotonic()
                    os.fsync(outgoing.fileno())
                    sync_seconds += time.monotonic()-before_sync
        return sync_seconds
    def extract():
        count = max(1,(len(members)+workers-1)//workers)
        groups = [members[i:i+count] for i in range(0,len(members),count)]
        if workers == 1:
            return sum(write_group(group) for group in groups)
        with ThreadPoolExecutor(max_workers=workers,thread_name_prefix='bundle-write') as pool:
            return sum(pool.map(write_group,groups))
    timings['file_fsync_sum_seconds'] = measured('extract_write_seconds',extract)
    ready = json.loads((source/'READY.json').read_text('utf-8'))
    before = measured('snapshot_seconds',lambda:verification.archive_snapshot(staged,manifest,include_receipt=False))
    # Recheck extracted bytes, rather than trusting the pre-extraction scan alone.
    hash_started = time.monotonic()
    def verify_file(f):
        p = targets[f['path']]
        if p.stat().st_size != f['bytes'] or digest(p) != f['sha256']:
            raise ValueError('received file integrity mismatch')
    if workers == 1:
        for f in manifest['files']:
            verify_file(f)
    else:
        with ThreadPoolExecutor(max_workers=workers,thread_name_prefix='bundle-check') as pool:
            for _ in pool.map(verify_file,manifest['files']):
                pass  # Consume every result, including any integrity/IO exception.
    if digest(staged/'records.jsonl') != manifest['records_sha256']:
        raise ValueError('received record index integrity mismatch')
    if json.loads((staged/'manifest.json').read_text('utf-8')) != manifest:
        raise ValueError('received manifest differs')
    timings['payload_verification_seconds'] = time.monotonic()-hash_started
    verification.verify(source)
    if measured('snapshot_seconds',lambda:verification.archive_snapshot(staged,manifest,include_receipt=False)) != before:
        raise ValueError('received files changed during post-write verification')
    publication_started = time.monotonic()
    atomic_json(staged/'RECEIVED.json', {'batch_id': batch, 'archive_sha256': ready['sha256'],
        'record_count': manifest['record_count'], 'database_imported': False,
        'note': 'Receipt confirms verified local files only, not production DB import or safe remote deletion.'})
    for directory in sorted((p for p in staged.rglob('*') if p.is_dir()), key=lambda p: len(p.parts), reverse=True):
        sync_dir(directory)
    sync_dir(staged)
    published = measured('snapshot_seconds',lambda:verification.archive_snapshot(staged,manifest))
    if published[1:] != before:
        raise ValueError('received files changed before publication')
    staged.rename(dest)
    sync_dir(archive_root)
    measured('snapshot_and_cache_seconds',lambda:verification.archive_verified(dest,manifest,ready['sha256'],expected=published))
    timings['publication_seconds'] = time.monotonic()-publication_started
    return result(directory=str(dest.resolve()),reused=False,records=manifest['record_count'],database_imported=False)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('bundle', type=Path)
    p.add_argument('--archive-root', type=Path, required=True)
    p.add_argument('--full-verify',action='store_true')
    p.add_argument('--workers',type=int,default=4)
    args = p.parse_args()
    verification=BundleValidation(Path(__file__).resolve().parents[1]/'.local/validation-cache',force_full=args.full_verify)
    print(json.dumps(receive(args.bundle.resolve(), args.archive_root.resolve(),verification=verification,workers=args.workers), ensure_ascii=False))


if __name__ == '__main__':
    main()
