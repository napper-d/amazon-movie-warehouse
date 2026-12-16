"""Bounded, disk-indexed review ETL adapters for PDI. Never write upstream databases."""
from contextlib import contextmanager
import argparse
import csv
import datetime as dt
import hashlib
import inspect
import ipaddress
import json
import math
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import time
import uuid
import zlib

import review_clean_demo as rules

TASK = Path(__file__).resolve().parents[1]
FLOW = 'review-clean-etl-v2'
QUALITY = ['input_rows','result_rows','candidate_rows','view_rows','assertions','batch_token']
FIELDS = 'source_row_num,product_id,reviewer_id,profile_name,helpfulness_raw,helpfulness_numerator,helpfulness_denominator,review_score,review_time_epoch,review_summary,review_text,record_status,error_message,source_file'


def dumps(x): return json.dumps(x,ensure_ascii=False,separators=(',',':'),allow_nan=False)
def read(p): return json.loads(Path(p).read_text(encoding='utf-8-sig'))
def now(): return dt.datetime.now(dt.timezone.utc).isoformat()
def packed(x): return zlib.compress(dumps(x).encode(),3)
def unpacked(b): return json.loads(zlib.decompress(b))
def sha(p):
    h=hashlib.sha256()
    with Path(p).open('rb') as f:
        for chunk in iter(lambda:f.read(1024*1024),b''): h.update(chunk)
    return h.hexdigest()


def atomic(path,obj):
    p=Path(path);tmp=p.with_name(p.name+'.'+uuid.uuid4().hex+'.tmp')
    try:
        tmp.write_text(dumps(obj)+'\n',encoding='utf-8')
        for i in range(20):
            try: os.replace(tmp,p);return
            except OSError as e:
                if getattr(e,'winerror',None) not in (5,32,33) or i==19: raise
                time.sleep(.1)
    finally:
        if tmp.exists():tmp.unlink()


def env_int(name,default,low,high):
    try:value=int(os.environ.get(name,default))
    except (TypeError,ValueError):value=default
    return min(max(value,low),high)


@contextmanager
def database(work,ro=False):
    c=sqlite3.connect((Path(work)/'reviews.sqlite').resolve().as_uri()+('?mode=ro' if ro else '?mode=rw'),uri=True,timeout=10,isolation_level=None)
    c.row_factory=sqlite3.Row
    c.execute('PRAGMA foreign_keys=ON')
    # Tuning knobs are environment variables so a slow run can be retuned without
    # editing a fingerprinted file or discarding committed batches.
    c.execute('PRAGMA cache_size=-%d'%(env_int('REVIEW_CACHE_MIB',1024,16,8192)*1024))
    c.execute('PRAGMA temp_store=FILE');c.execute('PRAGMA synchronous=FULL')
    c.execute('PRAGMA wal_autocheckpoint=%d'%env_int('REVIEW_WAL_PAGES',8192,256,65536))
    try:yield c
    finally:c.close()


@contextmanager
def transaction(c):
    c.execute('BEGIN IMMEDIATE')
    try:yield; c.commit()
    except BaseException:c.rollback();raise


def token():return os.environ.get('REVIEW_SESSION_TOKEN',str(os.getpid()))
def own(a):
    lock=read(a.work/'active.lock')
    if lock['token']!=token():raise RuntimeError('Work directory belongs to another launcher')


def pg():
    sys.path.insert(0,str(TASK.parent/'task2_page_collection/scrapy/amazon_pages'))
    from amazon_pages import settings
    from amazon_pages.utils.db import build_dsn
    import psycopg
    from psycopg.rows import dict_row
    from psycopg.conninfo import conninfo_to_dict
    conninfo=build_dsn(vars(settings))
    address={}
    if conninfo_to_dict(conninfo).get('host') in ('localhost','127.0.0.1','::1'):
        address['hostaddr']='127.0.0.1'
    from review_connection_backoff import connect_with_backoff
    work_value=os.environ.get('REVIEW_CONNECTION_WORK')
    work=Path(work_value) if work_value else None
    def event(value):
        if work is not None and work.is_dir():
            try:atomic(work/'connection_state.json',dict(at=now(),**value))
            except OSError:print('Connection display could not refresh; recovery continues',file=sys.stderr)
        if value['state'] in ('quick_wait','cooldown','exhausted'):
            print('Database connection recovery: '+dumps(value),flush=True)
    return connect_with_backoff(
        lambda timeout:psycopg.connect(conninfo,**address,row_factory=dict_row,connect_timeout=timeout,
            options='-c default_transaction_read_only=on -c statement_timeout=120000 -c work_mem=16MB',
            application_name='review_clean_readonly'),
        lambda error:isinstance(error,psycopg.errors.ConnectionTimeout),
        event=event,cancelled=lambda:work is not None and (work/'stop_after_batch.flag').exists())


