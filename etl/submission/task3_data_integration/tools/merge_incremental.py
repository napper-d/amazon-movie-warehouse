"""Incremental lifecycle for the shared merge job. Pair rules live in entity_merge_etl.

The baseline and final person projection are immutable inputs. A consistent SQLite
backup is materialized only on the user's first launch. Existing groups/IDs stay
fixed; new nodes may join one supported group, never bridge existing groups.
"""
import csv
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import uuid

import entity_merge_etl as base
import person_identity_rules as person_rules

POLICY = 'append-to-frozen-groups-v1'
atomic = base.atomic
parser = base.parser
status = base.status
EXTRA_SCHEMA = '''
CREATE TABLE delta_run(id INTEGER PRIMARY KEY CHECK(id=1),signature TEXT NOT NULL);
CREATE TABLE delta_product(asin TEXT PRIMARY KEY,ordinal INTEGER UNIQUE NOT NULL,old_payload TEXT);
CREATE TABLE delta_credit(cid TEXT PRIMARY KEY,ordinal INTEGER UNIQUE NOT NULL);
CREATE TABLE delta_decision(kind TEXT,left_id TEXT,right_id TEXT,PRIMARY KEY(kind,left_id,right_id));
CREATE TABLE acquisition_update(asin TEXT PRIMARY KEY,payload TEXT NOT NULL);
CREATE TABLE inherited_person_decision(source_rowid INTEGER PRIMARY KEY,effective_decision TEXT,reason TEXT);
CREATE INDEX delta_movie_group ON movie_group(movie_id,asin);
CREATE INDEX delta_person_group ON person_group(person_id,cid);
'''


def readonly(path):
    c = sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro', uri=True, isolation_level=None)
    c.row_factory = sqlite3.Row
    return c


def file_identity(path):
    path = Path(path).resolve()
    info = {}
    for suffix in ('', '-wal'):
        p = Path(str(path)+suffix)
        if p.exists():
            s = p.stat(); info[suffix or 'main'] = [s.st_size, s.st_mtime_ns]
    return dict(path=str(path), files=info)


def task_config():
    path = Path(os.environ['MERGE_TASK_CONFIG']).resolve()
    cfg = base.read(path)
    if 'tasks' in cfg:
        selected = os.environ.get('MERGE_TASK_ID') or cfg['active_task']
        matches = [t for t in cfg['tasks'] if t['id'] == selected]
        if len(matches) != 1: raise ValueError('Unknown/duplicate merge task')
        cfg = matches[0]
    if cfg['mode'] != 'incremental': raise ValueError('Expected incremental task configuration')
    for name in ('work_dir', 'source_work', 'baseline_database', 'person_database', 'metadata_changes'):
        if cfg.get(name):
            p = Path(cfg[name]); cfg[name] = str((p if p.is_absolute() else base.TASK/p).resolve())
    return cfg


