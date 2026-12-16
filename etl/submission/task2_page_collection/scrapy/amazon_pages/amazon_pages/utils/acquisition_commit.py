"""Independent acquisition payloads and one shared database commit path."""
from dataclasses import dataclass
import gzip
import hashlib
import json
from pathlib import Path
import time

from amazon_pages.utils import db
from amazon_pages.utils.live_capture import atomic_json, now

VERSION = 'acquisition-commit-v1'


def evidence_for(capture, response, identity):
    if response is None:
        return None
    record = capture.last_product_response
    if record is None:
        raise RuntimeError('response_missing_capture')
    evidence = {**record, 'original_url': capture.target_url, 'identity': identity,
        'source_metadata': {'run_dir': str(capture.run_dir),
            'redirect_urls': response.meta.get('redirect_urls', []),
            'response_headers': record['response_headers'], 'encoding': response.encoding,
            'browser_capture': response.meta.get('browser_capture')}}
    if response.meta.get('japan_redirect_identity'):
        evidence['source_metadata']['regional_redirect'] = response.meta['japan_redirect_identity']
    browser = response.meta.get('browser_capture', {})
    if browser.get('navigation_error_type') and not browser.get('main_document_finished') and identity['outcome'] == 'success':
        identity.update(outcome='timeout', queue_status='timeout_error', reason='partial_browser_navigation')
    if response.status == 429:
        identity.update(queue_status='rate_limited', outcome='rate_limited')
    return evidence


def commit_result(dsn, attempt_id, identity, evidence, *, job=None, schema='crawl'):
    began = time.monotonic()
    pool = db.get_pool(dsn)
    with (pool.connection(timeout=10) if job is not None else pool.connection()) as conn:
        pool_seconds = time.monotonic()-began
        if job is not None:
            conn.execute("SET LOCAL statement_timeout = '20s'")
            conn.execute("SET LOCAL lock_timeout = '5s'")
            evidence_id = db.finish_commit_job(conn, job.data, job.digest, schema=schema)
        else:
            evidence_id = db.finish_live_pilot(conn, attempt_id=attempt_id,
                outcome=identity['outcome'], queue_status=identity['queue_status'],
                reason=identity['reason'], evidence=evidence,
                http_status=identity.get('known_http_status'), final_url=identity.get('known_final_url'), schema=schema)
    return {'evidence_id': evidence_id, 'pool_seconds': pool_seconds,
            'commit_seconds': time.monotonic()-began-pool_seconds}


@dataclass(frozen=True)
class CommitJob:
    # JSON bytes freeze nested dictionaries too; no Spider/Response is retained.
    payload: str

    @property
    def data(self):
        return json.loads(self.payload)

    @property
    def digest(self):
        return hashlib.sha256(self.payload.encode('utf-8')).hexdigest()

    @classmethod
    def create(cls, capture, identity, evidence, context):
        data = {'version': VERSION, 'created_at': now(), 'attempt_id': capture.attempt_id,
            'target_url': capture.target_url, 'run_dir': str(capture.run_dir.resolve()),
            'identity': identity, 'evidence': evidence, 'context': context,
            'summary': capture.summary_data()}
        return cls(json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(',', ':'), default=str))

    def save(self):
        path = Path(self.data['run_dir'])/'commit_job.json'
        if path.exists():
            existing = json.loads(path.read_text('utf-8'))
            if existing.get('sha256') != self.digest or existing.get('payload') != self.payload:
                raise ValueError('commit_job_already_exists_with_different_payload')
            return
        atomic_json(path, {'payload': self.payload, 'sha256': self.digest})

    @classmethod
    def load(cls, path):
        path = Path(path).resolve()
        record = json.loads(path.read_text('utf-8'))
        job = cls(record['payload'])
        data = job.data
        if (job.digest != record['sha256'] or data['version'] != VERSION
                or Path(data['run_dir']).resolve() != path.parent):
            raise ValueError('commit_job_integrity_or_location_mismatch')
        evidence = data['evidence']
        body_path = Path(evidence['storage_path']).resolve()
        if not body_path.is_relative_to(path.parent):
            raise ValueError('commit_snapshot_outside_capture')
        stored = body_path.read_bytes()
        if len(stored) != evidence['stored_bytes']:
            raise ValueError('commit_snapshot_size_mismatch')
        body = gzip.decompress(stored)
        if hashlib.sha256(body).hexdigest() != evidence['body_sha256']:
            raise ValueError('commit_snapshot_hash_mismatch')
        return job


def execute_job(dsn, job, *, schema='crawl'):
    # Revalidate the durable bytes before a DB write, including during recovery.
    job = CommitJob.load(Path(job.data['run_dir'])/'commit_job.json')
    data = job.data
    receipt = {**commit_result(dsn, data['attempt_id'], data['identity'], data['evidence'], job=job, schema=schema),
        'job_sha256': job.digest, 'attempt_id': data['attempt_id'], 'at': now(), 'database_committed': True}
    atomic_json(Path(data['run_dir'])/'commit_receipt.json', receipt)
    return receipt


def publish_job(job, receipt):
    data = job.data
    if receipt['job_sha256'] != job.digest or receipt['attempt_id'] != data['attempt_id']:
        raise ValueError('commit_receipt_mismatch')
    result = {**data['summary'], 'at': receipt['at'], 'identity': data['identity'],
        'outcome': data['identity']['outcome'], 'queue_status': data['identity']['queue_status'],
        'evidence_id': receipt['evidence_id'], 'database_committed': True,
        'execution_mode': 'pipeline', 'persistence': receipt}
    atomic_json(Path(data['run_dir'])/'result.json', result)
    return result
