"""Host-only portable capture importer. Default plan mode never writes a database."""
import argparse
from collections import Counter
import datetime as dt
import gzip
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from collector.storage import VERSION, digest, safe_file
from tools.receive_bundle import receive
from tools.remote_assignments import ownership, import_eligibility, mark_imported_batch, reserved_baselines
from tools.install_assignment_index import ensure_assignment_index
from tools.bundle_validation import BundleValidation
from tools.pull_progress import Phase, ImportProgress
from collector.core.utils.live_capture import atomic_json
from tools.db_connection import RetryingConnect


def record_key(record):
    return hashlib.sha256(json.dumps([VERSION, record['node_id'], record['assignment_id'],
                                    record['capture_id']], separators=(',', ':')).encode()).hexdigest()


def record_hash(record):
    return hashlib.sha256(json.dumps(record, ensure_ascii=False, sort_keys=True,
                                    separators=(',', ':')).encode()).hexdigest()


def timestamp(value):
    if value is None:
        return None
    parsed = dt.datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError('capture timestamps must include timezone')
    return parsed


def result_queue_status(record):
    if record.get('outcome') == 'service_region_unavailable' or record.get('identity', {}).get('page_kind') == 'region_unavailable':
        return 'service_region_unavailable'
    # Normalize historical bundle labels without changing immutable source records.
    if record.get('outcome') == 'restricted_access':
        return 'manual_review'
    state = record['identity'].get('queue_status')
    if state == 'captcha_or_blocked':
        state = 'manual_review'
    return state or {'network_error':'http_error','timeout':'timeout_error',
        'robots_forbidden':'robots_blocked'}.get(record['outcome'],'manual_review')


def load_packages(source, archive_root=None, *, verification=None):
    """Verify once per run; retain all record/ownership eligibility checks."""
    verification = verification if verification is not None else BundleValidation()
    packages = []
    seen = set()
    for ready in sorted(Path(source).glob('*/READY.json')):
        folder = ready.parent
        manifest = verification.verify(folder)
        records = verification.records(folder)
        for r in records:
            if (r['version'] != VERSION or r['source'] != 'live'
                    or r['outcome'] != r['identity']['outcome'] or record_key(r) in seen
                    or r['node_id'] != manifest['assignment']['node_id']
                    or r['assignment_id'] != manifest['assignment']['assignment_id']):
                raise ValueError('invalid or repeated capture identity')
            timestamp(r['started_at']); timestamp(r['finished_at']); timestamp(r['original_fetched_at'])
            seen.add(record_key(r))
        dest = Path(receive(folder, Path(archive_root),verification=verification)['directory']) if archive_root else None
        packages.append({'batch_id': manifest['batch_id'], 'records': records, 'directory': dest,
                         'archive_sha256': json.loads(ready.read_text('utf-8'))['sha256']})
    if not packages:
        raise ValueError('no READY bundles found')
    ids = [r['asin'] for p in packages for r in p['records']]
    if len(ids) != len(set(ids)):
        raise ValueError('this import window requires distinct ASINs; separate reviewed retries')
    return packages


def existing_state(conn, records, schema='crawl', lock=False):
    from psycopg import sql
    ids = [r['asin'] for r in records]
    statement = sql.SQL('SELECT product_id,crawl_status,attempt_count FROM {} WHERE product_id=ANY(%s) ORDER BY product_id').format(sql.Identifier(schema, 'crawl_queue'))
    if lock:
        statement += sql.SQL(' FOR UPDATE')
    return {row[0]: row[1:] for row in conn.execute(statement, (ids,))}