def configuration(args):
    cfg = task_config()
    if str(args.work) != cfg['work_dir'] or str(args.source_work) != cfg['source_work']:
        raise ValueError('CLI paths differ from task configuration')
    original = base.configuration(args)  # Same completed enrichment gate and source adapter.
    baseline, person = Path(cfg['baseline_database']), Path(cfg['person_database'])
    if args.work in {baseline.parent, person.parent, args.source_work}:
        raise ValueError('Incremental output must be separate from all input databases')
    with readonly(baseline) as c:
        phases = c.execute('SELECT finalized FROM phase').fetchall()
        if len(phases) != 3 or not all(x[0] for x in phases): raise ValueError('Finish baseline first')
        run = dict(c.execute('SELECT run_id,total FROM run').fetchone())
    with readonly(person) as c:
        row = c.execute('SELECT signature,complete FROM update_run WHERE id=1').fetchone()
        if not row or not row['complete']: raise ValueError('Finish final person projection first')
        sig = json.loads(row['signature'])
        recorded_source = Path(sig['source']).resolve()
        if sig['source_run_id'] != run['run_id'] or (recorded_source != baseline and recorded_source.exists()):
            raise ValueError('Final person projection belongs to another baseline')
        current = file_identity(baseline)['files']
        if (sig['source_size'], sig['source_mtime_ns']) != tuple(current['main']):
            raise ValueError('Baseline changed after final person projection')
        wal=current.get('-wal',[0,0])
        if sig.get('wal_size',0) != wal[0] or (wal[0] and sig.get('wal_mtime_ns',0) != wal[1]):
            raise ValueError('Baseline WAL changed after final person projection')
        if sig['rule'] != person_rules.VERSION: raise ValueError('Person rule differs')
    original.update(processing_mode='incremental', policy=POLICY, baseline=file_identity(baseline),
                    final_person=file_identity(person), baseline_run=run,
                    adapter_sha256=base.sha(Path(__file__)), person_rule_sha256=base.sha(base.TASK/'tools/person_identity_rules.py'),
                    task=cfg)
    if cfg.get('metadata_changes'): original['metadata_sha256'] = base.sha(cfg['metadata_changes'])
    # Reject corrections of established entities before creating an output snapshot.
    inputs = [p for n in range(1,len(original['source']['batches'])+1)
              for p,_ in base.input_batch(args,original,n)]
    with readonly(baseline) as c:
        # The frozen schema has no credit(asin) index; scan it once per chunk,
        # rather than once per product during read-only preflight.
        for start in range(0,len(inputs),400):
            chunk=inputs[start:start+400]
            if c.execute('SELECT 1 FROM credit WHERE asin IN ('+','.join('?' for _ in chunk)+') LIMIT 1', [p['asin'] for p in chunk]).fetchone():
                raise ValueError('Existing credits require a correction task')
            for p in chunk:
                row = c.execute('SELECT seq,eligible FROM product WHERE asin=?', (p['asin'],)).fetchone()
                if row and (row['seq'] != p['seq'] or row['eligible']):
                    raise ValueError('Incremental append requires unchanged ASIN/seq and previously ineligible input: '+p['asin'])
                if c.execute('SELECT 1 FROM product_movie WHERE asin=? LIMIT 1', (p['asin'],)).fetchone():
                    raise ValueError('Existing entity relations require a correction task: '+p['asin'])
    return original


def validate(args):
    m = base.validate(args)
    if m.get('processing_mode') != 'incremental' or m['task'] != task_config():
        raise ValueError('Incremental configuration changed')
    if base.sha(Path(__file__)) != m['adapter_sha256'] or base.sha(base.TASK/'tools/person_identity_rules.py') != m['person_rule_sha256']:
        raise ValueError('Incremental code/rule changed')
    for key in ('baseline', 'final_person'):
        if file_identity(m[key]['path']) != m[key]: raise ValueError('Frozen inherited database changed: '+key)
    if m.get('metadata_sha256') and base.sha(m['task']['metadata_changes']) != m['metadata_sha256']:
        raise ValueError('Frozen metadata selection changed')
    return m


