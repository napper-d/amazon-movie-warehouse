"""Receipt-driven payload reclamation. Call mutation functions under the data lock."""
import hashlib
import json
from pathlib import Path
import re
import shutil
import time
from types import SimpleNamespace

from collector.core.utils.live_capture import atomic_json, now
from collector.storage import VERSION, digest, safe_file, single_writer, sync_dir, verify_bundle

PROTOCOL = 'verified-local-receipt-v1'


def regular_json(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError('receipt/ledger must be a regular file')
    return json.loads(path.read_text('utf-8'))


def compact_ledger(value):
    """Retain validated export identity, not the large deletion file inventory."""
    manifest=value['manifest']
    return {k:value[k] for k in ('protocol','ready','state','freed_bytes') if k in value} | {
        'manifest':{k:manifest[k] for k in
                    ('version','batch_id','assignment','record_count','capture_ids','records_sha256')}}


def load_ledgers(root, assignment, only=None, *, compact=False):
    """Keep COMPLETE + metadata on the server, bound to the original sealed manifest."""
    ledgers, captures = {}, {}
    if only is None:
        paths=sorted((root/'exports').glob('*/RECLAIMED.json'))
    else:
        if any(not re.fullmatch(r'[A-Za-z0-9_-]+',batch) for batch in only):
            raise ValueError('invalid ledger batch')
        paths=[root/'exports'/batch/'RECLAIMED.json' for batch in sorted(only)]
    for path in paths:
        value = regular_json(path)
        manifest, ready = value['manifest'], value['ready']
        batch = path.parent.name
        if (path.parent.is_symlink() or value['protocol'] != PROTOCOL
                or not re.fullmatch(r'[A-Za-z0-9_-]+', batch)
                or manifest['batch_id'] != batch or ready['batch_id'] != batch
                or manifest['assignment'] != assignment or manifest['version'] != VERSION
                or ready != regular_json(path.parent/'READY.json')
                or ready['sha256'] != value['receipt']['sha256']
                or manifest['record_count'] != ready['record_count']):
            raise ValueError('reclamation ledger identity differs')
        # Full equality was checked above. Share the canonical in-memory
        # assignment instead of retaining one 70,000-ASIN list per package.
        # Disk manifests and their hashes are not rewritten.
        manifest['assignment'] = assignment
        by_path = {f['path']: f for f in manifest['files']}
        if len(by_path) != len(manifest['files']):
            raise ValueError('duplicate ledger file')
        ids = manifest['capture_ids']
        id_set = set(ids)
        if len(ids) != len(id_set) or len(ids) != manifest['record_count']:
            raise ValueError('invalid ledger captures')
        records = []
        for capture_id in ids:
            if not re.fullmatch(r'[A-Za-z0-9_-]+', capture_id) or capture_id in captures:
                raise ValueError('duplicate/unsafe reclaimed capture')
            for name in ('metadata.json', 'COMPLETE.json'):
                relative = f'captures/{capture_id}/{name}'
                file = safe_file(root, relative)
                entry = by_path[relative]
                if file.stat().st_size != entry['bytes'] or digest(file) != entry['sha256']:
                    raise ValueError('reclaimed metadata changed')
            record = regular_json(root/'captures'/capture_id/'metadata.json')
            if (record['capture_id'] != capture_id or record['node_id'] != assignment['node_id']
                    or record['assignment_id'] != assignment['assignment_id']):
                raise ValueError('reclaimed capture identity differs')
            records.append(record)
            captures[capture_id] = batch
        encoded = ''.join(json.dumps(r, ensure_ascii=False, sort_keys=True)+'\n' for r in records).encode()
        if hashlib.sha256(encoded).hexdigest() != manifest['records_sha256']:
            raise ValueError('reclaimed record index changed')
        # Every deletable name must belong to one of this package's captures.
        for relative in by_path:
            parts = Path(relative).parts
            if len(parts) < 3 or parts[0] != 'captures' or parts[1] not in id_set:
                raise ValueError('reclamation path outside acknowledged captures')
            safe_file(root, relative)
        ledgers[batch] = compact_ledger(value) if compact else value
    return ledgers, captures


def submit(c, request, wait_seconds=0):
    """Publish immutable requests, then reclaim immediately if no worker owns data."""
    root = Path(c['data']).resolve()
    assignment = regular_json(root/'assignment.json')
    if request.get('protocol') != PROTOCOL:
        raise ValueError('unsupported receipt protocol')
    for key in ('node_id', 'assignment_id'):
        if request[key] != c[key] or request[key] != assignment[key]:
            raise ValueError('receipt belongs to another assignment')
    receipts = request['receipts']
    if not isinstance(receipts, list) or len(receipts) > 100000:
        raise ValueError('invalid receipt list')
    refresh=request.get('status_batches',[])
    if (not isinstance(refresh,list) or len(refresh)>100000
            or any(not isinstance(batch,str) or not re.fullmatch(r'[A-Za-z0-9_-]+',batch) for batch in refresh)):
        raise ValueError('invalid cleanup status list')
    pending = []
    seen = set()
    for receipt in receipts:
        batch = receipt['batch_id']
        if not re.fullmatch(r'[A-Za-z0-9_-]+', batch) or batch in seen:
            raise ValueError('invalid/duplicate receipt batch')
        seen.add(batch)
        ready = regular_json(safe_file(root, f'exports/{batch}/READY.json'))
        if (ready['sha256'] != receipt['sha256'] or ready['batch_id'] != batch
                or ready['bytes'] != receipt['bytes'] or ready['record_count'] != receipt['record_count']
                or not receipt.get('local_archive_verified')):
            raise ValueError('receipt differs from sealed bundle')
        path = safe_file(root, f'receipts/{batch}.json')
        if path.exists():
            old = regular_json(path)
            if any(old[k] != receipt[k] for k in ('batch_id', 'sha256', 'bytes', 'record_count')):
                raise ValueError('conflicting receipt')
        else:
            pending.append((path, receipt))
    # Validate all requested identities before publishing any request.
    for path, receipt in pending:
        atomic_json(path, receipt)
    if pending:
        sync_dir(root/'receipts')
    deadline = time.monotonic()+wait_seconds
    while True:
        try:
            with single_writer(root):
                # A cleanup context needs no collector history, export rebuild,
                # or unrelated capture scans. process() still verifies each
                # queued receipt's sealed bundle and retained metadata before
                # deleting only that bundle's authorized payloads.
                if (assignment['version']!=VERSION or assignment['package_size']!=200
                        or hashlib.sha256(('\n'.join(assignment['asins'])+'\n').encode()).hexdigest()!=assignment['asins_sha256']):
                    raise ValueError('cleanup assignment identity differs')
                store = SimpleNamespace(root=root,assignment=assignment,reclaimed={},reclaimed_captures={})
                process(store)
        except ValueError as exc:
            if str(exc) != 'another collector owns this data directory':
                raise
        result = summary(root, seen | set(refresh))
        if not result['queued_bundles'] or time.monotonic()>=deadline:
            return result
        # Also catches a receiver arriving just as the last worker exits.
        time.sleep(1)


def summary(root, batches):
    details = []
    for batch in sorted(batches):
        path = root/'exports'/batch/'RECLAIMED.json'
        value = regular_json(path) if path.exists() else {}
        details.append(dict(batch_id=batch, state=value.get('state', 'queued'),
                            freed_bytes=value.get('freed_bytes', 0)))
    return dict(protocol=PROTOCOL, bundles=details,
                completed_bundles=sum(v['state'] == 'reclaimed' for v in details),
                queued_bundles=sum(v['state'] != 'reclaimed' for v in details),
                acknowledged_freed_bytes=sum(v['freed_bytes'] for v in details),
                server_free_bytes=shutil.disk_usage(root).free)


def process(store):
    root = store.root
    requests = sorted((root/'receipts').glob('*.json'))
    if not requests:
        return
    # A transfer holds this lock until its tar stream is closed. Never remove a
    # bundle while another local receiver is reading it.
    try:
        with single_writer(root/'transfer'):
            for path in requests:
                receipt = regular_json(path)
                batch = path.stem
                folder = safe_file(root, f'exports/{batch}')
                ready = regular_json(folder/'READY.json')
                if receipt['batch_id'] != batch or receipt['sha256'] != ready['sha256']:
                    raise ValueError('queued receipt changed')
                ledger_path = folder/'RECLAIMED.json'
                if ledger_path.exists():
                    ledger = regular_json(ledger_path)
                    if ledger['state'] == 'reclaimed':
                        load_ledgers(root,store.assignment,only={batch})
                        path.unlink()
                        sync_dir(path.parent)
                        continue
                else:
                    manifest = verify_bundle(folder)
                    if manifest['assignment'] != store.assignment:
                        raise ValueError('reclamation assignment differs')
                    manifest['assignment'] = store.assignment
                    ledger = dict(protocol=PROTOCOL, ready=ready, manifest=manifest,
                                  receipt=receipt, state='reclaiming', freed_bytes=0, confirmed_at=now())
                    atomic_json(ledger_path, ledger)
                    sync_dir(folder)  # Recovery evidence must be durable BEFORE any unlink.
                # Validate retained metadata and every deletion target before unlink.
                ledgers, captures = load_ledgers(root, store.assignment, only={batch})
                ledger = ledgers[batch]
                targets = []
                for f in ledger['manifest']['files']:
                    p = safe_file(root, f['path'])
                    if p.name not in ('metadata.json', 'COMPLETE.json') and p.exists():
                        if not p.is_file():
                            raise ValueError('reclamation target is not a regular file')
                        targets.append(p)
                archive = safe_file(folder, 'bundle.tar')
                if archive.exists():
                    targets.append(archive)
                freed = ledger.get('freed_bytes', 0)
                for target in targets:
                    size = target.stat().st_size
                    target.unlink()
                    freed += size
                for capture_id in ledger['manifest']['capture_ids']:
                    sync_dir(root/'captures'/capture_id)
                ledger.update(state='reclaimed', reclaimed_at=now(), freed_bytes=freed)
                atomic_json(ledger_path, ledger)
                sync_dir(folder)
                # Full inventories stay local to this one deletion operation.
                store.reclaimed.update({key:compact_ledger(value) for key,value in ledgers.items()})
                store.reclaimed_captures.update(captures)
                path.unlink()
                sync_dir(path.parent)
                print(json.dumps(dict(event='bundle_reclaimed', batch_id=batch, freed_bytes=freed)), flush=True)
    except ValueError as exc:
        if str(exc) != 'another collector owns this data directory':
            raise