def plan(conn, packages, schema='crawl', *, lock_ownership=False):
    from psycopg import sql
    records = [r for p in packages for r in p['records']]
    state = existing_state(conn, records, schema)
    owners = ownership(conn, records, lock=lock_ownership) if schema == 'crawl' else {}
    active_asins = {asin for (asin,_,_),state in owners.items() if state == 'reserved'}
    ledger_exists = conn.execute('SELECT to_regclass(%s)', (schema+'.portable_capture_imports',)).fetchone()[0]
    known = {}
    if ledger_exists:
        known = {row[0]:row[1:] for row in conn.execute(sql.SQL('SELECT record_key,record_sha256,batch_id,archive_sha256 FROM {} WHERE record_key=ANY(%s)').format(
            sql.Identifier(schema, 'portable_capture_imports')), ([record_key(r) for r in records],)).fetchall()}
    package_by_key = {record_key(r):p for p in packages for r in p['records']}
    history = dict(conn.execute(sql.SQL('SELECT product_id,max(attempt_id) FROM {} WHERE product_id=ANY(%s) GROUP BY product_id').format(
        sql.Identifier(schema, 'crawl_attempts')), ([r['asin'] for r in records],)).fetchall())
    baselines = reserved_baselines(conn, records) if schema == 'crawl' else {}
    conflicts = []
    repeated = 0
    for r in records:
        key = record_key(r)
        owner_key = (r['asin'],r['node_id'],r['assignment_id'])
        baseline = baselines.get(owner_key)
        reserved_changed = owners.get(owner_key) == 'reserved' and (
            baseline is None or state.get(r['asin']) != ('assigned_remote',baseline['attempt_count'])
            or history.get(r['asin']) != baseline['last_attempt_id'])
        if key in known:
            package = package_by_key[key]
            if known[key] != (record_hash(r),package['batch_id'],package['archive_sha256']):
                conflicts.append({'asin': r['asin'], 'reason': 'same capture id has different content or bundle identity'})
            else:
                repeated += 1
        elif reserved_changed or not import_eligibility(r, state.get(r['asin']), owners, active_asins=active_asins) or (
                r['asin'] in history and owners.get(owner_key) != 'reserved'):
            conflicts.append({'asin': r['asin'], 'reason': 'target not fresh pending or not reserved for this node/assignment',
                              'queue_state': state.get(r['asin'])})
    return {'records': len(records), 'bundles': len(packages), 'outcomes': dict(Counter(r['outcome'] for r in records)),
            'already_imported': repeated, 'new_records': len(records)-repeated-len(conflicts),
            'conflicts': conflicts, 'ready': not conflicts}


def install_ledger(conn, schema='crawl'):
    from psycopg import sql
    conn.execute(sql.SQL('''CREATE TABLE IF NOT EXISTS {} (
        record_key text PRIMARY KEY,record_sha256 text NOT NULL,
        batch_id text NOT NULL,archive_sha256 text NOT NULL,
        attempt_id bigint NOT NULL UNIQUE REFERENCES {}(attempt_id),
        evidence_id bigint REFERENCES {}(evidence_id),
        imported_at timestamptz NOT NULL DEFAULT now())''').format(
        sql.Identifier(schema, 'portable_capture_imports'), sql.Identifier(schema, 'crawl_attempts'),
        sql.Identifier(schema, 'page_evidence')))


