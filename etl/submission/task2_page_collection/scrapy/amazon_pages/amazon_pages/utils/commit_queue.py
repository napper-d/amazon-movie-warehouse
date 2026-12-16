"""One pending commit per worker; durable jobs also support explicit recovery."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import time

from amazon_pages.utils.acquisition_commit import CommitJob, execute_job, publish_job
from amazon_pages.utils.live_capture import atomic_json, now


class BoundedCommitter:
    def __init__(self, dsn, on_failure, *, execute=None):
        self.dsn, self.on_failure = dsn, on_failure
        self.execute = execute or execute_job
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='acquisition-commit')
        self.pending = None
        self.high_watermark = 0
        self.wait_seconds = 0.0

    def submit(self, job):
        if self.pending is not None:
            raise RuntimeError('commit_slot_not_drained')
        job.save()
        self.pending = (job, self.executor.submit(self._execute, job))
        self.high_watermark = 1

    def _execute(self, job):
        try:
            return self.execute(self.dsn, job)
        except BaseException as exc:
            # Independent of the blocked browser/reactor: stop the shared gate.
            try:
                atomic_json(Path(job.data['run_dir'])/'commit_error.json',
                    {'at': now(), 'error_type': type(exc).__name__, 'state': 'unconfirmed'})
            finally:
                self.on_failure('pipeline_commit_requires_recovery')
            raise

    def collect_ready(self, *, wait=False, timeout=60):
        if self.pending is None:
            return None
        job, future = self.pending
        if not wait and not future.done():
            return None
        began = time.monotonic()
        try:
            receipt = future.result(timeout=timeout if wait else 0)
        finally:
            self.wait_seconds += time.monotonic()-began
        self.pending = None
        return job, receipt

    def close(self):
        # Running Python threads cannot safely be cancelled. On failure the
        # coordinator owns the bounded process-tree timeout and durable jobs.
        self.executor.shutdown(wait=self.pending is None, cancel_futures=True)


def unpublished_jobs(root):
    """Only known capture layouts; never traverse Chrome profile trees."""
    root = Path(root)
    for path in root.glob('worker_*/captures/*/commit_job.json'):
        marker = path.with_name('commit_published.json')
        try:
            confirmed = (marker.exists() and json.loads(marker.read_text('utf-8'))['job_sha256'] ==
                         json.loads(path.read_text('utf-8'))['sha256'])
        except (OSError,ValueError,KeyError,TypeError):
            confirmed = False
        if not confirmed:
            yield path


def recovery_required(root):
    return list(unpublished_jobs(root))


def require_no_pending_jobs(root):
    for batch in Path(root).glob('parallel_*'):
        if next(unpublished_jobs(batch), None) is not None:
            raise ValueError('pipeline_commits_require_explicit_recovery')


def recover_batch(batch_dir, dsn, *, schema='crawl'):
    from amazon_pages.utils.stage2_db import ROOT
    from amazon_pages.utils import db
    from amazon_pages.utils.windows_support import process_identity
    from amazon_pages.utils.windows_runtime import owned_lock
    batch_dir = Path(batch_dir).resolve()
    if not batch_dir.is_relative_to((ROOT/'output/stage18').resolve()):
        raise ValueError('recovery_batch_outside_workspace')
    report = json.loads((batch_dir/'report.json').read_text('utf-8'))
    batch = report['batch_id']
    if batch_dir.name != batch:
        raise ValueError('recovery_requires_owned_batch')
    # A terminated coordinator is not proof its workers/threads are gone.
    if not report.get('process_registry'):
        raise ValueError('recovery_process_ownership_registry_required')
    owners = list(report['process_registry'])
    for intent in batch_dir.glob('worker_*/chunk_*/launch_intent.json'):
        process_file = intent.with_name('process.json')
        if not process_file.exists():
            raise ValueError('recovery_unresolved_process_launch_requires_review')
        process = json.loads(process_file.read_text('utf-8'))
        if process.get('identity'):
            owners.append(process['identity'])
        elif process.get('observed_exited') is not True:
            raise ValueError('recovery_process_identity_unavailable')
    for expected in owners:
        current = process_identity(expected['pid'])
        if current is not None and current['created_epoch'] == expected['created_epoch']:
            raise ValueError('recovery_owned_process_still_alive')
    jobs = [CommitJob.load(p) for p in unpublished_jobs(batch_dir)]
    for job in jobs:
        context = job.data['context']
        chunk = Path(context['chunk_dir']).resolve()
        if (context['batch_id'] != batch or not chunk.is_relative_to(batch_dir)
                or chunk.parent != Path(job.data['run_dir']).parent.parent
                or context['entry']['asin'] != context['asin']
                or context['entry']['run_dir'] != job.data['run_dir']):
            raise ValueError('recovery_job_context_mismatch')
        owner = job.data['context'].get('owner_pid')
        if owner and process_identity(owner) is not None:
            raise ValueError('recovery_job_owner_alive_requires_review')
    collector_lock = ROOT/'output/stage3/small_batch.lock'
    if collector_lock.exists() and collector_lock.read_text('utf-8').strip() != batch:
        raise ValueError('recovery_refused_foreign_collector_lock')
    recovered = []
    with owned_lock(batch_dir/'commit_recovery.lock', 'recovery-'+str(time.time_ns())):
        pause = ROOT/'output/stage3/source_pause.json'
        if not pause.exists():
            atomic_json(pause, {'reason':'pipeline_recovery_requires_review','batch_id':batch,'paused_at':now()})
        for path in unpublished_jobs(batch_dir):
            job = CommitJob.load(path)
            if job.data['context']['batch_id'] != batch:
                raise ValueError('recovery_job_batch_mismatch')
            receipt = execute_job(dsn, job, schema=schema)
            result = publish_job(job, receipt)
            context = job.data['context']
            chunk_dir = Path(context['chunk_dir']).resolve()
            if not chunk_dir.is_relative_to(batch_dir):
                raise ValueError('recovery_chunk_outside_batch')
            collection_path = chunk_dir/'collection.json'
            collection = json.loads(collection_path.read_text('utf-8')) if collection_path.exists() else {'results': []}
            if not any(r['result']['attempt_id'] == result['attempt_id'] for r in collection['results']):
                collection['results'].append({**context['entry'], 'result': result})
                collection['results'].sort(key=lambda e: e['sequence'])
            collection.update(updated_at=now(), stop_reason='pipeline_recovered_requires_review', pending_commits=0)
            collection['completed_attempts'] = collection.get('archived_attempts', 0) + len(collection['results'])
            atomic_json(collection_path, collection)
            atomic_json(path.with_name('commit_published.json'), {'job_sha256': job.digest, 'at': now()})
            recovered.append(result['attempt_id'])
        from psycopg import sql
        with db.get_pool(dsn).connection() as conn:
            from amazon_pages.utils.parallel_batch import reconcile_running
            interrupted = reconcile_running(conn,batch,schema=schema)
            counts = dict(conn.execute(sql.SQL("SELECT outcome,count(*) FROM {} "
                "WHERE import_metadata->'request_config'->>'HW1_BATCH_ID'=%s GROUP BY outcome").format(
                    sql.Identifier(schema,'crawl_attempts')), (batch,)).fetchall())
            remaining = counts.get('running',0)
        atomic_json(batch_dir/'commit_recovery.json', {'at': now(), 'recovered_attempts': recovered,
            'interrupted_attempts':interrupted,'website_requests': 0, 'source_pause_cleared': False})
        if remaining:
            raise ValueError('recovery_other_unfinished_attempts_require_review')
        for job in jobs:
            lock = Path(job.data['run_dir']).parent/'single_live.lock'
            if lock.exists() and lock.read_text('utf-8').strip() in {j.data['context']['run_id'] for j in jobs}:
                lock.replace(lock.with_name('single_live.recovered.lock'))
        if collector_lock.exists():
            if collector_lock.read_text('utf-8').strip() != batch:
                raise ValueError('recovery_collector_lock_changed')
            collector_lock.replace(batch_dir/'recovered_small_batch.lock')
        status_path = batch_dir/'status.json'
        status = json.loads(status_path.read_text('utf-8')) if status_path.exists() else {'batch_id':batch}
        status.update(state='finished',updated_at=now(),execution_mode='pipeline',pending_recovery=[],
            cleanup_ok=True,outcome_counts=counts,stop_reason='pipeline_recovered_requires_review',
            recovery_report=str(batch_dir/'commit_recovery.json'))
        atomic_json(status_path,status)
    return recovered


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--recover-batch', required=True, type=Path)
    args = parser.parse_args()
    from amazon_pages import settings
    from amazon_pages.utils.db import build_dsn
    try:
        recovered = recover_batch(args.recover_batch, build_dsn(vars(settings)))
        print(json.dumps({'recovered_attempts': recovered, 'website_requests': 0}))
    except Exception as exc:
        print(json.dumps({'failed': type(exc).__name__}))
        raise SystemExit(1) from None


if __name__ == '__main__':
    main()