def snapshot(args, m):
    target = args.work/'integration.sqlite'
    if target.exists(): return
    reserve = Path(m['baseline']['path']).stat().st_size + Path(m['final_person']['path']).stat().st_size + 2*1024**3
    if shutil.disk_usage(args.work).free < reserve: raise RuntimeError('Insufficient space to build inherited snapshot')
    # An interrupted, unpublished backup is retained for inspection, never reused
    # with stale WAL sidecars. It is not the task's authoritative checkpoint.
    tmp = args.work/('inherited.'+uuid.uuid4().hex+'.building.sqlite')
    print('Creating consistent inherited snapshot; no historical pairs are recomputed.', flush=True)
    with readonly(m['baseline']['path']) as source:
        c = sqlite3.connect(tmp, isolation_level=None)
        try: source.backup(c)
        finally: c.close()
    c = sqlite3.connect(tmp.as_uri(), uri=True, isolation_level=None)
    try:
        c.execute('PRAGMA foreign_keys=ON')
        c.executescript(EXTRA_SCHEMA)
        c.execute('ATTACH DATABASE ? AS final_person', (Path(m['final_person']['path']).as_uri()+'?mode=ro',))
        with base.transaction(c):
            for table in ('relationship_evidence', 'movie_person', 'person_alias', 'person_group', 'person'):
                c.execute('DELETE FROM '+table)
            for table in ('person', 'person_group', 'person_alias', 'movie_person', 'relationship_evidence'):
                c.execute(f'INSERT INTO main.{table} SELECT * FROM final_person.{table}')
            c.execute('INSERT INTO inherited_person_decision SELECT source_rowid,effective_decision,reason FROM final_person.decision_revision')
            # Preserve raw historical decisions and carry final v2 revisions separately.
            applied = c.execute('SELECT applied FROM final_person.update_run').fetchone()[0]
            c.execute("UPDATE progress_metric SET n=n-? WHERE scope='decision:person' AND key='review'", (applied,))
            c.execute("INSERT INTO progress_metric VALUES('decision:person','suggest_merge',?) ON CONFLICT(scope,key) DO UPDATE SET n=n+excluded.n", (applied,))
            c.execute('CREATE TABLE inherited_phase AS SELECT * FROM phase')
            c.execute('CREATE TABLE inherited_batch AS SELECT * FROM batch')
            c.execute('DELETE FROM batch'); c.execute('DELETE FROM phase')
            c.execute('INSERT INTO delta_run VALUES(1,?)', (base.dumps(m),))
        c.execute('DROP VIEW effective_decision')
        c.execute('''CREATE VIEW effective_decision AS SELECT d.kind,d.left_id,d.right_id,
            coalesce(r.effective_decision,d.cluster_decision,d.decision) decision,
            coalesce(r.reason,d.cluster_reason,d.reason) reason,d.features,d.batch_no
            FROM decision d LEFT JOIN inherited_person_decision r ON d.kind='person' AND r.source_rowid=d.rowid''')
        if c.execute('PRAGMA foreign_key_check').fetchone(): raise ValueError('Invalid inherited projection')
    finally: c.close()
    validate(args)
    os.replace(tmp, target)


def initialize(args):
    if (args.work/'manifest.json').exists(): m = validate(args)
    else:
        config = configuration(args)
        args.work.mkdir(parents=True, exist_ok=True)
        needed = Path(config['baseline']['path']).stat().st_size + Path(config['final_person']['path']).stat().st_size + 2*1024**3
        if shutil.disk_usage(args.work).free < needed: raise RuntimeError('Insufficient space for inherited snapshot and transaction reserve')
        m = dict(config, run_id=hashlib.sha256(base.dumps(config).encode()).hexdigest())
        base.atomic(args.work/'manifest.json', m)
    lock = args.work/'active.lock'
    try:
        with lock.open('x', encoding='utf-8') as f:
            f.write(base.dumps(dict(token=base.token(), owner_pid=int(os.environ.get('MERGE_OWNER_PID', os.getpid())),
                                   owner_created=os.environ.get('MERGE_OWNER_CREATED', ''), workflow=base.WORKFLOW)))
    except FileExistsError: base.owner(args)
    try:
        snapshot(args, m)
        with base.db(args.work) as c:
            c.execute('PRAGMA journal_mode=WAL'); c.execute('PRAGMA synchronous=FULL')
            if json.loads(c.execute('SELECT signature FROM delta_run').fetchone()[0]) != m: raise ValueError('Snapshot configuration differs')
            if args.phase == 'input': total = math.ceil(m['source']['total']/100)
            else:
                base.require_finalized(c, 'input' if args.phase == 'movie' else 'movie')
                table, join, where = ('delta_product', 'JOIN product USING(asin)', 'WHERE eligible=1') if args.phase == 'movie' else ('delta_credit', '', '')
                total = math.ceil(c.execute(f'SELECT count(*) FROM {table} {join} {where}').fetchone()[0]/100)
            c.execute('INSERT OR IGNORE INTO phase(name,total_batches) VALUES(?,?)', (args.phase, total))
            state = c.execute('SELECT * FROM phase WHERE name=?', (args.phase,)).fetchone()
            if state['total_batches'] != total: raise ValueError('Phase size changed')
            numbers = list(range(state['last_batch']+1, total+1))
            if args.max_batches: numbers = numbers[:args.max_batches]
        with (args.work/'batch_plan.csv').open('w', encoding='utf-8', newline='') as f:
            w = csv.writer(f); w.writerow(['batch_no']); w.writerows((n,) for n in numbers)
        flag = args.work/'batch_plan.flag'
        if numbers: flag.write_text('pending', encoding='ascii')
        else: flag.unlink(missing_ok=True)
        status(args)
    except BaseException:
        if lock.exists() and base.read(lock)['token'] == base.token(): lock.unlink()
        raise


