"""Versioned, resumable PDI stage after the original entity_merge job.

Baseline integration.sqlite is opened read-only. This stage materializes a complete
person/alias/relationship projection in a separate SQLite database, plus revisions.
"""
import argparse
from contextlib import contextmanager
import datetime
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import time

import person_identity_rules as rules

TASK = Path(__file__).resolve().parents[1]
TABLES = ('person', 'person_group', 'person_alias', 'movie_person', 'relationship_evidence')
SCHEMA = '''
CREATE TABLE IF NOT EXISTS update_run(id INTEGER PRIMARY KEY CHECK(id=1),signature TEXT NOT NULL,last_rowid INTEGER NOT NULL DEFAULT 0,processed INTEGER NOT NULL DEFAULT 0,proposed INTEGER NOT NULL DEFAULT 0,applied INTEGER NOT NULL DEFAULT 0,blocked INTEGER NOT NULL DEFAULT 0,initialized INTEGER NOT NULL DEFAULT 0,complete INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS update_batch(batch_no INTEGER PRIMARY KEY,last_rowid INTEGER UNIQUE,processed INTEGER,proposed INTEGER,applied INTEGER,blocked INTEGER,committed_at TEXT);
CREATE TABLE IF NOT EXISTS identity_cache(cid TEXT PRIMARY KEY,payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS component_identity(person_id TEXT PRIMARY KEY,nconst TEXT);
CREATE TABLE IF NOT EXISTS person(person_id TEXT PRIMARY KEY,representative_credit TEXT NOT NULL,human_verified INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS person_group(cid TEXT PRIMARY KEY,person_id TEXT REFERENCES person(person_id),status TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS person_group_identity ON person_group(person_id,cid);
CREATE TABLE IF NOT EXISTS person_alias(credit_id TEXT PRIMARY KEY,person_id TEXT NOT NULL REFERENCES person(person_id),raw_name TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS movie_person(movie_id TEXT,person_id TEXT REFERENCES person(person_id),role TEXT,PRIMARY KEY(movie_id,person_id,role));
CREATE TABLE IF NOT EXISTS relationship_evidence(credit_id TEXT PRIMARY KEY,movie_id TEXT,person_id TEXT REFERENCES person(person_id),role TEXT);
CREATE INDEX IF NOT EXISTS relationship_person ON relationship_evidence(person_id);
CREATE INDEX IF NOT EXISTS alias_person ON person_alias(person_id);
CREATE INDEX IF NOT EXISTS movie_person_person ON movie_person(person_id);
CREATE TABLE IF NOT EXISTS person_redirect(old_person_id TEXT PRIMARY KEY,new_person_id TEXT NOT NULL REFERENCES person(person_id));
CREATE TABLE IF NOT EXISTS decision_revision(source_rowid INTEGER PRIMARY KEY,left_id TEXT,right_id TEXT,old_decision TEXT,proposed_decision TEXT,effective_decision TEXT,old_payload TEXT NOT NULL,reason TEXT NOT NULL,evidence TEXT NOT NULL,rule_version TEXT NOT NULL);
'''