def pg_identity(c):
    # Cheap mutation alarm. A frozen staging source is still an explicit contract;
    # asynchronous PostgreSQL statistics are not a cryptographic immutability proof.
    ident=dict(c.execute("""SELECT current_database() AS database,inet_server_addr()::text AS host,
        inet_server_port() AS port,p.oid::bigint AS oid,pg_relation_filenode(p.oid)::bigint AS filenode,
        s.n_tup_ins,s.n_tup_upd,s.n_tup_del,d.stats_reset::text
        FROM pg_class p JOIN pg_namespace n ON n.oid=p.relnamespace
        JOIN pg_stat_all_tables s ON s.relid=p.oid
        JOIN pg_stat_database d ON d.datname=current_database()
        WHERE n.nspname='staging' AND p.relname='review_raw'""").fetchone())
    if ident['host'] and ipaddress.ip_address(ident['host'].split('/')[0]).is_loopback:
        ident['host']='loopback' # localhost can resolve to either IPv4 or IPv6.
    return ident


def verify_pg(c,expected):
    actual=pg_identity(c)
    differences=[k for k in actual if actual[k]!=expected.get(k)]
    if differences:raise RuntimeError('Frozen PostgreSQL source changed; inspect before resuming. Fields: '+','.join(differences))


def semantic_fingerprint():
    # Only the functions that decide what counts as a duplicate. Editing them
    # mid-run would mix two meanings of "same review" in one component forest.
    parts=[rules.RULE]
    for name in ('identity','clean','issues','key_value'):
        parts.append(inspect.getsource(getattr(rules,name)))
    return hashlib.sha256('\n'.join(parts).encode()).hexdigest()


def fingerprints():
    return {name:sha(TASK/name) for name in ['tools/review_clean_etl.py','tools/review_clean_demo.py','tools/review_connection_backoff.py',
        'sql/07_review_clean.sql','etl/review_clean.kjb','etl/review_clean_batch.kjb',
        'etl/t_review_batch_plan.ktr','etl/t_review_batch_quality.ktr','tools/run-review-helper.cmd']}


def config(a):
    if a.mode=='pilot':
        m=read(a.pilot_input/'manifest.json');rs=read(a.pilot_input/'input_reviews.json')
        ps=read(a.pilot_input/'input_products.json')
        if len(rs)!=1000 or rules.digest(rs)!=m['input_sha256'] or rules.digest(ps)!=m['products_sha256']:
            raise ValueError('Pilot input must be the existing frozen 1000 real reviews')
        source=dict(total=len(rs),max_source=max(r['source_row_num'] for r in rs),
            input_sha256=sha(a.pilot_input/'input_reviews.json'),products_sha256=sha(a.pilot_input/'input_products.json'),
            pilot_path=str(a.pilot_input))
    else:
        with pg() as c:
            ident=pg_identity(c)
            bounds=c.execute('SELECT count(*) AS total,min(source_row_num) AS min_source,max(source_row_num) AS max_source FROM staging.review_raw').fetchone()
        if not bounds['total'] or bounds['min_source']<=0:raise ValueError('Empty or invalid raw source')
        source=dict(bounds,identity=ident)
    return dict(workflow=FLOW,rule=rules.RULE,mode=a.mode,source=source,
        batch_rows=a.batch_rows,batch_bytes=a.batch_mib*1024**2,max_record_bytes=a.max_record_mib*1024**2,
        python_version=sys.version.split()[0],zlib=zlib.ZLIB_VERSION,
        semantic=semantic_fingerprint(),files=fingerprints())