def candidate_pairs(c, phase, anchors):
    """Only delta anchors, both identifier directions, legacy pair orientation."""
    seen = set()
    for p in anchors:
        if phase == 'movie':
            left = p['asin']
            rows = c.execute('''SELECT asin FROM product WHERE eligible=1 AND title_rank BETWEEN ? AND ?
                UNION SELECT asin FROM product WHERE eligible=1 AND director_block=?''',
                (p['title_rank']-2, p['title_rank']+2, p['director_block']))
        else:
            left = p['cid']
            rows = c.execute('''SELECT cid FROM credit WHERE name_rank BETWEEN ? AND ?
                UNION SELECT cid FROM credit WHERE family=?''', (p['name_rank']-1, p['name_rank']+1, p['family']))
        for row in rows:
            if left == row[0]: continue
            pair = tuple(sorted((left, row[0]), reverse=True))
            if pair in seen: continue
            seen.add(pair)
            if not c.execute('SELECT 1 FROM decision WHERE kind=? AND left_id=? AND right_id=?', (phase, *pair)).fetchone(): yield pair


def identity(c, cid):
    credit = json.loads(c.execute('SELECT payload FROM credit WHERE cid=?', (cid,)).fetchone()[0])
    product = base.load_products(c, [credit['asin']])[credit['asin']]
    field = 'directors' if credit['role'] == 'director' else 'actors'
    assertions = [json.loads(r[0]) for r in c.execute('SELECT payload FROM source_assertion WHERE asin=? AND field_name=?', (credit['asin'], field))]
    return person_rules.identity(credit, product, assertions)


def compare(c, phase, pairs):
    for d in base.process_pairs(c, phase, pairs):
        if phase == 'person':
            upgraded, why = person_rules.upgrade(d['decision'], None, d['features'], identity(c, d['left']), identity(c, d['right']))
            if upgraded != d['decision']: d.update(effective=upgraded, effective_reason=why)
        yield d


def anchors(c, phase, number):
    if phase == 'movie':
        return c.execute('''SELECT p.* FROM delta_product d JOIN product p USING(asin)
            WHERE p.eligible=1 ORDER BY d.ordinal LIMIT 100 OFFSET ?''', ((number-1)*100,)).fetchall()
    return c.execute('''SELECT c.* FROM delta_credit d JOIN credit c USING(cid)
        ORDER BY d.ordinal LIMIT 100 OFFSET ?''', ((number-1)*100,)).fetchall()


def compute(args):
    base.owner(args); m = validate(args)
    if (args.work/'stop_after_batch.flag').exists(): raise RuntimeError('Operator requested batch boundary stop')
    if shutil.disk_usage(args.work).free < args.min_free_gb*1024**3: raise RuntimeError('Free disk reserve reached')
    (args.work/'pending').mkdir(exist_ok=True)
    path = args.work/'pending'/(args.phase+'_'+uuid.uuid4().hex+'.sqlite')
    pc = sqlite3.connect(path)
    pc.execute('CREATE TABLE item(kind TEXT,k1 TEXT,k2 TEXT,payload TEXT,PRIMARY KEY(kind,k1,k2))')
    pairs = refs = 0
    try:
        with base.db(args.work, True) as c:
            number = base.next_batch(args, c)
            if args.phase == 'input':
                inputs = base.input_batch(args, m, number); n = len(inputs)
                for p, assertions in inputs:
                    ids = {a['assertion_id'] for a in assertions}
                    if any(not set(v['selected_assertion_ids']+v['imdb_alternative_assertions']) <= ids for v in p['field_lineage'].values()): raise ValueError('Missing assertion lineage')
                    pc.execute('INSERT INTO item VALUES(?,?,?,?)', ('product', p['asin'], '', base.dumps(p)))
                    for a in assertions:
                        if a['asin'] != p['asin']: raise ValueError('Assertion belongs to another product')
                        pc.execute('INSERT INTO item VALUES(?,?,?,?)', ('assertion', a['assertion_id'], '', base.dumps(a))); refs += 1
            else:
                rows = anchors(c, args.phase, number); n = len(rows); chunk = []
                for pair in candidate_pairs(c, args.phase, rows):
                    chunk.append(pair)
                    if len(chunk) == base.CHUNK:
                        for d in compare(c, args.phase, chunk): pc.execute('INSERT INTO item VALUES(?,?,?,?)', ('decision', d['left'], d['right'], base.dumps(d))); pairs += 1
                        chunk = []
                for d in compare(c, args.phase, chunk) if chunk else []:
                    pc.execute('INSERT INTO item VALUES(?,?,?,?)', ('decision', d['left'], d['right'], base.dumps(d))); pairs += 1
        if not 0 < n <= 100: raise ValueError('Invalid delta anchor count')
        pc.commit()
    finally: pc.close()
    ctx = dict(phase=args.phase, batch=number, previous=number-1, pending=str(path), pending_sha256=base.sha(path),
               input_rows=n, result_rows=n, candidate_rows=pairs, view_rows=pairs, assertions=refs)
    base.atomic(args.work/'current.json', ctx)
    with (args.work/'quality_input.csv').open('w', encoding='utf-8', newline='') as f:
        fields = ['input_rows', 'result_rows', 'candidate_rows', 'view_rows', 'assertions']
        w = csv.DictWriter(f, fieldnames=fields); w.writeheader(); w.writerow({k:ctx[k] for k in fields})
    (args.work/'quality_checked.csv').unlink(missing_ok=True)