def apply(conn, packages, schema='crawl', fail_after=None, *, progress=None):
    """Caller owns transaction. Queue row locks serialize claims without changing source records."""
    from psycopg import sql
    from psycopg.types.json import Jsonb
    records = [r for p in packages for r in p['records']]
    def notify(event,**details):
        if progress is not None:
            progress(event,**details)
    # Import coordination only; unrelated to browser/network rate control.
    notify('stage',message='获取入库协调锁')
    conn.execute('SELECT pg_advisory_xact_lock(204182,710)')
    install_ledger(conn, schema)
    notify('stage',message='检查队列并获取记录锁')
    existing_state(conn, records, schema, lock=True)
    notify('stage',message='事务内复查任务归属和入库冲突')
    assessment = plan(conn, packages, schema, lock_ownership=True)
    if not assessment['ready']:
        raise ValueError('queue/import conflicts; inspect plan before importing')
    inserted = reused = evidence_rows = 0
    q, a, e, ledger = [sql.Identifier(schema, name) for name in
                      ('crawl_queue','crawl_attempts','page_evidence','portable_capture_imports')]
    for package_number,package in enumerate(packages,1):
        base = package['directory']
        if base is None:
            raise ValueError('receive to an archive directory before applying')
        notify('package_start',number=package_number,records=len(package['records']),batch_id=package['batch_id'])
        newly_imported = []
        for r in package['records']:
            key, fingerprint = record_key(r), record_hash(r)
            old = conn.execute(sql.SQL('SELECT record_sha256,attempt_id,evidence_id FROM {} WHERE record_key=%s').format(ledger), (key,)).fetchone()
            if old:
                if old[0] != fingerprint:
                    raise ValueError('capture content changed')
                if old[2] is not None:
                    row = conn.execute(sql.SQL('SELECT storage_path,encode(content_sha256,\'hex\') FROM {} WHERE evidence_id=%s').format(e),(old[2],)).fetchone()
                    if row is None or hashlib.sha256(gzip.decompress(Path(row[0]).read_bytes())).hexdigest() != row[1]:
                        raise ValueError('existing imported evidence is missing or changed')
                reused += 1
                notify('record_complete',inserted=False)
                continue
            metadata = {'portable_record_key': key, 'portable_record_sha256': fingerprint,
                'node_id': r['node_id'], 'assignment_id': r['assignment_id'], 'capture_id': r['capture_id'],
                'batch_id': package['batch_id'], 'archive_sha256': package['archive_sha256'],
                'product_request_dispatched': r['product_request_dispatched'],
                'dispatch_observation': r.get('dispatch_observation'), 'record': r}
            attempt_id = conn.execute(sql.SQL('''INSERT INTO {} (product_id,run_id,attempt_seq,requested_url,
                final_url,http_status,resolver_version,started_at,finished_at,outcome,error_message,
                attempt_kind,import_key,import_metadata) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'network',NULL,%s)
                RETURNING attempt_id''').format(a), (r['asin'], 'portable_'+key, 1, r['requested_url'],
                r['final_url'],r['http_status'],r['identity'].get('classifier_version', VERSION),
                timestamp(r['started_at']),timestamp(r['finished_at']),r['outcome'],
                None if r['outcome']=='success' else r['identity'].get('reason'),Jsonb(metadata))).fetchone()[0]
            final_id = None
            # Retain intermediate responses too; insert the terminal snapshot last for existing views.
            exchanges = [v for v in r['exchanges'] if v.get('kind')=='product' and v.get('storage_path')
                         and v['storage_path'] != r['snapshot_path']]
            if r['snapshot_path']:
                final = next(v for v in reversed(r['exchanges']) if v.get('storage_path')==r['snapshot_path'])
                exchanges.append(final)
            seen_paths = set()
            for exchange in exchanges:
                if exchange['storage_path'] in seen_paths:
                    continue
                seen_paths.add(exchange['storage_path'])
                path = safe_file(base, exchange['storage_path'])
                body = gzip.decompress(path.read_bytes())
                if hashlib.sha256(body).hexdigest()!=exchange['body_sha256']:
                    raise ValueError('snapshot changed before DB insertion')
                terminal = exchange['storage_path']==r['snapshot_path']
                identity = r['identity'] if terminal else {'page_kind':'intermediate','outcome':'intermediate_response'}
                evidence_id = conn.execute(sql.SQL('''INSERT INTO {} (product_id,attempt_id,url,final_url,
                    fetched_at,content_sha256,storage_path,content_bytes,http_status,content_type,
                    fetched_by,page_kind,identity_check,source_metadata,storage_format)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'live',%s,%s,%s,'gzip') RETURNING evidence_id''').format(e),
                    (r['asin'],attempt_id,r['requested_url'],exchange['url'],timestamp(exchange['received_at']),
                    bytes.fromhex(exchange['body_sha256']),str(path.resolve()),path.stat().st_size,
                    exchange['http_status'],exchange.get('content_type','text/html')[:128],identity['page_kind'],
                    Jsonb(identity),Jsonb({'portable_record_key':key,'role':'terminal' if terminal else 'intermediate',
                        'imported_at':dt.datetime.now(dt.timezone.utc).isoformat(),'original_relative_path':exchange['storage_path'],
                        'browser_capture':exchange.get('browser_capture',{}),'batch_id':package['batch_id']}))).fetchone()[0]
                evidence_rows += 1
                if terminal:
                    final_id = evidence_id
            state = result_queue_status(r)
            conn.execute(sql.SQL('''UPDATE {} SET crawl_status=%s,attempt_count=attempt_count+%s,
                last_attempt_at=%s,last_state_at=%s,next_retry_after=NULL,last_error=%s,
                source_route='route_a_live',notes='Portable live capture imported; paths refer to local archive'
                WHERE product_id=%s''').format(q), (state,int(r['product_request_dispatched']),
                timestamp(r['started_at']) if r['product_request_dispatched'] else None,timestamp(r['finished_at']),
                None if r['outcome']=='success' else r['identity'].get('reason'),r['asin']))
            conn.execute(sql.SQL('INSERT INTO {} (record_key,record_sha256,batch_id,archive_sha256,attempt_id,evidence_id) VALUES (%s,%s,%s,%s,%s,%s)').format(ledger),
                (key,fingerprint,package['batch_id'],package['archive_sha256'],attempt_id,final_id))
            newly_imported.append(r)
            inserted += 1
            notify('record_complete',inserted=True)
            if fail_after is not None and inserted>=fail_after:
                raise RuntimeError('injected import interruption for isolated validation')
        if schema == 'crawl':
            notify('stage',message='批量核对并更新当前包的任务归属')
            mark_imported_batch(conn, newly_imported)
        notify('package_complete')
    return {'inserted_attempts':inserted,'inserted_evidence':evidence_rows,'reused_attempts':reused}


