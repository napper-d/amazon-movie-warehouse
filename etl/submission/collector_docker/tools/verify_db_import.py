"""Read-only audit of portable captures in the local production database."""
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
from tools.import_results import load_packages, record_hash, record_key, timestamp, result_queue_status


class VerificationReadError(RuntimeError):
    def __init__(self,message,details):
        super().__init__(message)
        self.details=details


class VerificationMismatch(ValueError):
    def __init__(self,message,details):
        super().__init__(message)
        self.details=details


def verify_import(conn, packages, archive_root, *, batch_size=200, progress=None):
    from psycopg.rows import dict_row
    if not 1<=batch_size<=2000:
        raise ValueError('invalid verification batch size')
    archive_root = Path(archive_root).resolve()
    expected = {record_key(r): (r, p) for p in packages for r in p['records']}
    keys = list(expected)
    ids = [r['asin'] for r, _ in expected.values()]
    def notify(stage,completed,total):
        if progress is not None:
            progress(stage=stage,completed=completed,total=total)
    with conn.cursor(row_factory=dict_row) as cur:
        def read(statement,values,stage):
            rows=[]
            for start in range(0,len(values),batch_size):
                end=min(start+batch_size,len(values))
                notify(stage,start,len(values))
                try:
                    rows.extend(cur.execute(statement,(values[start:end],)).fetchall())
                except Exception as exc:
                    details=dict(stage=stage,batch_start=start+1,batch_end=end,total=len(values),
                                 error_type=type(exc).__name__,sqlstate=getattr(exc,'sqlstate',None))
                    raise VerificationReadError(f'{stage}失败（第 {start+1}–{end}/{len(values)} 条，{type(exc).__name__}）；入库提交结果保留。',details) from exc
                notify(stage,end,len(values))
            return rows
        ledger = read('SELECT * FROM crawl.portable_capture_imports WHERE record_key=ANY(%s)',keys,'读取入库台账')
        attempt_ids = [v['attempt_id'] for v in ledger]
        attempts = read('SELECT * FROM crawl.crawl_attempts WHERE attempt_id=ANY(%s)',attempt_ids,'读取本次采集尝试')
        history = read('SELECT * FROM crawl.crawl_attempts WHERE product_id=ANY(%s)',ids,'读取历史尝试计数')
        reservations = read('SELECT i.product_id,i.node_id,i.assignment_id,a.payload FROM crawl.remote_assignment_items i '
            'JOIN crawl.remote_assignments a USING(node_id,assignment_id) WHERE i.product_id=ANY(%s)',ids,'读取分配计数基线')
        evidence = read("SELECT *,encode(content_sha256,'hex') AS body_hash FROM crawl.page_evidence WHERE attempt_id=ANY(%s)",attempt_ids,'读取快照证据')
        queue = read('SELECT * FROM crawl.crawl_queue WHERE product_id=ANY(%s)',ids,'读取队列状态')
        views = read('SELECT asin,attempt_id,evidence_id,processing_status,queue_status FROM crawl.page_acquisition_current WHERE asin=ANY(%s)',ids,'核对当前结果视图')

    context={}
    def require(condition, message):
        if not condition:
            raise VerificationMismatch(message,dict(context))

    require(len(ledger) == len(expected), 'missing import ledger records')
    require(len(attempts) == len(expected), 'missing or additional attempts for selected ASINs')
    require(len(queue) == len(views) == len(expected), 'missing queue or current-view rows')
    by_attempt = {v['attempt_id']: v for v in attempts}
    by_evidence = {v['evidence_id']: v for v in evidence}
    by_asin = {v['product_id']: v for v in queue}
    by_view = {v['asin']: v for v in views}
    history_by_id = {v['attempt_id']: v for v in history}
    baselines = {(v['product_id'],v['node_id'],v['assignment_id']): v['payload'].get('retry_baseline', {}).get(
        v['product_id'], {}).get('attempt_count',0) for v in reservations}
    evidence_by_attempt={}
    for row in evidence:
        evidence_by_attempt.setdefault(row['attempt_id'],[]).append(row)
    expected_evidence_ids = set()
    notify('核对入库记录与本机快照',0,len(ledger))
    for number,entry in enumerate(ledger,1):
        r, p = expected[entry['record_key']]
        context=dict(asin=r['asin'],batch_id=p['batch_id'],capture_id=r['capture_id'],attempt_id=entry['attempt_id'])
        a, q, v = by_attempt[entry['attempt_id']], by_asin[r['asin']], by_view[r['asin']]
        require(entry['record_sha256'] == record_hash(r), 'record fingerprint differs')
        require(entry['batch_id'] == p['batch_id'] and entry['archive_sha256'] == p['archive_sha256'], 'package provenance differs')
        require(a['product_id'] == r['asin'] and a['attempt_kind'] == 'network', 'attempt provenance differs')
        require(a['started_at'] == timestamp(r['started_at']) and a['finished_at'] == timestamp(r['finished_at']), 'attempt timestamps differ')
        require(a['http_status'] == r['http_status'] and a['outcome'] == r['outcome'], 'attempt status differs')
        require(a['requested_url'] == r['requested_url'] and a['final_url'] == r['final_url'], 'attempt URLs differ')
        require(a['import_metadata']['portable_record_key'] == entry['record_key'], 'attempt import identity differs')
        expected_count = baselines.get((r['asin'],r['node_id'],r['assignment_id']),0)+int(r['product_request_dispatched'])
        if v['attempt_id'] == entry['attempt_id']:
            require(q['crawl_status'] == result_queue_status(r), 'queue status differs')
            require(q['attempt_count'] == expected_count, 'queue attempt counter differs')
            require(q['last_attempt_at'] == (timestamp(r['started_at']) if r['product_request_dispatched'] else None)
                    and q['last_state_at'] == timestamp(r['finished_at']), 'queue timestamps differ')
            require(v['evidence_id'] == entry['evidence_id'], 'view does not select imported terminal response')
            require(v['processing_status'] == r['outcome'] and v['queue_status'] == q['crawl_status'], 'view status differs')
        else:
            newer = history_by_id.get(v['attempt_id'])
            require(newer and newer['product_id'] == r['asin'] and newer['started_at'] >= a['started_at'],
                    'current view is not a newer attempt for this product')
            require(q['attempt_count'] >= expected_count, 'historical attempt count was lost')
        if r['snapshot_path']:
            terminal = by_evidence[entry['evidence_id']]
            require(terminal['body_hash'] == r['body_sha256'] and terminal['fetched_at'] == timestamp(r['original_fetched_at']), 'terminal response differs')
        else:
            require(entry['evidence_id'] is None, 'unexpected terminal response')
        exchanges = {e['storage_path']: e for e in r['exchanges']
                     if e.get('storage_path') and (e.get('kind') == 'product' or e['storage_path'] == r['snapshot_path'])}
        actual = evidence_by_attempt.get(entry['attempt_id'],[])
        require(len(actual) == len(exchanges), 'response count differs')
        for e in actual:
            relative = e['source_metadata']['original_relative_path']
            exchange = exchanges[relative]
            path = Path(e['storage_path'])
            expected_path = (archive_root/p['batch_id']/relative).resolve()
            require(path.is_absolute() and path.resolve() == expected_path and expected_path.is_relative_to(archive_root), 'noncanonical archive path')
            compressed = path.read_bytes()
            require(hashlib.sha256(gzip.decompress(compressed)).hexdigest() == e['body_hash'] == exchange['body_sha256'], 'snapshot hash differs')
            require(len(compressed) == e['content_bytes'], 'stored file size differs')
            require(e['fetched_at'] == timestamp(exchange['received_at']) and e['http_status'] == exchange['http_status'], 'response timestamp or HTTP status differs')
            require(e['fetched_by'] == 'live' and e['storage_format'] == 'gzip', 'evidence provenance differs')
            expected_evidence_ids.add(e['evidence_id'])
        if number%batch_size==0 or number==len(ledger):
            notify('核对入库记录与本机快照',number,len(ledger))
    require(expected_evidence_ids == set(by_evidence), 'unaccounted evidence')
    result = {
        'valid': True,
        'verified_at': dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).isoformat(),
        'records': len(expected), 'attempts': len(attempts), 'evidence': len(evidence),
        'batches': dict(Counter(v['batch_id'] for v in ledger)),
        'outcomes': dict(Counter(v['outcome'] for v in attempts)),
        'queue_statuses': dict(Counter(v['crawl_status'] for v in queue)),
        'view_statuses': dict(Counter(v['processing_status'] for v in views)),
        'network_attempt_count_sum': sum(v['attempt_count'] for v in queue),
        'local_paths_and_hashes_verified': len(evidence),
        'terminal_view_rows_verified': len(views),
        'source_timestamps_preserved': True,
        'running_attempts': sum(v['outcome'] == 'running' for v in attempts),
        'fetching_queue_rows': sum(v['crawl_status'] == 'fetching' for v in queue),
        'archive_root': str(archive_root),
        'verification_database_writes': 0, 'website_requests': 0,
        'database_read_batch_size':batch_size,
    }
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bundles', type=Path, default=ROOT/'data/exports')
    parser.add_argument('--archive-root', type=Path, default=ROOT.parent/'task2_page_collection/pages/remote')
    parser.add_argument('--project-root', type=Path, default=ROOT.parent)
    parser.add_argument('--report', type=Path, default=ROOT/'reviews/formal-import-verification.json')
    args = parser.parse_args()
    sys.path.insert(0, str(args.project_root/'task2_page_collection/scrapy/amazon_pages'))
    from amazon_pages.utils.stage2_db import connect
    packages = load_packages(args.bundles)
    with connect(options='-c default_transaction_read_only=on -c statement_timeout=60000') as conn:
        conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ')
        result = verify_import(conn,packages,args.archive_root)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(result, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
    print(json.dumps(result, ensure_ascii=True))


if __name__ == '__main__':
    main()