def put_decision(c, phase, d, number):
    c.execute('INSERT INTO decision VALUES(?,?,?,?,?,?,?,?,?)', (phase, d['left'], d['right'], d['decision'], d['reason'],
        base.dumps(d['features']), number, d.get('effective'), d.get('effective_reason')))
    c.execute('INSERT INTO delta_decision VALUES(?,?,?)', (phase, d['left'], d['right']))


def put_product(c, p):
    old = c.execute('SELECT * FROM product WHERE asin=?', (p['asin'],)).fetchone()
    if old and (old['eligible'] or old['seq'] != p['seq']): raise ValueError('Established input cannot be replaced by append mode')
    eligible = int(p['enrichment_status'] in person_rules.VALID and bool(p['newly_filled_fields']) and
                   p['page_status']=='valid_product' and bool(p['title']) and p['content_class'] not in {'non_movie','not_applicable'})
    order = c.execute('SELECT coalesce(max(movie_order),0)+1 FROM product').fetchone()[0] if eligible else None
    directors = sorted(set(map(base.rules.base.key, p['directors'])))
    c.execute('''INSERT INTO product VALUES(?,?,?,?,?,NULL,?,?) ON CONFLICT(asin) DO UPDATE SET
        eligible=excluded.eligible,movie_order=excluded.movie_order,title_key=excluded.title_key,
        director_block=excluded.director_block,payload=excluded.payload''',
        (p['seq'], p['asin'], eligible, order, base.rules.base.title_key(p['title']), directors[0] if directors else None, base.dumps(p)))
    ordinal = c.execute('SELECT count(*)+1 FROM delta_product').fetchone()[0]
    c.execute('INSERT INTO delta_product VALUES(?,?,?)', (p['asin'], ordinal, old['payload'] if old else None))
    if not old: c.execute('UPDATE run SET total=total+1')
    c.execute('DELETE FROM source_assertion WHERE asin=?', (p['asin'],))
    collection = base.collections_rule.inspect(p)
    if collection:
        c.execute('''INSERT INTO collection_product VALUES(?,?,?,?) ON CONFLICT(asin) DO UPDATE SET
            status=excluded.status,reason=excluded.reason,payload=excluded.payload''', (p['asin'], collection['status'], collection['reason'], base.dumps(collection)))
    if eligible:
        order = c.execute('SELECT coalesce(max(order_no),0) FROM credit').fetchone()[0]
        ordinal = c.execute('SELECT count(*) FROM delta_credit').fetchone()[0]
        for cr in base.rules.credit_rows(p):
            order += 1; ordinal += 1; cr['order_no'] = order
            c.execute('INSERT INTO credit VALUES(?,?,?,?,NULL,?,?)', (order, cr['cid'], cr['asin'], cr['name_key'], cr['family'], base.dumps(cr)))
            c.execute('INSERT INTO delta_credit VALUES(?,?)', (cr['cid'], ordinal))