def apply_by_package(connect, packages, *, schema='crawl', progress=None, checkpoint=None):
    """One DB transaction per bundle. The DB ledger, never a local file, is authoritative."""
    summary = dict(inserted_attempts=0,inserted_evidence=0,reused_attempts=0,
                   completed_packages=0,total_packages=len(packages),skipped_packages=0,
                   committed_records=0,commit_unit='bundle',completed_batch_ids=[])
    current = None
    def notify(event,**details):
        if progress is not None:
            progress(event,**details)
    def save(state,**details):
        if checkpoint is not None:
            snapshot = dict(summary,completed_batch_ids=list(summary['completed_batch_ids']))
            checkpoint(dict(state=state,database=snapshot,current_batch=current,
                            checkpoint_authority='database_capture_ledger',**details))
    try:
        save('importing')
        if schema == 'crawl':
            notify('stage',message='检查任务归属查询索引')
            ensure_assignment_index(connect)
        # Reuse a connection without implicitly holding a transaction across bundles.
        with connect(autocommit=True,options='-c statement_timeout=60000') as conn:
            for number,package in enumerate(packages,1):
                current = package['batch_id']
                count = len(package['records'])
                notify('package_start',number=number,records=count,batch_id=current)
                notify('stage',message='检查当前包的数据库入库台账')
                with conn.transaction():
                    assessment = plan(conn,[package],schema)
                    if not assessment['ready']:
                        raise ValueError('bundle import conflict; previously committed bundles are retained')
                    skipped = assessment['already_imported']==count
                    if skipped:
                        batch = dict(inserted_attempts=0,inserted_evidence=0,reused_attempts=count)
                    else:
                        def batch_progress(event,**details):
                            if event=='package_start':
                                details['number']=number
                            notify(event,**details)
                        batch = apply(conn,[package],schema,progress=batch_progress)
                        notify('committing')
                # Reached only after COMMIT is acknowledged. A lost acknowledgement
                # is reconciled from the per-record DB ledger on the next invocation.
                for key in ('inserted_attempts','inserted_evidence','reused_attempts'):
                    summary[key] += batch[key]
                summary['completed_packages'] += 1
                summary['committed_records'] += count
                summary['skipped_packages'] += int(skipped)
                summary['completed_batch_ids'].append(current)
                save('importing')
                if skipped:
                    notify('package_skipped',number=number,records=count)
                notify('package_committed',number=number,records=count,skipped=skipped)
        save('committed')
        notify('committed')
        return summary
    except BaseException as exc:
        # Even if the progress report is lost, previously committed DB rows remain
        # discoverable. Never overwrite the original interruption with report IO.
        try:
            save('interrupted' if isinstance(exc,KeyboardInterrupt) else 'failed',
                 error_type=type(exc).__name__,commit_reconciliation_required=True)
        except Exception:
            pass
        raise


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('mode',choices=('plan','apply'),nargs='?',default='plan')
    p.add_argument('--bundles',type=Path,default=ROOT/'data/exports')
    p.add_argument('--archive-root',type=Path,default=ROOT.parent/'task2_page_collection/pages/remote')
    p.add_argument('--project-root',type=Path,default=ROOT.parent)
    p.add_argument('--report',type=Path,default=ROOT/'reviews/import-plan.json')
    p.add_argument('--full-verify',action='store_true')
    args=p.parse_args()
    sys.path.insert(0,str(args.project_root/'task2_page_collection/scrapy/amazon_pages'))
    from amazon_pages.utils.stage2_db import connect
    connect = RetryingConnect(connect)
    if args.mode == 'apply':
        with Phase('入库查询索引检查'):
            ensure_assignment_index(connect)
    verification=BundleValidation(ROOT/'.local/validation-cache',force_full=args.full_verify)
    packages=load_packages(args.bundles,args.archive_root if args.mode=='apply' else None,verification=verification)
    if args.mode=='plan':
        with connect(options='-c default_transaction_read_only=on -c statement_timeout=60000') as conn:
            result=plan(conn,packages)
        result.update(production_database_writes=0,mode='plan')
    else:
        observer = ImportProgress(packages,per_package=True)
        with Phase('正式入库与事务提交',detail=observer.sample):
            result=apply_by_package(connect,packages,progress=observer,
                checkpoint=lambda value:atomic_json(args.report,value))
        result.update(mode='apply',production_database_committed=True)
    args.report.parent.mkdir(parents=True,exist_ok=True)
    args.report.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(result,ensure_ascii=True))


if __name__=='__main__':
    main()