def dumps(x): return json.dumps(x, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
def digest(p): return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def source_signature(path, pilot):
    stat = path.stat()
    c = sqlite3.connect(path.as_uri()+'?mode=ro', uri=True)
    try:
        if not all(r[0] for r in c.execute('SELECT finalized FROM phase')):
            raise ValueError('Baseline merge phases must be finalized')
        run_id = c.execute('SELECT run_id FROM run').fetchone()[0]
    finally: c.close()
    wal=Path(str(path)+'-wal')
    return dict(source=str(path), source_size=stat.st_size, source_mtime_ns=stat.st_mtime_ns,
                wal_size=wal.stat().st_size if wal.exists() else 0,
                wal_mtime_ns=wal.stat().st_mtime_ns if wal.exists() and wal.stat().st_size else 0,
                source_run_id=run_id, rule=rules.VERSION, pilot=pilot,
                code={name:digest(TASK/'tools'/name) for name in ['person_identity_rules.py','person_rule_update_etl.py']})


@contextmanager
def transaction(c):
    c.execute('BEGIN IMMEDIATE')
    try: yield; c.commit()
    except BaseException: c.rollback(); raise


@contextmanager
def lease(work):
    # OS-held byte-range lock; the file's existence is not a liveness signal.
    import msvcrt
    f=(work/'update.lock').open('a+b');f.seek(0);f.write(b'0');f.flush();f.seek(0)
    try: msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
    except OSError: f.close(); raise RuntimeError('Another person update process holds this output')
    try: yield
    finally: f.seek(0);msvcrt.locking(f.fileno(),msvcrt.LK_UNLCK,1);f.close()


def connect(source, work, pilot=False):
    source=Path(source).resolve();work=Path(work).resolve()
    if source == work/'integration.sqlite': raise ValueError('Output must differ from baseline')
    work.mkdir(parents=True,exist_ok=True)
    signature=dumps(source_signature(source,pilot))
    c=sqlite3.connect((work/'integration.sqlite').as_uri(),uri=True,isolation_level=None,timeout=30)
    c.row_factory=sqlite3.Row;c.execute('PRAGMA foreign_keys=ON');c.execute('PRAGMA journal_mode=WAL');c.execute('PRAGMA synchronous=FULL')
    c.executescript(SCHEMA)
    c.execute('ATTACH DATABASE ? AS baseline',(source.as_uri()+'?mode=ro',))
    old=c.execute('SELECT signature FROM update_run WHERE id=1').fetchone()
    if old and old[0]!=signature: c.close();raise ValueError('Frozen source or rule/code changed; use another output directory')
    c.execute('INSERT OR IGNORE INTO update_run(id,signature) VALUES(1,?)',(signature,))
    return c


def initialize(c):
    if c.execute('SELECT initialized FROM update_run').fetchone()[0]:return
    with transaction(c):
        for table in TABLES:c.execute(f'INSERT INTO main.{table} SELECT * FROM baseline.{table}')
        c.execute('UPDATE update_run SET initialized=1')


def identity(c,cid):
    cached=c.execute('SELECT payload FROM identity_cache WHERE cid=?',(cid,)).fetchone()
    if cached:return json.loads(cached[0])
    cr=json.loads(c.execute('SELECT payload FROM baseline.credit WHERE cid=?',(cid,)).fetchone()[0])
    p=json.loads(c.execute('SELECT payload FROM baseline.product WHERE asin=?',(cr['asin'],)).fetchone()[0])
    field='directors' if cr['role']=='director' else 'actors'
    assertions=[json.loads(r[0]) for r in c.execute('SELECT payload FROM baseline.source_assertion WHERE asin=? AND field_name=?',(cr['asin'],field))]
    value=rules.identity(cr,p,assertions)
    c.execute('INSERT INTO identity_cache VALUES(?,?)',(cid,dumps(value)))
    return value


def component(c,pid):
    cached=c.execute('SELECT nconst FROM component_identity WHERE person_id=?',(pid,)).fetchone()
    if cached:return cached[0]
    ids=set();valid=True
    for row in c.execute('SELECT cid FROM person_group WHERE person_id=?',(pid,)).fetchall():
        x=identity(c,row[0])
        if not x['eligible'] or len(x['name_ids'])!=1:valid=False;break
        ids.update(x['name_ids'])
    value=next(iter(ids)) if valid and len(ids)==1 else None
    c.execute('INSERT INTO component_identity VALUES(?,?)',(pid,value))
    return value


def merge(c,left,right,nconst):
    a=c.execute('SELECT person_id FROM person_group WHERE cid=?',(left,)).fetchone()[0]
    b=c.execute('SELECT person_id FROM person_group WHERE cid=?',(right,)).fetchone()[0]
    if not a or not b:return False,'人物主体未落库，保留复核'
    if component(c,a)!=nconst or component(c,b)!=nconst:
        return False,'受影响人物簇有缺失或冲突身份依据，保留整体复核'
    if a==b:return True,'已有同一人物分组；补记新版直接支持'
    keep,drop=sorted((a,b))
    c.execute('UPDATE person_group SET person_id=?,status=? WHERE person_id=?',(keep,'person_identity_v2',drop))
    c.execute('UPDATE person_alias SET person_id=? WHERE person_id=?',(keep,drop))
    c.execute('UPDATE relationship_evidence SET person_id=? WHERE person_id=?',(keep,drop))
    c.execute('INSERT OR IGNORE INTO movie_person SELECT movie_id,?,role FROM movie_person WHERE person_id=?',(keep,drop))
    c.execute('DELETE FROM movie_person WHERE person_id=?',(drop,))
    c.execute('UPDATE person_redirect SET new_person_id=? WHERE new_person_id=?',(keep,drop))
    c.execute('INSERT INTO person_redirect VALUES(?,?)',(drop,keep))
    c.execute('DELETE FROM component_identity WHERE person_id=?',(drop,))
    c.execute('DELETE FROM person WHERE person_id=?',(drop,))
    return True,'双方完整人物簇均唯一对应同一标识；合并并同步别名与参演关系'


def run(c,args):
    initialize(c)
    if c.execute('SELECT complete FROM update_run').fetchone()[0]:return
    batches=0
    while True:
        last=c.execute('SELECT last_rowid FROM update_run').fetchone()[0]
        where="kind='person'" if args.pilot else "kind='person' AND decision='review'"
        rows=c.execute(f'SELECT rowid source_rowid,* FROM baseline.decision WHERE {where} AND rowid>? ORDER BY rowid LIMIT ?',(last,args.batch_size)).fetchall()
        if not rows:
            with transaction(c):c.execute('UPDATE update_run SET complete=1')
            break
        proposed=applied=blocked=0
        with transaction(c):
            for r in rows:
                f=json.loads(r['features'])
                if r['decision']!='review' or r['cluster_decision'] or (f.get('name_jaro') or 0)<.97 or f.get('same_proposed_work') or f.get('family_equal')==0:continue
                a,b=identity(c,r['left_id']),identity(c,r['right_id'])
                decision,reason=rules.upgrade(r['decision'],r['cluster_decision'],f,a,b)
                if decision!='suggest_merge':continue
                proposed+=1
                accepted,cluster_reason=merge(c,r['left_id'],r['right_id'],a['name_ids'][0])
                applied+=int(accepted);blocked+=int(not accepted)
                c.execute('INSERT INTO decision_revision VALUES(?,?,?,?,?,?,?,?,?,?)',(r['source_rowid'],r['left_id'],r['right_id'],r['cluster_decision'] or r['decision'],decision,
                    decision if accepted else 'review',dumps(dict(r)),reason+'；'+cluster_reason,dumps(dict(left=a,right=b)),rules.VERSION))
            last=rows[-1]['source_rowid']
            number=c.execute('SELECT count(*)+1 FROM update_batch').fetchone()[0]
            c.execute('INSERT INTO update_batch VALUES(?,?,?,?,?,?,?)',(number,last,len(rows),proposed,applied,blocked,datetime.datetime.now(datetime.timezone.utc).isoformat()))
            c.execute('UPDATE update_run SET last_rowid=?,processed=processed+?,proposed=proposed+?,applied=applied+?,blocked=blocked+?',(last,len(rows),proposed,applied,blocked))
            if args.fail_before_commit and batches==0:raise RuntimeError('TEST injected failure before commit')
        batches+=1
        print(dumps(dict(event='committed',batch=number,processed=len(rows),proposed=proposed,applied=applied,blocked=blocked)),flush=True)
        if args.fail_after_commit and batches==1:raise RuntimeError('TEST injected failure after commit')
        if args.max_batches and batches>=args.max_batches:break


def verify(c,require_complete=False):
    state=dict(c.execute('SELECT * FROM update_run').fetchone());state.pop('signature')
    if require_complete and not state['complete']:raise ValueError('Rule update not finished')
    assert not c.execute('PRAGMA main.foreign_key_check').fetchone(),'Foreign key error'
    counts={t:c.execute(f'SELECT count(*) FROM main.{t}').fetchone()[0] for t in TABLES}
    base={t:c.execute(f'SELECT count(*) FROM baseline.{t}').fetchone()[0] for t in TABLES}
    assert counts['person_group']==base['person_group'] and counts['person_alias']==base['person_alias']
    assert counts['relationship_evidence']==base['relationship_evidence']
    redirects=c.execute('SELECT count(*) FROM person_redirect').fetchone()[0]
    assert counts['person']==base['person']-redirects
    assert c.execute('SELECT count(*) FROM decision_revision').fetchone()[0]==state['proposed']==state['applied']+state['blocked']
    assert c.execute("SELECT count(*) FROM decision_revision WHERE effective_decision='suggest_merge'").fetchone()[0]==state['applied']
    assert not c.execute('''SELECT 1 FROM relationship_evidence e LEFT JOIN movie_person p ON p.movie_id=e.movie_id AND p.person_id=e.person_id AND p.role=e.role WHERE p.person_id IS NULL LIMIT 1''').fetchone()
    return dict(rule=rules.VERSION,state=state,counts=counts,baseline_counts=base,merged_person_groups=redirects,quality_ok=True)


def main():
    p=argparse.ArgumentParser();p.add_argument('action',choices=['run','verify','check'])
    p.add_argument('--source',type=Path,required=True);p.add_argument('--work',type=Path,required=True)
    p.add_argument('--pilot',action='store_true');p.add_argument('--batch-size',type=int,default=1000)
    p.add_argument('--max-batches',type=int,default=0);p.add_argument('--fail-before-commit',action='store_true');p.add_argument('--fail-after-commit',action='store_true')
    args=p.parse_args()
    if args.batch_size<1 or args.batch_size>10000:raise ValueError('Invalid batch size')
    if not args.pilot and (args.fail_before_commit or args.fail_after_commit):raise ValueError('Fault injection is pilot-only')
    if args.action=='check':print(dumps(source_signature(args.source.resolve(),args.pilot)));return
    args.work.mkdir(parents=True,exist_ok=True)
    with lease(args.work):
        c=connect(args.source,args.work,args.pilot)
        try:
            if args.action=='run':run(c,args)
            result=verify(c,args.action=='verify');(args.work/'summary.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
            print(dumps(result),flush=True)
        finally:c.close()


if __name__=='__main__':main()