def commit(args):
    base.owner(args); validate(args); ctx = base.read(args.work/'current.json')
    if ctx['phase'] != args.phase or base.sha(ctx['pending']) != ctx['pending_sha256']: raise ValueError('Stale or modified pending batch')
    with (args.work/'quality_checked.csv').open(encoding='utf-8-sig', newline='') as f: checked = list(csv.DictReader(f))
    if len(checked) != 1 or checked[0]['quality_ok'] != 'Y': raise ValueError('Native PDI quality gate not passed')
    for k in ('input_rows','result_rows','candidate_rows','view_rows','assertions'):
        if int(checked[0][k]) != ctx[k]: raise ValueError('Quality count differs: '+k)
    with readonly(ctx['pending']) as pc:
        counts = dict(pc.execute('SELECT kind,count(*) FROM item GROUP BY kind'))
        if counts.get('decision',0) != ctx['candidate_rows'] or counts.get('assertion',0) != ctx['assertions']: raise ValueError('Pending counts differ')
        if args.phase == 'input' and counts.get('product',0) != ctx['input_rows']: raise ValueError('Product count differs')
        with base.db(args.work) as c, base.transaction(c):
            if base.next_batch(args,c) != ctx['batch']: raise ValueError('Checkpoint advanced; recompute pending batch')
            for row in pc.execute("SELECT * FROM item ORDER BY CASE kind WHEN 'product' THEN 0 ELSE 1 END,k1,k2"):
                d = json.loads(row['payload'])
                if row['kind'] == 'product': put_product(c,d)
                elif row['kind'] == 'assertion': c.execute('INSERT INTO source_assertion VALUES(?,?,?,?)', (d['assertion_id'], d['asin'], d['field_name'], row['payload']))
                else: put_decision(c,args.phase,d,ctx['batch'])
            c.execute('INSERT INTO batch VALUES(?,?,?,?,?)', (args.phase,ctx['batch'],ctx['input_rows'],ctx['candidate_rows'],base.now()))
            c.execute('UPDATE phase SET last_batch=? WHERE name=?', (ctx['batch'],args.phase))
            if args.fail_before_commit: raise RuntimeError('TEST failure before atomic commit')
    if args.fail_after_commit: raise RuntimeError('TEST failure after atomic commit')
    status(args)


def accepted(c, kind, a, b):
    a,b = sorted((a,b), reverse=True)
    row = c.execute('SELECT coalesce(cluster_decision,decision) FROM decision WHERE kind=? AND left_id=? AND right_id=?', (kind,a,b)).fetchone()
    if not row:
        d = next(compare(c, kind, [(a,b)])); put_decision(c,kind,d,0)
        return d.get('effective',d['decision']) == 'suggest_merge'
    return row[0] == 'suggest_merge'


def supporting_links(c, kind, key):
    # CROSS JOIN fixes the outer loop to the small endpoint selection. Every
    # historical decision is addressed by its complete primary key.
    return c.execute("""SELECT d.left_id,d.right_id FROM (
        SELECT kind,left_id,right_id FROM delta_decision WHERE kind=? AND left_id=?
        UNION
        SELECT kind,left_id,right_id FROM delta_decision WHERE kind=? AND right_id=?
        ) x CROSS JOIN decision d
        ON d.kind=x.kind AND d.left_id=x.left_id AND d.right_id=x.right_id
        WHERE coalesce(d.cluster_decision,d.decision)='suggest_merge'""",
        (kind,key,kind,key)).fetchall()


