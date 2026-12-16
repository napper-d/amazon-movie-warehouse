"""Signed hints for previously audited imports; the live DB ledger remains authoritative."""
import hashlib
from pathlib import Path

from tools.import_results import record_key, record_hash
from tools.validation_records import ValidationRecords, fingerprint


def database_scope(conn):
    info=getattr(conn,'info',None)
    if info is None:
        return None  # Unknown connection identity must never reuse an audit.
    values=[getattr(info,key,None) for key in ('host','port','dbname','user')]
    return fingerprint(values) if all(value is not None for value in values) else None


def ledger_fingerprints(conn,packages):
    if conn.execute("SELECT to_regclass('crawl.portable_capture_imports')").fetchone()[0] is None:
        return {}
    result={}
    for package in packages:
        records=package['records']
        keys=[record_key(r) for r in records]
        rows=conn.execute('SELECT record_key,record_sha256,batch_id,archive_sha256,attempt_id,evidence_id '
                          'FROM crawl.portable_capture_imports WHERE record_key=ANY(%s)',(keys,)).fetchall()
        by_key={row[0]:row for row in rows}
        if len(rows)!=len(keys) or len(by_key)!=len(keys):
            continue
        if any(by_key.get(key,())[1:4]!=(record_hash(r),package['batch_id'],package['archive_sha256'])
               for key,r in zip(keys,records)):
            continue
        result[package['batch_id']]=fingerprint([by_key[key] for key in sorted(keys)])
    return result


class ImportAuditCache:
    def __init__(self,verification,bundle_root):
        self.verification=verification
        self.bundle_root=Path(bundle_root).absolute()
        self.cache=None
        if verification.records_cache is not None:
            verifier=Path(__file__).with_name('verify_db_import.py')
            policy=fingerprint(dict(kind='database-import-audit',version=1,
                                    verifier=hashlib.sha256(verifier.read_bytes()).hexdigest()))
            self.cache=ValidationRecords(verification.records_cache.directory,policy,
                max_age=verification.records_cache.max_age,clock=verification.clock)

    def expected(self,package,scope,ledger):
        if self.cache is None or scope is None or package['batch_id'] not in ledger:
            return None
        directory=package.get('directory')
        archived=self.verification.archives.get(Path(directory).absolute()) if directory else None
        if archived is None or archived[0]!=package['archive_sha256']:
            return None
        return dict(database=scope,source=package['archive_sha256'],
                    ledger=ledger[package['batch_id']],archive=fingerprint(archived[1]))

    def reusable(self,package,scope,ledger):
        if self.verification.force_full:
            return False
        expected=self.expected(package,scope,ledger)
        if expected is None:
            return False
        saved=self.cache.load('import-audit',self.bundle_root/package['batch_id'])
        return saved is not None and saved['data']==expected

    def record_success(self,packages,scope,ledger):
        for package in packages:
            expected=self.expected(package,scope,ledger)
            if expected is not None:
                self.cache.save('import-audit',self.bundle_root/package['batch_id'],expected,
                                verified_at=self.verification.clock())