def validate(a):
    m=read(a.work/'manifest.json')
    if m['mode']!=a.mode:raise ValueError('Frozen configuration differs: mode')
    if m.get('semantic')!=semantic_fingerprint():
        raise ValueError('Deduplication rules changed; committed batches used different semantics. Use a new WorkDir')
    if m['python_version']!=sys.version.split()[0] or m['zlib']!=zlib.ZLIB_VERSION:
        raise ValueError('Runtime version changed; use a new WorkDir')
    # Implementation files may change without altering what counts as a duplicate.
    # Log the revision instead of discarding committed batches.
    current=fingerprints()
    m['_changed_files']=sorted(k for k in current if m['files'].get(k)!=current[k])
    if m['_changed_files']:
        print('Implementation files changed (dedup semantics unchanged): '+','.join(m['_changed_files']),file=sys.stderr)
    # Resource limits do not change grouping semantics. Log changes at init,
    # preserving the original manifest and already committed batches.
    m.update(batch_rows=a.batch_rows,batch_bytes=a.batch_mib*1024**2,max_record_bytes=a.max_record_mib*1024**2)
    return m


def capacity(a,processed=0):
    free=shutil.disk_usage(a.work if a.work.exists() else a.work.parent).free
    reserve=a.min_free_gb*1024**3
    size=sum(p.stat().st_size for p in a.work.glob('reviews.sqlite*')) if a.work.exists() else 0
    if free < reserve+max(4*a.batch_mib*1024**2,128*1024**2):
        raise RuntimeError('Disk reserve reached; committed results are preserved')
    # Report a conservative running projection; stop if growth predicts insufficient disk.
    projection=None
    if processed>=10000:
        with database(a.work,True) as c:
            total=c.execute('SELECT total FROM run').fetchone()[0]
            baseline=c.execute('SELECT bytes FROM storage_baseline WHERE id=1').fetchone()[0]
        projection=project_remaining(total,processed,size,baseline)
        if free<reserve+projection:
            raise RuntimeError('Observed storage growth exceeds available disk; move the complete WorkDir after stopping, or free unrelated disk space')
    return dict(free_bytes=free,result_bytes=size,projected_remaining_bytes=projection,reserve_bytes=int(reserve))


def project_remaining(total,processed,size,baseline):
    return int(max(0,size-baseline)/processed*max(0,total-processed)*1.35)


def completed_reference(a,total):
    """Largest completed review result for the same source, if one exists.

    The curated 1000-row pilot deliberately over-represents duplicate and
    changed text, so its mean packed row is about 1.6x the population mean.
    A finished database for the same frozen source is a direct measurement and
    is the better basis for the preflight estimate.
    """
    best=None
    for manifest in a.work.parent.glob('*/manifest.json'):
        work=manifest.parent
        if work.resolve()==a.work.resolve():continue
        try:m=read(manifest)
        except (OSError,ValueError):continue
        if not isinstance(m,dict) or not str(m.get('workflow','')).startswith('review-clean-etl'):continue
        if m.get('source',{}).get('total')!=total:continue
        if not (work/'reviews.sqlite').exists():continue
        size=sum(p.stat().st_size for p in work.glob('reviews.sqlite*'))
        if size and (best is None or size>best[0]):best=(size,str(work))
    return best


def storage_plan(a,m):
    target=a.work
    while not target.exists():target=target.parent
    free=shutil.disk_usage(target).free
    reference=completed_reference(a,m['source']['total'])
    if reference:
        # +25% covers index growth from the wider duplicate evidence and key buckets.
        estimate=int(reference[0]*1.25)
        basis=dict(kind='completed_run',path=reference[1],bytes=reference[0],factor=1.25)
    else:
        rs=read(a.pilot_input/'input_reviews.json')
        sampled=sum(len(packed(r))+len(packed([rules.clean(r['review_summary']),rules.clean(r['review_text'])]))+1024 for r in rs)/len(rs)
        estimate=int(sampled*m['source']['total']*1.5)
        basis=dict(kind='pilot_sample',factor=1.5)
    reserve=int(a.min_free_gb*1024**3)
    required=reserve+max(estimate if not (a.work/'reviews.sqlite').exists() else 0,128*1024**2)
    return dict(target=str(a.work),free_bytes=free,estimated_result_bytes=estimate,estimate_basis=basis,reserve_bytes=reserve,
                required_bytes=required,shortfall_bytes=max(0,required-free),ready=free>=required)