def materialize(c, kind, m):
    movie = kind == 'movie'
    table, node, group, ident = ('delta_product','asin','movie_group','movie_id') if movie else ('delta_credit','cid','person_group','person_id')
    query = 'SELECT d.asin FROM delta_product d JOIN product p USING(asin) WHERE eligible=1 ORDER BY d.ordinal' if movie else 'SELECT cid FROM delta_credit ORDER BY ordinal'
    for row in c.execute(query).fetchall():
        key = row[0]
        p = base.load_products(c,[key])[key] if movie else None
        cr = None if movie else json.loads(c.execute('SELECT payload FROM credit WHERE cid=?',(key,)).fetchone()[0])
        deferred = bool(base.collections_rule.inspect(p) or p['identity_flags'] or p['content_class'] in {'series','collection','concert_or_other'}) if movie else bool(person_rules.ORG.search(cr['name']))
        target = None; review = False
        if not deferred:
            links = supporting_links(c, kind, key)
            targets = set()
            for edge in links:
                other = edge['right_id'] if edge['left_id']==key else edge['left_id']
                mapped = c.execute(f'SELECT {ident} FROM {group} WHERE {node}=?',(other,)).fetchone()
                if mapped and mapped[0]: targets.add(mapped[0])
            if len(targets) == 1:
                candidate = next(iter(targets))
                # Movie groups require direct support to every member. Final v2
                # person rules deliberately allow a valid direct pair to propagate.
                members = [r[0] for r in c.execute(f'SELECT {node} FROM {group} WHERE {ident}=?',(candidate,))] if movie else []
                if all(accepted(c,kind,key,other) for other in members): target = candidate
                else: review = True
            elif len(targets)>1: review = True
        if target is None and not deferred:
            prefix = 'm:' if movie else 'p:'
            target = prefix+hashlib.sha256((m['run_id']+'|'+key).encode()).hexdigest()[:24]
            if movie: c.execute('INSERT INTO movie VALUES(?,?,0,?,?)',(target,key,p['title'],'rule_assigned'))
            else: c.execute('INSERT INTO person VALUES(?,?,0)',(target,key))
        state = 'deferred_identity' if deferred else 'incremental_review' if review else 'rule_assigned'
        if movie:
            work_key = c.execute('SELECT representative_asin FROM movie WHERE movie_id=?',(target,)).fetchone()[0] if target else key
            c.execute('INSERT INTO movie_group VALUES(?,?,?,?)',(key,work_key,target,state))
            if target: c.execute("INSERT INTO product_movie VALUES(?,?,'single_work',0,?,?)",(key,target,state,base.dumps(dict(policy=POLICY,field_lineage=p['field_lineage']))))
        else:
            c.execute('INSERT INTO person_group VALUES(?,?,?)',(key,target,state))
            if target:
                c.execute('INSERT INTO person_alias VALUES(?,?,?)',(key,target,cr['name']))
                mid = c.execute('SELECT movie_id FROM movie_group WHERE asin=?',(cr['asin'],)).fetchone()[0]
                if mid:
                    c.execute('INSERT OR IGNORE INTO movie_person VALUES(?,?,?)',(mid,target,cr['role']))
                    c.execute('INSERT INTO relationship_evidence VALUES(?,?,?,?)',(key,mid,target,cr['role']))
        if review:
            # Only new edges are revised, never inherited judgments or memberships.
            for edge in supporting_links(c, kind, key):
                c.execute("""UPDATE decision SET cluster_decision='review',cluster_reason=?
                    WHERE kind=? AND left_id=? AND right_id=?""",
                    ('增量加入依据不足或连接多个已有分组；保留旧归属',kind,edge['left_id'],edge['right_id']))
    if movie:
        for row in c.execute('SELECT cp.asin,cp.payload FROM collection_product cp JOIN delta_product d USING(asin)').fetchall():
            package = json.loads(row['payload'])
            for member in package['members']:
                mid = 'm:'+hashlib.sha256((m['run_id']+'|component|'+row['asin']+'|'+str(member['member_no'])).encode()).hexdigest()[:24]
                basis = base.dumps(dict(rule=base.collections_rule.VERSION,member=member,source=package['evidence'],identity='source_local_no_cross_product_merge',inherited_bundle_fields=False))
                c.execute("INSERT INTO movie(movie_id,representative_asin,display_title,identity_status) VALUES(?,?,?,'source_listed_unresolved')",(mid,row['asin'],member['title']))
                c.execute('INSERT INTO collection_member VALUES(?,?,?,?,?,?,?)',(row['asin'],member['member_no'],member['raw_title'],member['title'],member['year'],mid,basis))
                c.execute("INSERT INTO product_movie VALUES(?,?,'collection_member',?,'source_listed_identity_unresolved',?)",(row['asin'],mid,member['member_no'],basis))


