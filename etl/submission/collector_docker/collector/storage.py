"""Single-writer file journal and immutable 200-attempt export bundles; no database."""
from collections import Counter
from contextlib import contextmanager
import gzip
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import tarfile
import uuid

from collector.core.utils.live_capture import atomic_bytes, atomic_json, now

VERSION = 'portable-capture-v1'


class SourcePausedError(ValueError):
    pass


def digest(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for part in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(part)
    return h.hexdigest()


def sync_dir(path):
    if os.name != 'nt':
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def read_asins(path):
    values = [s.strip().upper() for s in Path(path).read_text('utf-8-sig').splitlines()
              if s.strip() and not s.lstrip().startswith('#')]
    if not values or len(values) != len(set(values)) or any(not re.fullmatch('[A-Z0-9]{10}', s) for s in values):
        raise ValueError('ASIN list must be nonempty, valid and unique')
    return values


def safe_file(root, relative):
    p = PurePosixPath(relative)
    if not relative or p.is_absolute() or '..' in p.parts or '\\' in relative or ':' in relative:
        raise ValueError('unsafe bundle path')
    path = root.joinpath(*p.parts)
    if not path.resolve().is_relative_to(root.resolve()) or path.is_symlink():
        raise ValueError('path leaves output directory')
    return path


@contextmanager
def single_writer(root):
    """OS lock is released on process death; never guess ownership from a stale PID."""
    root.mkdir(parents=True, exist_ok=True)
    with (root/'collector.lock').open('a+b') as stream:
        if os.fstat(stream.fileno()).st_size == 0:
            stream.write(b'0')
            stream.flush()
        stream.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise ValueError('another collector owns this data directory') from None
        try:
            yield
        finally:
            stream.seek(0)
            if os.name == 'nt':
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream, fcntl.LOCK_UN)