def require_storage(a,m):
    plan=storage_plan(a,m)
    if not plan['ready']:
        raise RuntimeError('Insufficient disk space BEFORE Kitchen/data initialization: '
            'free={:.2f} GiB, estimated result={:.2f} GiB, reserve={:.2f} GiB, need to free={:.2f} GiB. '
            'Free unrelated disk space or choose -WorkDir on another drive; do not delete source/checkpoint databases.'.format(
                plan['free_bytes']/1024**3,plan['estimated_result_bytes']/1024**3,
                plan['reserve_bytes']/1024**3,plan['shortfall_bytes']/1024**3))
    return plan


def initialize(a):
    if (a.work/'manifest.json').exists():
        m=validate(a)
    else:
        m=config(a);m['run_id']=hashlib.sha256(dumps(m).encode()).hexdigest()
    require_storage(a,m)
    a.work.mkdir(parents=True,exist_ok=True);capacity(a)
    lock=dict(workflow=FLOW,token=token(),owner_pid=int(os.environ.get('REVIEW_OWNER_PID',os.getpid())),
        owner_created=os.environ.get('REVIEW_OWNER_CREATED',''),created_at=now())
    try:
        with (a.work/'active.lock').open('x',encoding='utf-8') as f:f.write(dumps(lock))
    except FileExistsError:own(a)
    if not (a.work/'manifest.json').exists():atomic(a.work/'manifest.json',m)
    path=a.work/'reviews.sqlite'
    c=sqlite3.connect(path,isolation_level=None)
    try:
        c.execute('PRAGMA journal_mode=WAL');c.execute('PRAGMA synchronous=FULL')
        c.executescript((TASK/'sql/07_review_clean.sql').read_text(encoding='utf-8'))
        with transaction(c):
            if not c.execute('SELECT 1 FROM run').fetchone():
                c.execute('INSERT INTO run(id,signature,total) VALUES (1,?,?)',(m['run_id'],m['source']['total']))
            if c.execute('SELECT signature FROM run').fetchone()[0]!=m['run_id']:raise ValueError('Run identity mismatch')
            if m.get('_changed_files'):
                payload=dumps(dict(kind='implementation_change',files=m['_changed_files']))
                last=c.execute("SELECT limits FROM runtime_revision WHERE limits LIKE '%implementation_change%' ORDER BY id DESC LIMIT 1").fetchone()
                if not last or last[0]!=payload:
                    c.execute('INSERT INTO runtime_revision(created_at,limits) VALUES (?,?)',(now(),payload))
    finally:c.close()
    with database(a.work) as c,transaction(c):
        baseline=(a.work/'reviews.sqlite').stat().st_size
        c.execute('INSERT OR IGNORE INTO storage_baseline VALUES (1,?)',(baseline,))
        limits=dumps(dict(batch_rows=a.batch_rows,batch_bytes=a.batch_mib*1024**2,max_record_bytes=a.max_record_mib*1024**2,min_free_gb=a.min_free_gb))
        last=c.execute('SELECT limits FROM runtime_revision ORDER BY id DESC LIMIT 1').fetchone()
        if not last or last[0]!=limits:c.execute('INSERT INTO runtime_revision(created_at,limits) VALUES (?,?)',(now(),limits))
        s=dict(c.execute('SELECT * FROM run').fetchone())
    remaining=s['total']-(s['processed'] if s['stage']=='clean' else s['mapped'])
    limit=min(200,a.max_batches or 200)
    numbers=range(1,min(limit,math.ceil(remaining/a.batch_rows))+1) if not s['complete'] else []
    with (a.work/'batch_plan.csv').open('w',encoding='utf-8',newline='') as f:
        w=csv.writer(f);w.writerow(['batch_no']);w.writerows((n,) for n in numbers)
    flag=a.work/'batch_plan.flag'
    if numbers:flag.write_text('pending',encoding='ascii')
    else:flag.unlink(missing_ok=True)
    status(a,emit='compact')


