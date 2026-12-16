"""Pentaho adapters for sequential, transactional IMDb enrichment batches.

Reads frozen extracted rows and IMDb sources; never opens Amazon snapshots or
writes stage3/crawl. SQLite in WORK_DIR is the enrichment stage/checkpoint store.
"""
import argparse
import csv
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import time
from collections import Counter
from contextlib import contextmanager

import psutil
import imdb_library_policy as base
import imdb_parallel_recall as policy
import imdb_pilot_v2 as engine
import imdb_lookup as lookup

TASK = Path(__file__).resolve().parents[1]
WORKFLOW_VERSION = 'imdb-etl-v1'


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def atomic(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    os.replace(temporary, path)


def file_hash(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for block in iter(lambda: f.read(4 * 1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def owner():
    p = psutil.Process()
    parents = p.parents()
    java = next((a for a in parents if a.name().lower() in ('java.exe', 'javaw.exe')), None)
    p = java or p.parent() or p
    return dict(pid=p.pid, created=p.create_time())


def alive(record):
    try:
        return abs(psutil.Process(record['pid']).create_time() - record['created']) < .01
    except psutil.NoSuchProcess:
        return False


def acquire(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        old = read(path)
        if alive(old):
            raise RuntimeError('Another live job holds lock: ' + str(path))
        path.unlink()
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    with os.fdopen(fd, 'w', encoding='utf-8') as f:
        json.dump(owner(), f)


def release(path):
    path = Path(path)
    if path.exists():
        old = read(path)
        if old != owner() and alive(old):
            raise RuntimeError('Cannot release another live job lock')
        path.unlink()


def assert_owner(work):
    if read(work / 'active.lock') != owner():
        raise RuntimeError('Run the parent KJB first; WORK_DIR lock belongs to another process')


@contextmanager
def database(work):
    c = sqlite3.connect(work / 'enrichment.sqlite', timeout=30)
    try:
        c.execute('PRAGMA foreign_keys=ON')
        c.execute('PRAGMA synchronous=FULL')
        yield c
    finally:
        c.close()


def schema(c):
    c.execute('PRAGMA journal_mode=WAL')
    c.executescript('''
      CREATE TABLE IF NOT EXISTS etl_run(run_id TEXT PRIMARY KEY,signature TEXT NOT NULL,
        total INTEGER NOT NULL,last_batch INTEGER NOT NULL DEFAULT 0,created_at TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS batch(run_id TEXT,batch_no INTEGER,input_rows INTEGER,
        matched INTEGER,assertion_count INTEGER,match_seconds REAL,committed_at TEXT,
        PRIMARY KEY(run_id,batch_no),FOREIGN KEY(run_id) REFERENCES etl_run(run_id));
      CREATE TABLE IF NOT EXISTS result(run_id TEXT,seq INTEGER,asin TEXT,batch_no INTEGER,
        status TEXT,tconst TEXT,payload TEXT NOT NULL,PRIMARY KEY(run_id,seq),UNIQUE(run_id,asin),
        FOREIGN KEY(run_id,batch_no) REFERENCES batch(run_id,batch_no));
      CREATE TABLE IF NOT EXISTS candidate(run_id TEXT,seq INTEGER,payload TEXT NOT NULL,
        PRIMARY KEY(run_id,seq),FOREIGN KEY(run_id,seq) REFERENCES result(run_id,seq));
      CREATE TABLE IF NOT EXISTS assertion(assertion_id TEXT PRIMARY KEY,run_id TEXT,seq INTEGER,
        field_name TEXT,member_no INTEGER,payload TEXT NOT NULL,
        UNIQUE(run_id,seq,field_name,member_no),
        FOREIGN KEY(run_id,seq) REFERENCES result(run_id,seq));
      CREATE TABLE IF NOT EXISTS effective(run_id TEXT,seq INTEGER,payload TEXT NOT NULL,
        PRIMARY KEY(run_id,seq),FOREIGN KEY(run_id,seq) REFERENCES result(run_id,seq));
      CREATE INDEX IF NOT EXISTS result_batch ON result(run_id,batch_no);
      CREATE INDEX IF NOT EXISTS assertion_product ON assertion(run_id,seq);
    ''')


def normalize(product):
    """Convert the existing product-grain review export to the pilot input model."""
    if 'fields' in product and 'source' in product:
        return dict(product)
    p = product
    fields = {}
    for name, item in p['field_assertions'].items():
        value = item.get('normalized_value')
        values = value if isinstance(value, list) else [value]
        fields[name] = [dict(member_no=i, raw=item.get('raw_value'), value=v,
                             location=item.get('field_location'), quality=item.get('quality', 'extracted'))
                        for i, v in enumerate(values, 1) if v is not None and v != '']
    return dict(seq=p['seq'], upstream_batch=p['batch_no'], asin=p['asin'],
                evidence_id=p['evidence_id'], raw_title=p['raw_title'],
                normalized_title=p['normalized_title'], content_class=p['content_class'],
                page_status=p['page_status'], quality_state=p['quality_state'],
                rule_version=p['rule_version'], run_id=p['run_id'], fields=fields,
                credits=[dict(c, name=' '.join(c['raw_name'].split())) for c in p['credits']],
                source=dict(seq=p['seq'], url=p['source_url'], asin=p['asin'], path=p['snapshot_path'],
                            sha256=p['source_sha256'], fetched_at=p['fetched_at'],
                            evidence_id=p['evidence_id'], http_status=p['source_http_status'],
                            capture_status=p['capture_status']))


def freeze(args):
    work = args.work
    sources = lookup.metadata()
    if args.mode == 'pilot':
        path = TASK / 'output/imdb_pilot1000/sample.json'
        products = read(path)
        sample_hash = file_hash(path)
        summary = read(TASK / 'output/imdb_pilot1000_v5/matching_summary.json')
        if len(products) != 1000 or sample_hash != summary['input_sha256']:
            raise ValueError('Pilot sample changed; rebuild/evaluate source caches first')
        if any(summary['imdb_snapshots'][n]['sha256'] != sources[n]['sha256'] for n in sources):
            raise ValueError('Pilot IMDb source version differs from cache')
        # Verify cached source profiles/relations are bound to this sample/source.
        rel = read(TASK / 'output/imdb_pilot1000_v5/person_work_relations.json')
        wanted = [sorted(set().union(*(base.credits(p, roles) for p in products)))
                  for roles in ({'director'}, {'actor', 'starring'})]
        expected = hashlib.sha256(json.dumps(wanted + [{n: m['sha256'] for n, m in sources.items()}],
                                             sort_keys=True).encode()).hexdigest()
        if rel['signature'] != expected:
            raise ValueError('Pilot person relationship cache differs')
        cache = read(TASK / 'output/imdb_pilot1000_v5/merged_candidates_cache.json')
        expected = hashlib.sha256(json.dumps([policy.CANDIDATE_VERSION,
                      {n: m['sha256'] for n, m in sources.items()}, sample_hash], sort_keys=True).encode()).hexdigest()
        if cache['signature'] != expected:
            raise ValueError('Pilot candidate source cache differs')
        scope = dict(kind='pilot', sample_sha256=sample_hash)
        inputs = []
        for start in range(0, len(products), 100):
            file = work / 'input' / f'{start // 100 + 1:06d}.json'
            atomic(file, products[start:start + 100])
            inputs.append((file, len(products[start:start + 100])))
        upstream = products[0]['run_id']
    else:
        source_work = args.source_work
        latest = read(source_work / 'latest.json')
        original = read(source_work / 'manifest.json')
        if latest['run_id'] == '' or original['version'] != 'stage3-v6':
            raise ValueError('Expected committed stage3-v6 exports')
        available = min(latest['batch'] * 100, original['total'])
        total = min(args.input_limit, available) if args.input_limit else available
        if total < 1:
            raise ValueError('No committed extraction rows available')
        inputs = []
        for n in range(1, (total + 99) // 100 + 1):
            inputs.append((source_work / 'batches' / f'{n:06d}.products.json', min(100, total - (n-1)*100)))
        upstream = latest['run_id']
        scope = dict(kind='full')
    index = args.index if args.index else lookup.DATA / ('enrichment_pilot_lookup.sqlite' if args.mode == 'pilot'
                                                        else 'enrichment_full_lookup.sqlite')
    batches = []
    seen = set()
    last_seq = 0
    for n, (file, count) in enumerate(inputs, 1):
        data = read(file)
        products = [normalize(p) for p in data[:count]]
        if len(products) != count:
            raise ValueError('Incomplete extracted batch: ' + str(file))
        for p in products:
            if p['seq'] <= last_seq or p['asin'] in seen or p['run_id'] != upstream:
                raise ValueError('Unordered, duplicate or mixed-run source products')
            last_seq = p['seq']
            seen.add(p['asin'])
            if args.mode == 'full' and p['seq'] != len(seen):
                raise ValueError('Gap in committed source prefix')
        batches.append(dict(batch=n, path=str(file.resolve()), sha256=file_hash(file), rows=count,
                            seqs=[p['seq'] for p in products], asins=[p['asin'] for p in products]))
        if n % 100 == 0:
            print(lookup.dumps(dict(event='freeze_progress', batches=n, rows=len(seen))), flush=True)
    identity = dict(workflow=WORKFLOW_VERSION, rule=policy.VERSION, packages=base.PACKAGES,
                    input_limit=args.input_limit,
                    upstream_run_id=upstream, mode=args.mode, batches=batches, sources=sources,
                    index=str(index.resolve()), index_signature=lookup.signature(sources, scope), scope=scope)
    identity['run_id'] = lookup.digest(identity)
    identity['total'] = sum(b['rows'] for b in batches)
    atomic(work / 'manifest.json', identity)
    return identity


def validate_manifest(args):
    m = read(args.work / 'manifest.json')
    core = {k: v for k, v in m.items() if k not in ('run_id', 'total')}
    if lookup.digest(core) != m['run_id'] or m['total'] != sum(b['rows'] for b in m['batches']):
        raise ValueError('Frozen manifest modified')
    if (m['workflow'] != WORKFLOW_VERSION or m['rule'] != policy.VERSION
            or m['packages'] != base.PACKAGES or m['mode'] != args.mode):
        raise ValueError('Workflow/rule/dependency/input mode changed; use a new WORK_DIR')
    if m.get('input_limit', 0) != args.input_limit:
        raise ValueError('INPUT_LIMIT differs from frozen manifest; use the original value or a new WORK_DIR')
    current = lookup.metadata()
    if current != m['sources']:
        raise ValueError('IMDb metadata changed; use a new WORK_DIR/index')
    if args.index and str(args.index.resolve()) != m['index']:
        raise ValueError('INDEX differs from frozen manifest')
    if args.mode == 'full' and args.source_work.resolve() != Path(m['batches'][0]['path']).parent.parent:
        raise ValueError('SOURCE_WORK differs from frozen manifest')
    return m


def init(args):
    work = args.work
    work.mkdir(parents=True, exist_ok=True)
    acquire(work / 'active.lock')
    try:
        m = validate_manifest(args) if (work / 'manifest.json').exists() else freeze(args)
        base.build_index(m['sources'])
        index = Path(m['index'])
        lock = index.with_suffix(index.suffix + '.lock')
        acquire(lock)
        try:
            lookup.prepare(index, m['sources'], m['scope'],
                           TASK / 'output/imdb_pilot1000_v5' if args.mode == 'pilot' else None)
        finally:
            release(lock)
        with database(work) as c:
            schema(c)
            c.execute('INSERT OR IGNORE INTO etl_run VALUES (?,?,?,0,?)',
                      (m['run_id'], lookup.dumps(m), m['total'], now()))
            c.commit()
            last = c.execute('SELECT last_batch FROM etl_run WHERE run_id=?', (m['run_id'],)).fetchone()[0]
            if c.execute('SELECT count(*) FROM etl_run').fetchone()[0] != 1:
                raise ValueError('WORK_DIR contains another run')
        pending = list(range(last + 1, len(m['batches']) + 1))
        if args.max_batches:
            pending = pending[:args.max_batches]
        with (work / 'batch_plan.csv').open('w', encoding='utf-8', newline='') as f:
            writer = csv.writer(f)
            writer.writerow(['batch_no'])
            writer.writerows((n,) for n in pending)
        flag = work / 'batch_plan.flag'
        if pending:
            flag.write_text('pending', encoding='ascii')
        else:
            flag.unlink(missing_ok=True)
        atomic(work / 'session.json', dict(started_at=now(), start_batch=last + 1,
                                         planned_batches=len(pending), max_batches=args.max_batches))
        status(args)
        print(lookup.dumps(dict(event='init', total=m['total'], completed_batches=last,
                                planned_batches=len(pending), mode=args.mode)), flush=True)
    except BaseException:
        release(work / 'active.lock')
        raise


def next_input(args, m):
    with database(args.work) as c:
        last = c.execute('SELECT last_batch FROM etl_run WHERE run_id=?', (m['run_id'],)).fetchone()[0]
    if last >= len(m['batches']):
        raise ValueError('No pending batch; rerun the parent job to refresh its plan')
    item = m['batches'][last]
    path = Path(item['path'])
    if file_hash(path) != item['sha256']:
        raise ValueError('Frozen extracted source changed: ' + str(path))
    products = [normalize(p) for p in read(path)[:item['rows']]]
    for ordinal, p in enumerate(products, 1):
        p['pilot_seq'] = last * 100 + ordinal
    if [p['seq'] for p in products] != item['seqs'] or [p['asin'] for p in products] != item['asins']:
        raise ValueError('Input batch identity mismatch')
    return last, item, products


def stop_if_requested(work):
    """Acknowledge an operator stop before opening the next batch transaction."""
    flag = work / 'stop_after_batch.flag'
    if not flag.exists():
        return
    request = read(flag)
    with database(work) as c:
        run_id, last = c.execute('SELECT run_id,last_batch FROM etl_run').fetchone()
    atomic(work / 'stop_acknowledged.json', dict(request_id=request['request_id'],
           run_id=run_id, last_batch=last, acknowledged_at=now(),
           state='stopped_before_next_batch'))
    raise RuntimeError('Operator requested stop at batch boundary; committed data retained')


def match(args):
    assert_owner(args.work)
    stop_if_requested(args.work)
    m = validate_manifest(args)
    last, item, products = next_input(args, m)
    started = time.perf_counter()
    destination = args.work / 'pending'
    engine.main(output_dir=destination, rule_version=policy.VERSION,
                adapter=lookup.Adapter(m['index'], m['index_signature']), input_products=products,
                source_metadata=m['sources'], local_scope=dict(upstream_run_id=m['upstream_run_id'],
                    scope='v5 does not veto duplicate product titles', counts={}),
                input_sha256=item['sha256'], run_id_override=m['run_id'], batch_offset=last)
    expected = dict(previous=last, batch=item['batch'], input_sha256=item['sha256'], run_id=m['run_id'],
                    match_seconds=round(time.perf_counter() - started, 4))
    files = [f'batch_{item["batch"]:06d}.{suffix}.json' for suffix in ('results', 'candidates', 'assertions')]
    files += ['enriched_view.json']
    expected['outputs'] = {name: file_hash(destination / name) for name in files}
    atomic(args.work / 'current.json', expected)
    # This CSV is read and checked by a native PDI transformation before commit.
    with (args.work / 'quality_input.csv').open('w', encoding='utf-8', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(['input_rows', 'result_rows', 'candidate_rows', 'view_rows', 'assertions'])
        writer.writerow([item['rows'], len(read(destination / files[0])), len(read(destination / files[1])),
                         len(read(destination / 'enriched_view.json')), len(read(destination / files[2]))])
    (args.work / 'quality_checked.csv').unlink(missing_ok=True)
    print(lookup.dumps(dict(event='match_ready', batch=item['batch'], rows=item['rows'],
                            seconds=expected['match_seconds'])), flush=True)


def commit(args):
    assert_owner(args.work)
    m = validate_manifest(args)
    ctx = read(args.work / 'current.json')
    if ctx['run_id'] != m['run_id']:
        raise ValueError('Current batch belongs to another run')
    last, item, products = next_input(args, m)
    if ctx['previous'] != last or ctx['batch'] != item['batch'] or ctx['input_sha256'] != item['sha256']:
        raise ValueError('Stale current batch/checkpoint; rerun parent job')
    destination = args.work / 'pending'
    for name, sha in ctx['outputs'].items():
        if file_hash(destination / name) != sha:
            raise ValueError('Computed output changed: ' + name)
    stem = f'batch_{item["batch"]:06d}'
    rows = read(destination / (stem + '.results.json'))
    candidates = read(destination / (stem + '.candidates.json'))
    assertions = read(destination / (stem + '.assertions.json'))
    views = read(destination / 'enriched_view.json')
    with (args.work / 'quality_checked.csv').open(encoding='utf-8-sig', newline='') as f:
        checked = list(csv.DictReader(f))
    if len(checked) != 1 or checked[0]['quality_ok'] != 'Y':
        raise ValueError('Native PDI batch quality gate did not pass')
    for key, expected in [('input_rows', item['rows']), ('result_rows', len(rows)),
                          ('candidate_rows', len(candidates)), ('view_rows', len(views)),
                          ('assertions', len(assertions))]:
        if int(checked[0][key]) != expected:
            raise ValueError('PDI quality count differs: ' + key)
    if len(rows) != item['rows']:
        raise ValueError('Input/result count differs')
    identities = [(p['seq'], p['asin']) for p in products]
    for values in (rows, candidates, views):
        if [(r['seq'], r['asin']) for r in values] != identities:
            raise ValueError('Missing, duplicate or reordered output')
    chosen = {r['seq']: r for r in rows}
    allowed_status = {'matched_title_unique', 'matched_supporting_evidence', 'unidentified', 'not_ready', 'not_applicable'}
    for row in rows:
        if row['run_id'] != m['run_id'] or row['rule_version'] != m['rule'] or row['status'] not in allowed_status:
            raise ValueError('Unexpected result rule/status/run')
        if bool(row['tconst']) != row['status'].startswith('matched_'):
            raise ValueError('Status/IMDb identity differs')
    ids = set()
    for a in assertions:
        if (a['assertion_id'] in ids or a['seq'] not in chosen or a['run_id'] != m['run_id']
                or not a['tconst'] or a['tconst'] != chosen[a['seq']]['tconst']
                or a['rule_version'] != m['rule'] or a['source']['source_system'] != 'imdb'):
            raise ValueError('Invalid/duplicate assertion identity or lineage')
        ids.add(a['assertion_id'])
    at = now()
    matched = sum(bool(r['tconst']) for r in rows)
    with database(args.work) as c:
        with c:
            c.execute('BEGIN IMMEDIATE')
            actual = c.execute('SELECT last_batch FROM etl_run WHERE run_id=?', (m['run_id'],)).fetchone()[0]
            if actual != last:
                raise ValueError('Checkpoint changed; another coordinator may be running')
            c.execute('INSERT INTO batch VALUES (?,?,?,?,?,?,?)',
                      (m['run_id'], item['batch'], len(rows), matched, len(assertions), ctx['match_seconds'], at))
            c.executemany('INSERT INTO result VALUES (?,?,?,?,?,?,?)',
                          ((m['run_id'], r['seq'], r['asin'], item['batch'], r['status'], r['tconst'], lookup.dumps(r)) for r in rows))
            for table, values in [('candidate', candidates), ('effective', views)]:
                c.executemany(f'INSERT INTO {table} VALUES (?,?,?)',
                              ((m['run_id'], r['seq'], lookup.dumps(r)) for r in values))
            c.executemany('INSERT INTO assertion VALUES (?,?,?,?,?,?)',
                          ((a['assertion_id'], m['run_id'], a['seq'], a['field_name'], a['member_no'], lookup.dumps(a)) for a in assertions))
            c.execute('UPDATE etl_run SET last_batch=? WHERE run_id=?', (item['batch'], m['run_id']))
            if args.fail_before_commit:
                raise RuntimeError('TEST interrupted before atomic commit')
    if args.fail_after_commit:
        raise RuntimeError('TEST interrupted after atomic commit before report export')
    # Database is authoritative. These bounded exports can be rebuilt after a crash.
    status(args)
    # Pending JSON is a transport to the transaction, not an archival copy.
    # Only discard this batch after both commit and status/export succeeded.
    for name in ctx['outputs']:
        path = destination / name
        if path.parent.resolve() != destination.resolve():
            raise ValueError('Pending output escapes work directory')
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            print(lookup.dumps(dict(event='pending_cleanup_warning', file=name,
                                    error=str(exc))), flush=True)
    print(lookup.dumps(dict(event='committed', batch=item['batch'], rows=len(rows), matched=matched,
                            assertions=len(assertions))), flush=True)


def export_batch(work, run_id, number, details=True):
    with database(work) as c:
        exports = [('result', 'results'), ('effective', 'enriched')]
        if details:
            exports.append(('candidate', 'candidates'))
        for table, suffix in exports:
            rows = c.execute(f'''SELECT t.payload FROM {table} t JOIN result r
                ON r.run_id=t.run_id AND r.seq=t.seq WHERE r.run_id=? AND r.batch_no=? ORDER BY r.seq''', (run_id, number))
            atomic(work / 'batches' / f'{number:06d}.{suffix}.json', [json.loads(row[0]) for row in rows])
        if details:
            rows = c.execute('''SELECT a.payload FROM assertion a JOIN result r ON r.run_id=a.run_id AND r.seq=a.seq
                WHERE r.run_id=? AND r.batch_no=? ORDER BY a.seq,a.field_name,a.member_no''', (run_id, number))
            atomic(work / 'batches' / f'{number:06d}.assertions.json', [json.loads(row[0]) for row in rows])


def status(args, publish=True):
    m = read(args.work / 'manifest.json')
    with database(args.work) as c:
        last = c.execute('SELECT last_batch FROM etl_run WHERE run_id=?', (m['run_id'],)).fetchone()[0]
        rows = c.execute('SELECT count(*),count(DISTINCT asin) FROM result WHERE run_id=?', (m['run_id'],)).fetchone()
        sums = c.execute('SELECT count(*),coalesce(sum(input_rows),0),coalesce(sum(assertion_count),0) FROM batch WHERE run_id=?', (m['run_id'],)).fetchone()
        assertions = c.execute('SELECT count(*) FROM assertion WHERE run_id=?', (m['run_id'],)).fetchone()[0]
        statuses = dict(c.execute('SELECT status,count(*) FROM result WHERE run_id=? GROUP BY status', (m['run_id'],)))
        if (last != sums[0] or rows[0] != sums[1] or rows[0] != rows[1]
                or assertions != sums[2] or rows[0] != sum(b['rows'] for b in m['batches'][:last])):
            raise ValueError('Stored row/batch/assertion counts do not conserve')
    report = dict(run_id=m['run_id'], rule_version=m['rule'], total=m['total'], last_batch=last,
                  committed_rows=rows[0], remaining=m['total']-rows[0], assertions=assertions,
                  statuses=statuses, checked_at=now(), checkpoint_store='enrichment.sqlite', mode=m['mode'])
    if publish:
        atomic(args.work / 'latest.json', report)
    if publish and last:
        export_batch(args.work, m['run_id'], last, details=m['mode'] == 'pilot')
    return report


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('action', choices=['init', 'match', 'commit', 'finish', 'status'])
    p.add_argument('--work', type=Path, required=True)
    p.add_argument('--mode', choices=['pilot', 'full'], default='pilot')
    p.add_argument('--max-batches', type=int, default=0)
    p.add_argument('--input-limit', type=int, default=0)
    p.add_argument('--source-work', type=Path, default=TASK / 'output/full_v6')
    p.add_argument('--index', type=Path)
    p.add_argument('--fail-before-commit', action='store_true')
    p.add_argument('--fail-after-commit', action='store_true')
    args = p.parse_args()
    args.work = args.work.resolve()
    if args.work == TASK or TASK not in args.work.parents or args.max_batches < 0 or args.input_limit < 0:
        p.error('WORK_DIR must be a dedicated task3_data_integration subdirectory; limits must be nonnegative')
    if args.mode == 'pilot' and args.input_limit not in (0, 1000):
        p.error('Pilot input is the fixed 1000; limit sessions with MAX_BATCHES instead')
    if args.action == 'finish':
        assert_owner(args.work)
        try:
            print(lookup.dumps(status(args)), flush=True)
        finally:
            release(args.work / 'active.lock')
    elif args.action == 'status':
        print(lookup.dumps(status(args, publish=False)), flush=True)
    else:
        globals()[args.action](args)


if __name__ == '__main__':
    main()