class Store:
    def __init__(self, root, asins, node_id, assignment_id, source_url, package_size=200, allow_incomplete=False):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        for key in (node_id, assignment_id):
            if not re.fullmatch('[A-Za-z0-9_-]{1,64}', key):
                raise ValueError('invalid node/assignment identifier')
        self.package_size = package_size
        self.assignment = {'version': VERSION, 'node_id': node_id, 'assignment_id': assignment_id,
            'asins': asins, 'asins_sha256': hashlib.sha256(('\n'.join(asins)+'\n').encode()).hexdigest(),
            'source_url': source_url.rstrip('/'), 'package_size': package_size}
        # Keep the ordered assignment unchanged on disk; use a separate lookup index.
        self.assigned_asins = frozenset(asins)
        target = self.root/'assignment.json'
        if target.exists():
            if json.loads(target.read_text('utf-8')) != self.assignment:
                raise ValueError('data directory belongs to a different assignment/configuration')
        else:
            atomic_json(target, self.assignment)
        (self.root/'captures').mkdir(exist_ok=True)
        (self.root/'exports').mkdir(exist_ok=True)
        (self.root/'transfer').mkdir(exist_ok=True)
        with (self.root/'transfer/collector.lock').open('a+b'):
            pass
        from collector.reclaim import load_ledgers
        self.reclaimed, self.reclaimed_captures = load_ledgers(self.root, self.assignment, compact=True)
        self.records = self.scan(allow_incomplete)
        self.exported = self.exported_ids()
        from collector.reclaim import PROTOCOL
        if not (self.root/'reclaim-capability.json').exists():
            atomic_json(self.root/'reclaim-capability.json', {'protocol': PROTOCOL})
            sync_dir(self.root)

    def scan(self, allow_incomplete=False):
        records = []
        for directory in sorted((self.root/'captures').iterdir()):
            if not directory.is_dir():
                continue
            if not (directory/'COMPLETE.json').exists():
                if allow_incomplete:
                    continue
                raise ValueError(f'incomplete attempt requires explicit recovery: {directory.name}')
            record = json.loads((directory/'metadata.json').read_text('utf-8'))
            marker = json.loads((directory/'COMPLETE.json').read_text('utf-8'))
            if marker['metadata_sha256'] != digest(directory/'metadata.json'):
                raise ValueError('capture metadata hash mismatch')
            for f in record['files']:
                path = safe_file(self.root, f['path'])
                if directory.name in self.reclaimed_captures and not path.exists():
                    continue
                if path.stat().st_size != f['bytes'] or digest(path) != f['sha256']:
                    raise ValueError('capture file hash mismatch')
            if record['asin'] not in self.assigned_asins or record['version'] != VERSION:
                raise ValueError('capture outside assignment')
            records.append(self.record_index(record, marker['metadata_sha256']))
        if len({r['capture_id'] for r in records}) != len(records):
            raise ValueError('duplicate capture id')
        return sorted(records, key=lambda r: r['sequence'])

    @staticmethod
    def record_index(record, metadata_sha256):
        """Historical lookup only; full exchanges/identity/files remain on disk."""
        return {k:record[k] for k in ('capture_id','sequence','asin','outcome',
                                    'snapshot_path','product_request_dispatched')} | {
            '_metadata_sha256':metadata_sha256}

    def full_record(self, index):
        """Load only an export's pending records, tied to the validated index."""
        relative = f"captures/{index['capture_id']}"
        raw = safe_file(self.root, relative+'/metadata.json').read_bytes()
        marker = json.loads(safe_file(self.root, relative+'/COMPLETE.json').read_text('utf-8'))
        if (hashlib.sha256(raw).hexdigest() != index['_metadata_sha256']
                or marker['metadata_sha256'] != index['_metadata_sha256']
                or marker['capture_id'] != index['capture_id']):
            raise ValueError('capture metadata changed since validation')
        record = json.loads(raw)
        if self.record_index(record, index['_metadata_sha256']) != index:
            raise ValueError('capture index differs from metadata')
        return record

    def full_reclaimed_ledger(self, batch):
        """Explicit full validation for callers that need a deletion inventory."""
        from collector.reclaim import load_ledgers
        return load_ledgers(self.root, self.assignment, only={batch})[0][batch]

    def recover(self):
        from types import SimpleNamespace
        recovered = []
        for directory in sorted((self.root/'captures').iterdir()):
            if not directory.is_dir() or (directory/'COMPLETE.json').exists():
                continue
            started = json.loads((directory/'STARTED.json').read_text('utf-8'))
            asin = started['asin']
            if asin not in self.assigned_asins:
                raise ValueError('incomplete attempt outside assignment')
            # Preserve any complete response_saved events, ignore only an incomplete final line.
            exchanges = []
            journal = directory/'events.jsonl'
            if journal.exists():
                lines = journal.read_bytes().splitlines(keepends=True)
                for line in lines:
                    try:
                        event = json.loads(line)
                    except ValueError:
                        if line.endswith(b'\n'):
                            raise ValueError('corrupt capture journal')
                        continue
                    if event.get('event') == 'response_saved':
                        exchanges.append(event)
            products = [r for r in exchanges if r.get('kind') == 'product']
            capture = SimpleNamespace(run_dir=directory,
                target_url=self.assignment['source_url']+'/dp/'+asin,
                last_product_response=products[-1] if products else None, exchanges=exchanges,
                product_dispatched=(directory/'DISPATCHED.json').exists())
            self.finish(capture, asin, {'outcome': 'interrupted', 'page_kind': 'manual_review',
                'reason': 'explicit_recovery_after_uncertain_interruption'}, recovered=True)
            recovered.append(directory.name)
        self.seal(partial=True)
        self.status('recovered_requires_review', recovered=recovered)
        return recovered

    def resume(self, *, automatic=False):
        """Audited reset, called only while holding single_writer.

        Construction has already verified assignment, captures and exports. Keep
        completed attempts immutable; unfinished attempts still require recover.
        """
        if automatic and (self.root/'STOP').exists():
            raise ValueError('operator STOP prevents automatic restart')
        trigger = 'automatic_restart' if automatic else 'operator_resume'
        controls = [self.root/name for name in ('PAUSE.json', 'STOP', 'AUTO_RESTART.json')
                    if (self.root/name).exists() or (self.root/name).is_symlink()]
        status = self.root/'status.json'
        for path in [*controls, status]:
            if path.is_symlink() or (path.exists() and not path.is_file()):
                raise ValueError('resume control/status must be a regular file')
        history = self.root/'resume_history'/uuid.uuid4().hex
        history.mkdir(parents=True)
        if status.exists():
            atomic_bytes(history/'status.before.json', status.read_bytes())
        report = {'event': 'resume_prepared', 'requested_at': now(),
                  'node_id': self.assignment['node_id'],
                  'assignment_id': self.assignment['assignment_id'],
                  'history': history.relative_to(self.root).as_posix(),
                  'archived_controls': [p.name for p in controls],
                  'completed_attempts': len(self.records),
                  'remaining': len(self.assigned_asins - {r['asin'] for r in self.records}),
                  'website_requests': 0, 'state': 'preparing', 'trigger': trigger}
        atomic_json(history/'RESUME.json', report)
        sync_dir(history)
        # Move exact original bytes rather than deleting the pause evidence.
        for path in controls:
            os.replace(path, history/path.name)
            sync_dir(history)
            sync_dir(self.root)
        report.update(state='ready_to_resume', prepared_at=now())
        atomic_json(history/'RESUME.json', report)
        sync_dir(history)
        self.status('ready_to_resume', stop_reason=trigger, resume_history=report['history'])
        return report

    def exported_ids(self):
        known = set()
        for folder in sorted((self.root/'exports').iterdir()):
            if not folder.is_dir() or not (folder/'READY.json').exists():
                continue
            report = (self.reclaimed[folder.name]['manifest'] if folder.name in self.reclaimed
                      else verify_bundle(folder))
            if report['assignment'] != self.assignment:
                raise ValueError('bundle assignment mismatch')
            ids = set(report['capture_ids'])
            if known & ids:
                raise ValueError('capture exported twice')
            known.update(ids)
        if not known.issubset({r['capture_id'] for r in self.records}):
            raise ValueError('export references missing captures; retain journal after download')
        return known

    def finish(self, capture, asin, identity, *, recovered=False):
        directory = capture.run_dir
        final = capture.last_product_response
        def portable(value):
            if isinstance(value, dict):
                return {k: portable(v) for k, v in value.items()}
            if isinstance(value, list):
                return [portable(v) for v in value]
            if isinstance(value, str) and value.startswith(str(directory)):
                try:
                    return Path(value).relative_to(self.root).as_posix()
                except ValueError:
                    pass
            return value
        # Normalize paths in all JSON journals before sealing the capture.
        for path in directory.glob('*.json'):
            if path.name not in ('metadata.json', 'COMPLETE.json'):
                atomic_json(path, portable(json.loads(path.read_text('utf-8'))))
        files = [{'path': p.relative_to(self.root).as_posix(), 'bytes': p.stat().st_size, 'sha256': digest(p)}
                 for p in sorted(directory.rglob('*')) if p.is_file() and p.name not in ('metadata.json', 'COMPLETE.json')]
        record = {'version': VERSION, 'node_id': self.assignment['node_id'],
            'assignment_id': self.assignment['assignment_id'], 'capture_id': directory.name,
            'sequence': len(self.records)+1, 'asin': asin, 'requested_url': capture.target_url,
            'started_at': json.loads((directory/'STARTED.json').read_text('utf-8'))['started_at'],
            'finished_at': now(), 'original_fetched_at': final.get('received_at') if final else None,
            'http_status': final.get('http_status') if final else identity.get('known_http_status'),
            'final_url': final.get('url') if final else identity.get('known_final_url'),
            'product_request_dispatched': bool(getattr(capture, 'product_dispatched', False)),
            'dispatch_observation': ('recorded' if getattr(capture, 'product_dispatched', False)
                                     else 'unknown_after_interruption' if recovered else 'not_dispatched'),
            'identity': identity, 'outcome': identity['outcome'], 'source': 'live',
            'snapshot_path': portable(final['storage_path']) if final else None,
            'body_sha256': final.get('body_sha256') if final else None,
            'snapshot_kind': final.get('browser_capture', {}).get('snapshot_kind') if final else None,
            'exchanges': portable(capture.exchanges), 'files': files, 'recovered_interruption': recovered}
        atomic_json(directory/'metadata.json', record)
        sync_dir(directory)
        atomic_json(directory/'COMPLETE.json', {'capture_id': directory.name,
            'metadata_sha256': digest(directory/'metadata.json')})
        sync_dir(directory)
        self.records.append(self.record_index(record, digest(directory/'metadata.json')))
        self.status('running')
        self.seal()
        return record

    def status(self, state, **extra):
        atomic_json(self.root/'status.json', {'updated_at': now(), 'state': state,
            'node_id': self.assignment['node_id'], 'completed_attempts': len(self.records),
            'outcomes': dict(Counter(r['outcome'] for r in self.records)),
            'remaining': len(self.assigned_asins - {r['asin'] for r in self.records}),
            'exported_attempts': len(self.exported), **extra})

    def seal(self, partial=False):
        pending = [r for r in self.records if r['capture_id'] not in self.exported]
        while len(pending) >= self.package_size or (partial and pending):
            group = [self.full_record(index) for index in pending[:self.package_size]]
            name = f"{self.assignment['node_id']}_{self.assignment['assignment_id']}_{group[0]['sequence']:06d}_{group[-1]['sequence']:06d}"
            folder = self.root/'exports'/name
            folder.mkdir(exist_ok=True)
            if (folder/'READY.json').exists():
                raise ValueError('refusing to overwrite a sealed bundle')
            files = []
            for record in group:
                directory = self.root/'captures'/record['capture_id']
                for path in sorted(directory.rglob('*')):
                    if path.is_file():
                        files.append({'path': path.relative_to(self.root).as_posix(),
                                      'bytes': path.stat().st_size, 'sha256': digest(path)})
            records_bytes = ''.join(json.dumps(r, ensure_ascii=False, sort_keys=True)+'\n' for r in group).encode()
            manifest = {'version': VERSION, 'assignment': self.assignment, 'batch_id': name,
                        'record_count': len(group), 'partial': len(group) < self.package_size,
                        'capture_ids': [r['capture_id'] for r in group], 'files': files,
                        'records_sha256': hashlib.sha256(records_bytes).hexdigest(),
                        'runtime': json.loads((self.root/'effective_config.json').read_text('utf-8'))
                                   if (self.root/'effective_config.json').exists() else {}}
            staged = folder/'bundle.tar.partial'
            with tarfile.open(staged, 'w') as archive:
                for f in files:
                    archive.add(safe_file(self.root, f['path']), arcname=f['path'], recursive=False)
                for filename, body in [('manifest.json', (json.dumps(manifest, ensure_ascii=False, indent=2)+'\n').encode()),
                                       ('records.jsonl', records_bytes)]:
                    item = tarfile.TarInfo(filename)
                    item.size = len(body)
                    archive.addfile(item, io.BytesIO(body))
            with staged.open('r+b') as stream:
                os.fsync(stream.fileno())
            os.replace(staged, folder/'bundle.tar')
            sync_dir(folder)
            atomic_json(folder/'READY.json', {'version': VERSION, 'batch_id': name,
                'record_count': len(group), 'archive': 'bundle.tar', 'sha256': digest(folder/'bundle.tar'),
                'bytes': (folder/'bundle.tar').stat().st_size, 'sealed_at': now()})
            sync_dir(folder)
            self.exported.update(manifest['capture_ids'])
            print(json.dumps({'event': 'bundle_ready', 'batch_id': name, 'records': len(group)}), flush=True)
            pending = pending[len(group):]