def source_rows(a,m,state):
    if state['stage']=='map':
        with database(a.work,True) as c:
            yield from (dict(source_row_num=r[0]) for r in c.execute('SELECT source_row_num FROM review WHERE source_row_num>? ORDER BY source_row_num LIMIT ?',(state['map_last'],a.batch_rows)))
        return
    if a.mode=='pilot':
        if sha(a.pilot_input/'input_reviews.json')!=m['source']['input_sha256']:raise ValueError('Frozen pilot changed')
        used=0
        for r in read(a.pilot_input/'input_reviews.json'):
            if r['source_row_num']<=state['last_source']:continue
            size=len(dumps(r).encode())
            if size>m['max_record_bytes']:raise ValueError('Single review exceeds MaxRecordMiB; no truncation')
            if used and used+size>m['batch_bytes']:break
            yield r;used+=size
            if used>=m['batch_bytes']:break
        return
    with pg() as c:
        verify_pg(c,m['source']['identity'])
        # First read sizes only. Then fetch a bounded key range; no OFFSET, full scan,
        # huge fetchall, or all-history repeatable-read transaction.
        heads=c.execute('''SELECT source_row_num,coalesce(octet_length(review_text),0)+coalesce(octet_length(review_summary),0)
            +coalesce(octet_length(profile_name),0)+512 AS bytes FROM staging.review_raw
            WHERE source_row_num>%s AND source_row_num<=%s ORDER BY source_row_num LIMIT %s''',
            (state['last_source'],m['source']['max_source'],a.batch_rows)).fetchall()
        used=0;last=None
        for h in heads:
            if h['bytes']>m['max_record_bytes']:raise ValueError('Single review exceeds MaxRecordMiB; no truncation')
            if used and used+h['bytes']>m['batch_bytes']:break
            last=h['source_row_num'];used+=h['bytes']
        if last is None:return
        with c.cursor(name='review_bounded_batch') as cur:
            cur.itersize=64
            cur.execute('SELECT '+FIELDS+' FROM staging.review_raw WHERE source_row_num>%s AND source_row_num<=%s ORDER BY source_row_num',(state['last_source'],last))
            actual_bytes=0
            for r in cur:
                r['review_score']=str(r['review_score']) if r['review_score'] is not None else None
                size=len(dumps(r).encode())
                if size>m['max_record_bytes']:raise ValueError('Encoded review exceeds MaxRecordMiB; no truncation')
                if actual_bytes and actual_bytes+size>m['batch_bytes']:break
                yield dict(r)
                actual_bytes+=size


def compute(a):
    own(a);m=validate(a)
    if (a.work/'stop_after_batch.flag').exists():raise RuntimeError('Operator stop requested; committed batches retained')
    with database(a.work,True) as c:s=dict(c.execute('SELECT * FROM run').fetchone())
    capacity(a,s['processed'])
    if s['complete']:raise RuntimeError('Run already complete')
    (a.work/'quality_checked.csv').unlink(missing_ok=True)
    pending=a.work/'pending.sqlite'
    pc=sqlite3.connect(pending)
    try:
        pc.executescript('DROP TABLE IF EXISTS item; CREATE TABLE item(n INTEGER PRIMARY KEY,raw_z BLOB,clean_z BLOB,quality TEXT,changed INTEGER);')
        count=changed=quality=0;last=None
        for r in source_rows(a,m,s):
            if count>=a.batch_rows:break
            n=r['source_row_num']
            if s['stage']=='clean':
                clean=[rules.clean(r['review_summary']),rules.clean(r['review_text'])]
                ch=clean!=[r['review_summary'],r['review_text']];q=rules.issues(r)
                pc.execute('INSERT INTO item VALUES (?,?,?,?,?)',(n,packed(r),packed(clean) if ch else None,dumps(q),int(ch)))
                changed+=ch;quality+=bool(q)
            else:pc.execute('INSERT INTO item VALUES (?,NULL,NULL,?,0)',(n,'[]'))
            count+=1;last=n
        pc.commit()
    finally:pc.close()
    if not count:raise RuntimeError('Source exhausted before the frozen total; input changed or incomplete')
    current=dict(run_id=m['run_id'],base_batch=s['batch_no'],stage=s['stage'],last_source=last,
        input_rows=count,result_rows=count,candidate_rows=changed,view_rows=changed,assertions=quality,
        batch_token=uuid.uuid4().hex,pending_sha256=sha(pending))
    atomic(a.work/'current.json',current)
    with (a.work/'quality_input.csv').open('w',encoding='utf-8',newline='') as f:
        w=csv.DictWriter(f,fieldnames=QUALITY);w.writeheader();w.writerow({k:current[k] for k in QUALITY})


