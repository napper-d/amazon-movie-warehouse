"""Disk-indexed, transactional PDI adapters for the accepted enriched merge rules."""
import argparse
import collections
from contextlib import contextmanager
import csv
import datetime
import hashlib
import importlib.metadata
import json
import math
import os
from pathlib import Path
import re
import shutil
import sqlite3
import time
import uuid

import entity_merge_rules as rules
import merge_progress
import collection_membership as collections_rule
from enriched_merge_input import adapt
from check_merge_prerequisites import check as enrichment_check

TASK=Path(__file__).resolve().parents[1]
WORKFLOW='entity-merge-etl-v1'
CHUNK=1000
PHASES=('input','movie','person')


def now(): return datetime.datetime.now(datetime.timezone.utc).isoformat()
def dumps(x): return json.dumps(x,ensure_ascii=False,separators=(',',':'),allow_nan=False)
def read(path): return json.loads(Path(path).read_text(encoding='utf-8'))
def sha(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as f:
        for data in iter(lambda:f.read(1024*1024),b''): h.update(data)
    return h.hexdigest()


def atomic(path,value):
    path=Path(path);tmp=path.with_name(path.name+'.'+uuid.uuid4().hex+'.new')
    try:
        tmp.write_text(dumps(value)+'\n',encoding='utf-8')
        for attempt in range(20):
            try:os.replace(tmp,path);return
            except OSError as error:
                if getattr(error,'winerror',None) not in {5,32,33} or attempt==19:raise
                time.sleep(min(.05*(attempt+1),.25))
    finally:
        if tmp.exists():tmp.unlink()


@contextmanager
def db(work,readonly=False):
    path=Path(work)/'integration.sqlite'
    c=sqlite3.connect(path.resolve().as_uri()+('?mode=ro' if readonly else '?mode=rw'),uri=True,timeout=10,isolation_level=None)
    c.row_factory=sqlite3.Row;c.execute('PRAGMA foreign_keys=ON');c.execute('PRAGMA busy_timeout=10000')
    try: yield c
    finally: c.close()


@contextmanager
def transaction(c):
    c.execute('BEGIN IMMEDIATE')
    try: yield; c.commit()
    except BaseException: c.rollback();raise


def token(): return os.environ.get('MERGE_SESSION_TOKEN',str(os.getpid()))


def owner(args):
    lock=read(args.work/'active.lock')
    if lock['token']!=token(): raise RuntimeError("Another coordinator owns this work directory; use the user launcher's desktop preflight.")


def versions():
    return {name:importlib.metadata.version(name) for name in ['recordlinkage','numpy','pandas','scipy','scikit-learn','jellyfish','nameparser']}


def configuration(args):
    if args.input_limit: raise ValueError('INPUT_LIMIT must be 0; do not truncate the frozen enrichment run.')
    source=args.source_work.resolve()
    if args.work.resolve()==source or (source/'integration.sqlite').resolve()==(args.work/'integration.sqlite').resolve():
        raise ValueError('Integration must have its own output directory.')
    if args.mode=='full':
        state=enrichment_check(source)
        if not state['integration_allowed']: raise RuntimeError('Enrichment prerequisite not met: '+dumps(state))
        original=read(source/'manifest.json')
        src=dict(run_id=state['run_id'],upstream_run_id=original['upstream_run_id'],manifest_sha256=sha(source/'manifest.json'),total=state['total'],batches=original['batches'])
    else:
        original=read(source/'manifest.json');raw=source/'products.json'
        if sha(raw)!=original['products_sha256']: raise ValueError('Frozen pilot input changed.')
        ps=read(raw)
        if len(ps)!=1000 or len({p['asin'] for p in ps})!=1000 or not all(p['newly_filled_fields'] for p in ps):
            raise ValueError('Pilot requires the fixed 1000 actually enriched products.')
        src=dict(run_id=original['source_run']['run_id'],manifest_sha256=sha(source/'manifest.json'),total=len(ps),
                 products_sha256=sha(raw),snapshot_sha256=sha(source/'enrichment_snapshot.jsonl'))
    code_files=['entity_merge_etl.py','entity_merge_rules.py','enriched_merge_input.py','collection_membership.py','merge_progress.py',
                'recordlinkage_demo.py','run_enriched_recordlinkage_demo.py','prepare_enriched_merge_demo.py','check_merge_prerequisites.py',
                'entity_merge_worker.py','entity_merge_client.py']
    pdi_files=['etl/entity_merge.kjb','etl/entity_merge_batch.kjb','etl/t_merge_batch_plan.ktr','etl/t_merge_batch_quality.ktr','tools/run-merge-helper.cmd']
    return dict(workflow=WORKFLOW,rule=rules.RULE_VERSION,collection_rule=collections_rule.VERSION,mode=args.mode,source_work=str(source),source=src,
                versions=versions(),code={name:sha(TASK/'tools'/name) for name in code_files},
                pdi={name:sha(TASK/name) for name in pdi_files},schema_sha256=sha(TASK/'sql/04_entity_merge.sql'))


def validate(args):
    m=read(args.work/'manifest.json')
    # No rescanning old input batches: bind code, dependencies and the source manifest.
    if m['workflow']!=WORKFLOW or m['mode']!=args.mode or m['source_work']!=str(args.source_work.resolve()):
        raise ValueError('Work directory configuration differs from the frozen manifest.')
    if m['versions']!=versions(): raise ValueError('Dependencies changed; create a new integration run.')
    for name,digest in m['code'].items():
        if sha(TASK/'tools'/name)!=digest: raise ValueError('Rule/code changed; create a new integration run: '+name)
    for name,digest in m['pdi'].items():
        if sha(TASK/name)!=digest:raise ValueError('PDI workflow changed; create a new integration run: '+name)
    if sha(TASK/'sql/04_entity_merge.sql')!=m['schema_sha256']: raise ValueError('Schema changed.')
    if sha(args.source_work/'manifest.json')!=m['source']['manifest_sha256']: raise ValueError('Source manifest changed.')
    return m


def initialize(args):
    config=configuration(args)  # Full mode fails here BEFORE creating any output.
    args.work.mkdir(parents=True,exist_ok=True)
    if shutil.disk_usage(args.work).free<args.min_free_gb*1024**3: raise RuntimeError('Insufficient free disk reserve.')
    lock=args.work/'active.lock'
    info=dict(token=token(),owner_pid=int(os.environ.get('MERGE_OWNER_PID',os.getpid())),
              owner_created=os.environ.get('MERGE_OWNER_CREATED',''),created_at=now(),workflow=WORKFLOW)
    try:
        fd=os.open(lock,os.O_CREAT|os.O_EXCL|os.O_WRONLY)
        with os.fdopen(fd,'w',encoding='utf-8') as f:f.write(dumps(info))
    except FileExistsError:
        owner(args) # Never guess that a desktop process is dead from sandbox visibility.
    try:
        path=args.work/'manifest.json'
        # Identity seed stays fixed across audited operational revisions.
        run_id=read(path)['run_id'] if path.exists() else hashlib.sha256(dumps(config).encode()).hexdigest()
        manifest=dict(config,run_id=run_id)
        if path.exists():
            if read(path)!=manifest: raise ValueError('Existing integration run has another source/rule/configuration.')
        else: atomic(path,manifest)
        database=args.work/'integration.sqlite'
        new_database=not database.exists()
        c=sqlite3.connect(database,isolation_level=None)
        try:
            c.execute('PRAGMA journal_mode=WAL');c.execute('PRAGMA synchronous=FULL')
            c.executescript((TASK/'sql/04_entity_merge.sql').read_text(encoding='utf-8'))
            with transaction(c):
                merge_progress.install(c)
                if new_database:merge_progress.seed(c)
                else:merge_progress.snapshot(c)
            c.execute('INSERT OR IGNORE INTO run VALUES (?,?,?)',(run_id,dumps(config),config['source']['total']))
            bound=c.execute('SELECT run_id,signature FROM run').fetchall()
            if len(bound)!=1 or bound[0][0]!=run_id or json.loads(bound[0][1])!=config:raise ValueError('Database identity/signature differs from manifest')
        finally:c.close()
        with db(args.work) as c:
            if args.phase=='input':total=math.ceil(config['source']['total']/100)
            elif args.phase=='movie':
                require_finalized(c,'input');total=math.ceil(c.execute('SELECT count(*) FROM product WHERE eligible=1').fetchone()[0]/100)
            else:
                require_finalized(c,'movie');total=math.ceil(c.execute('SELECT count(*) FROM credit').fetchone()[0]/100)
            c.execute('INSERT OR IGNORE INTO phase(name,total_batches) VALUES (?,?)',(args.phase,total))
            state=c.execute('SELECT * FROM phase WHERE name=?',(args.phase,)).fetchone()
            if state['total_batches']!=total:raise ValueError('Phase total changed.')
            numbers=list(range(state['last_batch']+1,total+1))
            if args.max_batches:numbers=numbers[:args.max_batches]
        with (args.work/'batch_plan.csv').open('w',encoding='utf-8',newline='') as f:
            w=csv.writer(f);w.writerow(['batch_no']);w.writerows((n,) for n in numbers)
        flag=args.work/'batch_plan.flag'
        if numbers:flag.write_text('pending',encoding='ascii')
        elif flag.exists():flag.unlink()
        status(args)
    except BaseException:
        if lock.exists() and read(lock)['token']==token():lock.unlink()
        raise


def require_finalized(c,phase):
    p=c.execute('SELECT finalized FROM phase WHERE name=?',(phase,)).fetchone()
    if not p or not p[0]:raise RuntimeError('Previous phase is not finalized: '+phase)


def input_batch(args,m,number):
    if args.mode=='pilot':
        if sha(args.source_work/'products.json')!=m['source']['products_sha256']:raise ValueError('Pilot changed.')
        ps=read(args.source_work/'products.json')[(number-1)*100:number*100]
        wanted={p['seq'] for p in ps};snap={}
        if sha(args.source_work/'enrichment_snapshot.jsonl')!=m['source']['snapshot_sha256']:raise ValueError('Pilot assertions changed.')
        with (args.source_work/'enrichment_snapshot.jsonl').open(encoding='utf-8') as f:
            for line in f:
                item=json.loads(line)
                if item['result']['seq'] in wanted:snap[item['result']['seq']]=item
        if set(snap)!=wanted:raise ValueError('Pilot source snapshot incomplete.')
        return [(p,snap[p['seq']]['assertions']) for p in ps]
    item=m['source']['batches'][number-1]
    raw=Path(item['path']).read_bytes()
    if hashlib.sha256(raw).hexdigest()!=item['sha256']:raise ValueError('Current upstream product batch changed.')
    ps=json.loads(raw)[:item['rows']]
    if [p['seq'] for p in ps]!=item['seqs'] or [p['asin'] for p in ps]!=item['asins']:raise ValueError('Upstream batch identity mismatch.')
    con=sqlite3.connect((args.source_work/'enrichment.sqlite').as_uri()+'?mode=ro',uri=True,timeout=5)
    try:
        con.execute('BEGIN');frozen=[]
        for p in ps:
            params=(m['source']['run_id'],p['seq'])
            r=json.loads(con.execute('SELECT payload FROM result WHERE run_id=? AND seq=?',params).fetchone()[0])
            e=json.loads(con.execute('SELECT payload FROM effective WHERE run_id=? AND seq=?',params).fetchone()[0])
            assertions=[json.loads(a[0]) for a in con.execute('SELECT payload FROM assertion WHERE run_id=? AND seq=?',params)]
            if r['asin']!=p['asin'] or r['run_id']!=m['source']['run_id'] or p['run_id']!=m['source']['upstream_run_id']:raise ValueError('Enrichment/product identity mismatch.')
            frozen.append((p,r,e,assertions))
    finally:con.rollback();con.close()
    return [(adapt(p,r,e),assertions) for p,r,e,assertions in frozen]


def next_batch(args,c):
    p=c.execute('SELECT * FROM phase WHERE name=?',(args.phase,)).fetchone()
    if not p or p['last_batch']>=p['total_batches']:raise RuntimeError('No pending batch.')
    return p['last_batch']+1


def load_products(c,asins):
    ids=list(set(asins));result={}
    for start in range(0,len(ids),400):
        chunk=ids[start:start+400]
        for row in c.execute('SELECT asin,payload FROM product WHERE asin IN ('+','.join('?' for _ in chunk)+')',chunk):result[row['asin']]=json.loads(row['payload'])
    return result


def candidate_pairs(c,phase,anchors):
    for p in anchors:
        if phase=='movie':
            sql='''SELECT asin FROM product WHERE eligible=1 AND title_rank BETWEEN ? AND ? AND asin<?
                   UNION SELECT asin FROM product WHERE eligible=1 AND director_block=? AND asin<? ORDER BY asin'''
            params=(p['title_rank']-2,p['title_rank']+2,p['asin'],p['director_block'],p['asin']);left=p['asin']
        else:
            sql='''SELECT cid FROM credit WHERE name_rank BETWEEN ? AND ? AND cid<?
                   UNION SELECT cid FROM credit WHERE family=? AND cid<? ORDER BY cid'''
            params=(p['name_rank']-1,p['name_rank']+1,p['cid'],p['family'],p['cid']);left=p['cid']
        for row in c.execute(sql,params):yield left,row[0]


def process_pairs(c,phase,pairs):
    if phase=='movie':
        products=load_products(c,[x for pair in pairs for x in pair])
        features=rules.movie_compare(products,pairs)
        for (a,b),vector in features.iterrows():
            f={k:rules.base.scalar(v) for k,v in vector.items()}
            d,r=rules.movie_decision(products[a],products[b],f)
            yield dict(left=a,right=b,decision=d,reason=r,features=f)
    else:
        ids=list({x for pair in pairs for x in pair});credits={}
        for start in range(0,len(ids),400):
            chunk=ids[start:start+400]
            for row in c.execute('''SELECT c.cid,c.payload,g.work_key FROM credit c
                JOIN movie_group g ON g.asin=c.asin WHERE c.cid IN ('''+','.join('?' for _ in chunk)+')',chunk):
                obj=json.loads(row['payload']);obj['proposed_work']=row['work_key'];credits[row['cid']]=obj
        products=load_products(c,[v['asin'] for v in credits.values()])
        features=rules.person_compare(credits,pairs)
        for (a,b),vector in features.iterrows():
            f={k:rules.base.scalar(v) for k,v in vector.items()};ca,cb=credits[a],credits[b]
            d,r=rules.person_decision(products[ca['asin']],products[cb['asin']],ca,cb,f)
            yield dict(left=a,right=b,decision=d,reason=r,features=f)


def compute(args):
    owner(args);m=validate(args)
    if (args.work/'stop_after_batch.flag').exists():raise RuntimeError('Operator requested a batch-boundary stop.')
    if shutil.disk_usage(args.work).free<args.min_free_gb*1024**3:raise RuntimeError('Free disk reserve reached.')
    (args.work/'pending').mkdir(exist_ok=True)
    pending=args.work/'pending'/(args.phase+'_'+uuid.uuid4().hex+'.sqlite')
    pc=sqlite3.connect(pending)
    pc.execute('CREATE TABLE item(kind TEXT,k1 TEXT,k2 TEXT,payload TEXT,PRIMARY KEY(kind,k1,k2))')
    def put(kind,k1,k2,value):pc.execute('INSERT INTO item VALUES (?,?,?,?)',(kind,k1,k2,dumps(value)))
    pair_count=0;source_refs=0
    try:
        with db(args.work,True) as c:
            number=next_batch(args,c)
            if args.phase=='input':
                inputs=input_batch(args,m,number);n=len(inputs)
                movie_order=c.execute('SELECT coalesce(max(movie_order),0) FROM product').fetchone()[0]
                credit_order=c.execute('SELECT count(*) FROM credit').fetchone()[0]
                for p,assertions in inputs:
                    ids={a['assertion_id'] for a in assertions}
                    for provenance in p['field_lineage'].values():
                        if not set(provenance['selected_assertion_ids']+provenance['imdb_alternative_assertions'])<=ids:
                            raise ValueError('Selected field assertion missing from the frozen source.')
                    eligible=int(p['enrichment_status'] in {'matched_supporting_evidence','matched_title_unique'} and bool(p['newly_filled_fields']) and p['page_status']=='valid_product' and bool(p['title']) and p['content_class'] not in {'non_movie','not_applicable'})
                    if eligible:movie_order+=1
                    directors=sorted(set(map(rules.base.key,p['directors'])))
                    put('product',p['asin'],'',dict(product=p,eligible=eligible,movie_order=movie_order if eligible else None,
                        title_key=rules.base.title_key(p['title']),director_block=directors[0] if directors else None))
                    collection=collections_rule.inspect(p)
                    if collection:put('collection',p['asin'],'',collection)
                    if eligible:
                        for credit in rules.credit_rows(p):
                            credit_order+=1;credit['order_no']=credit_order;put('credit',credit['cid'],'',credit)
                    for a in assertions:
                        if a['asin']!=p['asin']:raise ValueError('Assertion lineage differs from input.')
                        source_refs+=1;put('assertion',a['assertion_id'],'',a)
            else:
                field,table=('movie_order','product') if args.phase=='movie' else ('order_no','credit')
                anchors=c.execute(f'SELECT * FROM {table} WHERE {field}>? AND {field}<=? ORDER BY {field}',((number-1)*100,number*100)).fetchall();n=len(anchors)
                chunk=[]
                for pair in candidate_pairs(c,args.phase,anchors):
                    chunk.append(pair)
                    if len(chunk)>=CHUNK:
                        for d in process_pairs(c,args.phase,chunk):put('decision',d['left'],d['right'],d);pair_count+=1
                        pc.commit();chunk=[]
                if chunk:
                    for d in process_pairs(c,args.phase,chunk):put('decision',d['left'],d['right'],d);pair_count+=1
            if not 0<n<=100:raise ValueError('Unexpected anchor count.')
        pc.commit()
    finally:pc.close()
    ctx=dict(phase=args.phase,batch=number,previous=number-1,pending=str(pending),pending_sha256=sha(pending),
             input_rows=n,result_rows=n,candidate_rows=pair_count,view_rows=pair_count,assertions=source_refs)
    atomic(args.work/'current.json',ctx)
    with (args.work/'quality_input.csv').open('w',encoding='utf-8',newline='') as f:
        w=csv.DictWriter(f,fieldnames=['input_rows','result_rows','candidate_rows','view_rows','assertions']);w.writeheader();w.writerow({k:ctx[k] for k in w.fieldnames})
    checked=args.work/'quality_checked.csv'
    if checked.exists():checked.unlink()
    print(dumps(dict(event='computed',phase=args.phase,batch=number,anchors=n,pairs=pair_count)),flush=True)


def commit(args):
    owner(args);validate(args);ctx=read(args.work/'current.json')
    if ctx['phase']!=args.phase:raise ValueError('Stale pending phase.')
    if sha(ctx['pending'])!=ctx['pending_sha256']:raise ValueError('Pending output changed.')
    with (args.work/'quality_checked.csv').open(encoding='utf-8-sig',newline='') as f:checked=list(csv.DictReader(f))
    if len(checked)!=1 or checked[0]['quality_ok']!='Y':raise ValueError('Native PDI quality gate not passed.')
    for k in ('input_rows','result_rows','candidate_rows','view_rows','assertions'):
        if int(checked[0][k])!=ctx[k]:raise ValueError('PDI checked counts differ: '+k)
    pc=sqlite3.connect(Path(ctx['pending']).resolve().as_uri()+'?mode=ro',uri=True)
    try:
        actual=pc.execute("SELECT count(*) FROM item WHERE kind='decision'").fetchone()[0]
        if actual!=ctx['candidate_rows'] or actual!=ctx['view_rows']:raise ValueError('Candidate/decision count differs.')
        if pc.execute("SELECT count(*) FROM item WHERE kind='assertion'").fetchone()[0]!=ctx['assertions']:raise ValueError('Source assertion count differs.')
        if args.phase=='input' and pc.execute("SELECT count(*) FROM item WHERE kind='product'").fetchone()[0]!=ctx['input_rows']:raise ValueError('Input count differs.')
        with db(args.work) as c,transaction(c):
            if next_batch(args,c)!=ctx['batch']:raise ValueError('Checkpoint advanced; recompute the uncommitted batch.')
            for kind,k1,k2,payload in pc.execute('SELECT * FROM item ORDER BY CASE kind WHEN \'product\' THEN 0 ELSE 1 END,k1,k2'):
                v=json.loads(payload)
                if kind=='product':
                    p=v['product'];c.execute('INSERT INTO product VALUES (?,?,?,?,?,NULL,?,?)',
                        (p['seq'],p['asin'],v['eligible'],v['movie_order'],v['title_key'],v['director_block'],dumps(p)))
                elif kind=='credit':c.execute('INSERT INTO credit VALUES (?,?,?,?,NULL,?,?)',(v['order_no'],v['cid'],v['asin'],v['name_key'],v['family'],payload))
                elif kind=='assertion':c.execute('INSERT INTO source_assertion VALUES (?,?,?,?)',(v['assertion_id'],v['asin'],v['field_name'],payload))
                elif kind=='collection':c.execute('INSERT INTO collection_product VALUES (?,?,?,?)',(k1,v['status'],v['reason'],payload))
                else:c.execute('INSERT INTO decision VALUES (?,?,?,?,?,?,?,NULL,NULL)',(args.phase,k1,k2,v['decision'],v['reason'],dumps(v['features']),ctx['batch']))
            c.execute('INSERT INTO batch VALUES (?,?,?,?,?)',(args.phase,ctx['batch'],ctx['input_rows'],ctx['candidate_rows'],now()))
            c.execute('UPDATE phase SET last_batch=? WHERE name=?',(ctx['batch'],args.phase))
            if args.fail_before_commit:raise RuntimeError('TEST failure before atomic commit')
        if args.fail_after_commit:raise RuntimeError('TEST failure after atomic commit')
    finally:pc.close()
    status(args)


def groups(c,kind,nodes):
    parent={n:n for n in nodes}
    def find(x):
        while parent[x]!=x:parent[x]=parent[parent[x]];x=parent[x]
        return x
    for row in c.execute("SELECT left_id,right_id FROM decision WHERE kind=? AND decision='suggest_merge'",(kind,)):
        a,b=map(find,row)
        if a!=b:parent[max(a,b)]=min(a,b)
    sizes=collections.Counter(find(n) for n in nodes);edges=collections.Counter()
    for a,b in c.execute("SELECT left_id,right_id FROM decision WHERE kind=? AND decision='suggest_merge'",(kind,)):edges[find(a)]+=1
    bad={root for root,size in sizes.items() if edges[root]!=size*(size-1)//2}
    mapping={n:n if find(n) in bad else find(n) for n in nodes}
    # Preserve the raw decision and add an explicit cluster-level revision.
    for a,b in c.execute("SELECT left_id,right_id FROM decision WHERE kind=? AND decision='suggest_merge'",(kind,)).fetchall():
        if find(a) in bad:c.execute("UPDATE decision SET cluster_decision='review',cluster_reason=? WHERE kind=? AND left_id=? AND right_id=?",('簇内存在无直接支持的传递连接，整体复核',kind,a,b))
    return mapping


def finalize(args,c):
    phase=c.execute('SELECT * FROM phase WHERE name=?',(args.phase,)).fetchone()
    if not phase or phase['last_batch']!=phase['total_batches'] or phase['finalized']:return
    with transaction(c):
        if args.phase=='input':
            if c.execute('SELECT count(*) FROM product').fetchone()[0]!=c.execute('SELECT total FROM run').fetchone()[0]:raise ValueError('Prepared product count differs.')
            c.execute('CREATE TEMP TABLE title_ranks AS SELECT title_key,dense_rank() OVER(ORDER BY title_key)-1 rank FROM product WHERE eligible=1 GROUP BY title_key')
            c.execute('CREATE UNIQUE INDEX temp.title_rank_key ON title_ranks(title_key)')
            c.execute('UPDATE product SET title_rank=(SELECT rank FROM title_ranks t WHERE t.title_key=product.title_key) WHERE eligible=1')
            c.execute('CREATE TEMP TABLE name_ranks AS SELECT name_key,dense_rank() OVER(ORDER BY name_key)-1 rank FROM credit GROUP BY name_key')
            c.execute('CREATE UNIQUE INDEX temp.name_rank_key ON name_ranks(name_key)')
            c.execute('UPDATE credit SET name_rank=(SELECT rank FROM name_ranks n WHERE n.name_key=credit.name_key)')
        else:
            run_id=c.execute('SELECT run_id FROM run').fetchone()[0]
            def entity(prefix,canonical):return prefix+hashlib.sha256((run_id+'|'+canonical).encode()).hexdigest()[:24]
            if args.phase=='movie':
                nodes=[r[0] for r in c.execute('SELECT asin FROM product WHERE eligible=1')];mapping=groups(c,'movie',nodes)
                created=set()
                for asin in nodes:
                    p=json.loads(c.execute('SELECT payload FROM product WHERE asin=?',(asin,)).fetchone()[0])
                    collection=c.execute('SELECT 1 FROM collection_product WHERE asin=?',(asin,)).fetchone()
                    deferred=bool(collection) or bool(p['identity_flags']) or p['content_class'] in {'series','collection','concert_or_other'}
                    mid=None if deferred else entity('m:',mapping[asin])
                    if mid and mid not in created:
                        representative=json.loads(c.execute('SELECT payload FROM product WHERE asin=?',(mapping[asin],)).fetchone()[0])
                        c.execute('INSERT INTO movie VALUES (?,?,0,?,?)',(mid,mapping[asin],representative['title'],'rule_assigned'));created.add(mid)
                    c.execute('INSERT INTO movie_group VALUES (?,?,?,?)',(asin,mapping[asin],mid,'deferred_identity' if deferred else 'rule_assigned'))
                    if mid:
                        c.execute("INSERT INTO product_movie VALUES (?,?,'single_work',0,'rule_assigned',?)",(asin,mid,dumps(dict(rule=rules.RULE_VERSION,work_key=mapping[asin],source_field_lineage=p['field_lineage']))))
                collections_rule.materialize(c,entity)
            else:
                nodes=[r[0] for r in c.execute('SELECT cid FROM credit')];mapping=groups(c,'person',nodes);created=set()
                for cid in nodes:
                    cr=json.loads(c.execute('SELECT payload FROM credit WHERE cid=?',(cid,)).fetchone()[0])
                    org=bool(re.search(r'\b(multimedia|productions?|studios?|entertainment|company|various|unknown|cartoon)\b',cr['name'],re.I))
                    pid=None if org else entity('p:',mapping[cid])
                    if pid and pid not in created:c.execute('INSERT INTO person VALUES (?,?,0)',(pid,mapping[cid]));created.add(pid)
                    c.execute('INSERT INTO person_group VALUES (?,?,?)',(cid,pid,'organization_or_placeholder_review' if org else 'rule_assigned'))
                    if pid:
                        c.execute('INSERT INTO person_alias VALUES (?,?,?)',(cid,pid,cr['name']))
                        mg=c.execute('SELECT movie_id FROM movie_group WHERE asin=?',(cr['asin'],)).fetchone()
                        if mg and mg[0]:
                            c.execute('INSERT OR IGNORE INTO movie_person VALUES (?,?,?)',(mg[0],pid,cr['role']))
                            c.execute('INSERT INTO relationship_evidence VALUES (?,?,?,?)',(cid,mg[0],pid,cr['role']))
        c.execute('UPDATE phase SET finalized=1 WHERE name=?',(args.phase,))


def finish(args):
    owner(args);validate(args)
    try:
        with db(args.work) as c:finalize(args,c)
        status(args)
    finally:
        lock=args.work/'active.lock'
        if lock.exists() and read(lock)['token']==token():lock.unlink()


def status(args):
    with db(args.work,True) as c:
        c.execute('BEGIN')
        phases=[dict(r) for r in c.execute('SELECT * FROM phase')]
        counts,decisions,collection_states,movie_identity_states=merge_progress.snapshot(c)
        run=dict(c.execute('SELECT run_id,total FROM run').fetchone())
    value=dict(checked_at=now(),workflow=WORKFLOW,rule=rules.RULE_VERSION,run=run,phases=phases,counts=counts,decisions=decisions,
               collection_rule=collections_rule.VERSION,collections=collection_states,movie_identity_states=movie_identity_states,
               complete=len(phases)==3 and all(p['finalized'] for p in phases),checkpoint_store='integration.sqlite')
    try:atomic(args.work/'latest.json',value)
    except OSError as error:
        # This is a display cache, not the transaction/checkpoint. A reader or
        # scanner must not turn an already committed batch into a job failure.
        print(dumps(dict(event='progress_display_warning',error=str(error),
                         checkpoint_store='integration.sqlite')),flush=True)
    print(dumps(value),flush=True);return value


def parser():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('action',choices=['check','init','compute','commit','finish','status'])
    p.add_argument('--work',type=Path,required=True);p.add_argument('--source-work',type=Path,required=True)
    p.add_argument('--mode',choices=['pilot','full'],default='full');p.add_argument('--phase',choices=PHASES,default='input')
    p.add_argument('--max-batches',type=int,default=0);p.add_argument('--input-limit',type=int,default=0)
    p.add_argument('--min-free-gb',type=float,default=1);p.add_argument('--fail-before-commit',action='store_true');p.add_argument('--fail-after-commit',action='store_true')
    return p


def main():
    args=parser().parse_args();args.work=args.work.resolve();args.source_work=args.source_work.resolve()
    if args.max_batches<0:raise ValueError('MAX_BATCHES must be nonnegative.')
    if args.action=='check':
        config=configuration(args)
        print(dumps(dict(workflow=WORKFLOW,mode=args.mode,total=config['source']['total'],rule=rules.RULE_VERSION,source_work=config['source_work'],prerequisite_passed=True)))
        return
    {'init':initialize,'compute':compute,'commit':commit,'finish':finish,'status':status}[args.action](args)


if __name__=='__main__':main()