def verify_bundle(folder):
    folder = Path(folder)
    ready = json.loads((folder/'READY.json').read_text('utf-8'))
    if ready['archive'] != 'bundle.tar':
        raise ValueError('unsupported archive name')
    path = safe_file(folder, ready['archive'])
    if ready['version'] != VERSION or path.stat().st_size != ready['bytes'] or digest(path) != ready['sha256']:
        raise ValueError('bundle archive integrity mismatch')
    with tarfile.open(path, 'r:') as archive:
        members = archive.getmembers()
        names = [m.name for m in members]
        if len(names) != len(set(names)) or any(not m.isfile() for m in members):
            raise ValueError('bundle must contain unique regular files only')
        for name in names:
            safe_file(folder, name)
        manifest = json.load(archive.extractfile('manifest.json'))
        raw = archive.extractfile('records.jsonl').read()
        records = [json.loads(line) for line in raw.splitlines()]
        if (manifest['version'] != VERSION or manifest['batch_id'] != ready['batch_id']
                or len(records) != manifest['record_count'] or len(records) != ready['record_count']
                or hashlib.sha256(raw).hexdigest() != manifest['records_sha256']
                or [r['capture_id'] for r in records] != manifest['capture_ids']):
            raise ValueError('bundle manifest/record mismatch')
        expected = {'manifest.json', 'records.jsonl'} | {f['path'] for f in manifest['files']}
        if set(names) != expected or len(manifest['files']) != len(expected)-2:
            raise ValueError('bundle file set mismatch')
        for f in manifest['files']:
            stream = archive.extractfile(f['path'])
            h = hashlib.sha256()
            size = 0
            for part in iter(lambda: stream.read(1024*1024), b''):
                h.update(part)
                size += len(part)
            if size != f['bytes'] or h.hexdigest() != f['sha256']:
                raise ValueError('bundle member integrity mismatch')
        for record in records:
            if record['snapshot_path']:
                body = gzip.decompress(archive.extractfile(record['snapshot_path']).read())
                if hashlib.sha256(body).hexdigest() != record['body_sha256']:
                    raise ValueError('snapshot body hash mismatch')
    return manifest