def find(c,n):
    path=[];cur=n
    while True:
        parent=c.execute('SELECT parent FROM component WHERE source_row_num=?',(cur,)).fetchone()[0]
        if parent==cur:break
        path.append(cur);cur=parent
    for v in path:c.execute('UPDATE component SET parent=? WHERE source_row_num=?',(cur,v))
    return cur


def union(c,a,b,case,batch):
    x,y=find(c,a),find(c,b)
    if x==y:return False
    small,large=sorted((x,y))
    size=c.execute('SELECT size FROM component WHERE source_row_num=?',(large,)).fetchone()[0]
    c.execute('UPDATE component SET parent=?,size=0 WHERE source_row_num=?',(small,large))
    c.execute('UPDATE component SET size=size+? WHERE source_row_num=?',(size,small))
    c.execute('INSERT INTO duplicate_evidence VALUES (?,?,?,?)',(min(a,b),max(a,b),case,batch))
    return True


def review_raw(c,n):
    r=c.execute('SELECT raw_z FROM review WHERE source_row_num=?',(n,)).fetchone()
    return unpacked(r[0])


def review_clean(c,n,raw):
    r=c.execute('SELECT clean_z FROM review WHERE source_row_num=?',(n,)).fetchone()
    return unpacked(r[0]) if r[0] is not None else [raw['review_summary'],raw['review_text']]


def review(c,n):
    raw=review_raw(c,n)
    return raw,review_clean(c,n,raw)


def bucket(c,kind,value,n):
    digest=key_digest(value);variant=0
    # Full values are compared after a hash hit: hash collisions cannot merge reviews.
    for hit in c.execute('SELECT variant,representative FROM key_bucket WHERE kind=? AND digest=?',(kind,digest)):
        variant=max(variant,hit[0]+1)
        old=review_raw(c,hit[1])
        if kind=='N':
            if rules.key_value('N',old,review_clean(c,hit[1],old))!=value:continue
        elif rules.key_value('E',old,None)!=value:continue
        return hit[1]
    c.execute('INSERT INTO key_bucket VALUES (?,?,?,?)',(kind,digest,variant,n))
    return None


def key_digest(value):return hashlib.sha256(dumps(value).encode()).digest()