def finalize(args,c,m):
    phase = c.execute('SELECT * FROM phase WHERE name=?',(args.phase,)).fetchone()
    if not phase or phase['last_batch'] != phase['total_batches'] or phase['finalized']: return
    with base.transaction(c):
        c.execute('CREATE INDEX IF NOT EXISTS delta_decision_right ON delta_decision(kind,right_id,left_id)')
        if args.phase == 'input':
            if c.execute('SELECT count(*) FROM delta_product').fetchone()[0] != m['source']['total']: raise ValueError('Delta input is incomplete')
            # The same rank definitions; no inherited pairs are evicted/recomputed.
            c.execute('CREATE TEMP TABLE title_ranks AS SELECT title_key,dense_rank() OVER(ORDER BY title_key)-1 rank FROM product WHERE eligible=1 GROUP BY title_key')
            c.execute('CREATE UNIQUE INDEX temp.title_rank_key ON title_ranks(title_key)')
            c.execute('UPDATE product SET title_rank=(SELECT rank FROM title_ranks r WHERE r.title_key=product.title_key) WHERE eligible=1')
            c.execute('CREATE TEMP TABLE name_ranks AS SELECT name_key,dense_rank() OVER(ORDER BY name_key)-1 rank FROM credit GROUP BY name_key')
            c.execute('CREATE UNIQUE INDEX temp.name_rank_key ON name_ranks(name_key)')
            c.execute('UPDATE credit SET name_rank=(SELECT rank FROM name_ranks r WHERE r.name_key=credit.name_key)')
            path = m['task'].get('metadata_changes')
            if path:
                for r in base.read(path)['changed_rows']:
                    if r['new_capture_status']=='success': continue
                    c.execute('INSERT INTO acquisition_update VALUES(?,?)',(r['asin'],base.dumps(r)))
                    row = c.execute('SELECT payload FROM product WHERE asin=?',(r['asin'],)).fetchone()
                    if row:
                        p=json.loads(row[0]);p['latest_acquisition']=r
                        # Preserve prior field evidence; current acquisition is a separate source.
                        c.execute('UPDATE product SET payload=? WHERE asin=?',(base.dumps(p),r['asin']))
        else: materialize(c,args.phase,m)
        c.execute('UPDATE phase SET finalized=1 WHERE name=?',(args.phase,))


def finish(args):
    base.owner(args); m=validate(args)
    try:
        with base.db(args.work) as c: finalize(args,c,m)
        status(args)
    finally:
        lock=args.work/'active.lock'
        if lock.exists() and base.read(lock)['token']==base.token(): lock.unlink()


def main():
    if len(sys.argv)==4 and sys.argv[1]=='full-state':
        baseline,person=map(Path,sys.argv[2:])
        complete=False
        if baseline.exists() and person.exists():
            with readonly(baseline) as c:
                phases=c.execute('SELECT finalized FROM phase').fetchall()
                run=c.execute('SELECT run_id FROM run').fetchone()[0]
            with readonly(person) as c:
                row=c.execute('SELECT signature,complete FROM update_run').fetchone()
            if row and row['complete'] and len(phases)==3 and all(p[0] for p in phases):
                sig=json.loads(row['signature']);stat=baseline.stat()
                wal=Path(str(baseline)+'-wal')
                if (sig['source_run_id'],sig['source_size'],sig['source_mtime_ns'],sig['rule']) != (run,stat.st_size,stat.st_mtime_ns,person_rules.VERSION) or (wal.stat().st_size if wal.exists() else 0)!=sig.get('wal_size',0):
                    raise ValueError('Completed full projection does not match the selected baseline')
                complete=True
        print(base.dumps(dict(complete=complete)));return
    if sys.argv[1:]==['worker']:
        # Reuse the unchanged authenticated PDI worker/client protocol. The adapter
        # is selected once by the launch configuration, not per record or request.
        import entity_merge_worker
        sys.modules['entity_merge_etl']=sys.modules[__name__]
        entity_merge_worker.main(); return
    args=parser().parse_args();args.work=args.work.resolve();args.source_work=args.source_work.resolve()
    if args.action=='check':
        cfg=configuration(args)
        print(base.dumps(dict(mode='incremental',policy=POLICY,total=cfg['source']['total'],prerequisite_passed=True,
                              baseline=cfg['baseline']['path'],final_person=cfg['final_person']['path'])))
        return
    {'init':initialize,'compute':compute,'commit':commit,'finish':finish,'status':status}[args.action](args)


if __name__=='__main__': main()