def commit(a):
    started=time.perf_counter()
    own(a);m=validate(a);meta=read(a.work/'current.json')
    if meta['run_id']!=m['run_id'] or sha(a.work/'pending.sqlite')!=meta['pending_sha256']:raise ValueError('Pending data changed')
    with (a.work/'quality_checked.csv').open(encoding='utf-8-sig',newline='') as f:checked=list(csv.DictReader(f))
    if len(checked)!=1 or checked[0].get('quality_ok')!='Y' or any(str(checked[0].get(k))!=str(meta[k]) for k in QUALITY):
        raise ValueError('PDI quality gate missing, stale, or inconsistent')
    capacity(a)
    pc=sqlite3.connect((a.work/'pending.sqlite').as_uri()+'?mode=ro',uri=True);pc.row_factory=sqlite3.Row
    try:
        with database(a.work) as c,transaction(c):
            s=dict(c.execute('SELECT * FROM run').fetchone())
            if s['batch_no']!=meta['base_batch'] or s['stage']!=meta['stage']:raise ValueError('Stale pending batch')
            nrows=unions=0;first=None
            for item in pc.execute('SELECT * FROM item ORDER BY n'):
                n=item['n'];first=n if first is None else first
                if s['stage']=='map':
                    c.execute('INSERT INTO review_mapping VALUES (?,?)',(n,find(c,n)))
                else:
                    r=unpacked(item['raw_z']);clean=unpacked(item['clean_z']) if item['clean_z'] is not None else [r['review_summary'],r['review_text']]
                    c.execute('INSERT INTO review VALUES (?,?,?,?,?)',(n,r['product_id'],item['raw_z'],item['clean_z'],item['quality']))
                    c.execute('INSERT INTO component VALUES (?,?,1)',(n,n))
                    if rules.identity(r) is not None:
                        # E and N are both global keys; N is a coarsening of E.
                        # Union with every hit so a row can bridge an E group and an N group.
                        exact=bucket(c,'E',rules.key_value('E',r,clean),n)
                        if exact is not None:unions+=union(c,n,exact,'exact',s['batch_no']+1)
                        normalized=bucket(c,'N',rules.key_value('N',r,clean),n)
                        if normalized is not None:unions+=union(c,n,normalized,'normalized',s['batch_no']+1)
                nrows+=1
            if nrows!=meta['input_rows']:raise ValueError('Pending row count mismatch')
            if s['stage']=='clean':
                c.execute('UPDATE run SET processed=processed+?,last_source=?,logical_count=logical_count+?-?,changed=changed+?,quality_rows=quality_rows+? WHERE id=1',
                    (nrows,meta['last_source'],nrows,unions,meta['candidate_rows'],meta['assertions']))
            else:c.execute('UPDATE run SET mapped=mapped+?,map_last=? WHERE id=1',(nrows,meta['last_source']))
            c.execute('INSERT INTO batch VALUES (?,?,?,?,?,?,?,?,?,?)',(s['batch_no']+1,s['stage'],first,meta['last_source'],nrows,meta['candidate_rows'],meta['assertions'],unions,meta['pending_sha256'],now()))
            c.execute('UPDATE run SET batch_no=batch_no+1 WHERE id=1')
            if a.fail_before_commit:raise RuntimeError('Injected failure before commit')
    finally:pc.close()
    if a.fail_after_commit:raise RuntimeError('Injected failure after commit')
    status(a,emit='compact',commit_seconds=round(time.perf_counter()-started,3))


def finish(a):
    own(a);m=validate(a)
    with database(a.work) as c,transaction(c):
        s=dict(c.execute('SELECT * FROM run').fetchone())
        if s['stage']=='clean' and s['processed']==s['total']:
            if a.mode=='full':
                with pg() as conn:
                    verify_pg(conn,m['source']['identity'])
                    total=conn.execute('SELECT count(*) AS n FROM staging.review_raw').fetchone()['n']
                if total!=s['total']:raise ValueError('Source total changed')
            c.execute("UPDATE run SET stage='map' WHERE id=1")
        elif s['stage']=='map' and s['mapped']==s['total']:
            # One final disk scan; no global count/sort on every batch.
            roots=c.execute('SELECT count(*),sum(size) FROM component WHERE parent=source_row_num').fetchone()
            if roots[0]!=s['logical_count'] or roots[1]!=s['total']:raise ValueError('Component conservation failed')
            if c.execute('SELECT count(*) FROM review_mapping').fetchone()[0]!=s['total']:raise ValueError('Mapping incomplete')
            c.execute("UPDATE run SET stage='done',complete=1 WHERE id=1")
    status(a,emit='compact')
    if (a.work/'active.lock').exists() and read(a.work/'active.lock')['token']==token():(a.work/'active.lock').unlink()


def status(a,emit='json',**metrics):
    with database(a.work,True) as c:s=dict(c.execute('SELECT * FROM run').fetchone())
    out=dict(workflow=FLOW,checked_at=now(),checkpoint_store='reviews.sqlite',**s)
    out['disk']=dict(free_bytes=shutil.disk_usage(a.work).free,result_bytes=sum(p.stat().st_size for p in a.work.glob('reviews.sqlite*')))
    try:atomic(a.work/'latest.json',out)
    except OSError as e:print('Display refresh failed; database commit is preserved: '+str(e),file=sys.stderr)
    if emit=='json':print(dumps(out),flush=True)
    else:
        event=dict(at=out['checked_at'],stage=s['stage'],batch=s['batch_no'],processed=s['processed'],
                   mapped=s['mapped'],logical=s['logical_count'],**metrics)
        # A bounded append-only audit; no scan/group/count of historical reviews.
        try:
            log=a.work/'batch_events.jsonl'
            if log.exists() and log.stat().st_size>=2*1024**2:
                for i in (3,2,1):
                    old=log if i==1 else log.with_name('batch_events.'+str(i-1)+'.jsonl')
                    if old.exists():os.replace(old,log.with_name('batch_events.'+str(i)+'.jsonl'))
            with log.open('a',encoding='utf-8') as f:f.write(dumps(event)+'\n')
        except OSError as e:print('Audit display write failed; database commit preserved: '+str(e),file=sys.stderr)
        print('Review stage={} batch={} processed={} mapped={} logical={}'.format(s['stage'],s['batch_no'],s['processed'],s['mapped'],s['logical_count']),flush=True)
    return out


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('action',choices=['check','init','compute','commit','finish','status','inspect'])
    p.add_argument('--work',type=Path,required=True)
    # Accepted for compatibility with the existing PDI job and helper wrapper.
    # Deduplication no longer reads any upstream entity-merge database.
    p.add_argument('--source-work',type=Path,default=None,help=argparse.SUPPRESS)
    p.add_argument('--mode',choices=['full','pilot'],default='full')
    p.add_argument('--max-batches',type=int,default=0);p.add_argument('--input-limit',type=int,default=0);p.add_argument('--phase',default='clean')
    p.add_argument('--pilot-input',type=Path,default=Path(os.environ.get('REVIEW_PILOT_INPUT',rules.OUT)))
    p.add_argument('--batch-rows',type=int,default=int(os.environ.get('REVIEW_BATCH_ROWS',5000)))
    p.add_argument('--batch-mib',type=int,default=int(os.environ.get('REVIEW_BATCH_MIB',16)))
    p.add_argument('--max-record-mib',type=int,default=int(os.environ.get('REVIEW_MAX_RECORD_MIB',16)))
    p.add_argument('--min-free-gb',type=float,default=float(os.environ.get('REVIEW_MIN_FREE_GB',8)))
    p.add_argument('--row',type=int);p.add_argument('--fail-before-commit',action='store_true');p.add_argument('--fail-after-commit',action='store_true')
    a=p.parse_args();a.work=a.work.resolve();a.pilot_input=a.pilot_input.resolve()
    if a.source_work is not None:a.source_work=a.source_work.resolve()
    if not 1<=a.batch_rows<=50000 or not 1<=a.batch_mib<=64 or not 1<=a.max_record_mib<=64 or a.max_batches<0 or a.input_limit or a.min_free_gb<0:
        raise ValueError('Invalid limits; full input cannot be truncated')
    if a.action=='check':
        m=validate(a) if (a.work/'manifest.json').exists() else config(a)
        plan=require_storage(a,m)
        print(dumps(dict(prerequisite_passed=True,total=m['source']['total'],mode=a.mode,
            semantic=m['semantic'],storage=plan)));return
    if a.action=='inspect':
        with database(a.work,True) as c:
            raw,clean=review(c,a.row);mapping=c.execute('SELECT representative_row FROM review_mapping WHERE source_row_num=?',(a.row,)).fetchone()
            print(dumps(dict(source_record_id=raw['source_file']+'#'+str(a.row),raw=raw,clean_summary=clean[0],clean_text=clean[1],logical_id='lr:'+str(mapping[0]) if mapping else None)))
        return
    {'init':initialize,'compute':compute,'commit':commit,'finish':finish,'status':status}[a.action](a)


if __name__=='__main__':main()
