"""Fixed 1000-pair integration fixture, recovery/idempotency and shared-rule tests."""
import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import sqlite3
import sys
import uuid

TASK=Path(__file__).resolve().parents[1];sys.path.insert(0,str(TASK/'tools'))
import person_rule_update_etl as etl
import person_identity_rules as rules


def prepare(root):
    root.mkdir(parents=True,exist_ok=True);path=root/'baseline1000.sqlite'
    if path.exists():
        with sqlite3.connect(path) as fixture:
            fixture.execute('CREATE INDEX IF NOT EXISTS assertion_product ON source_assertion(asin,field_name)')
            fixture.execute('CREATE INDEX IF NOT EXISTS decision_state ON decision(kind,decision)')
        return path
    sample=TASK/'output/person_rule_replay1000_20261103/sample.jsonl'
    rows=[json.loads(x) for x in sample.open(encoding='utf-8')]
    source=TASK/'output/entity_merge_full/integration.sqlite'
    c=sqlite3.connect(source.resolve().as_uri()+'?mode=ro',uri=True);c.row_factory=sqlite3.Row
    out=sqlite3.connect(path)
    tables=['run','phase','product','credit','source_assertion','decision','person','person_group','person_alias','movie_person','relationship_evidence','movie']
    for t in tables:out.execute(c.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?",(t,)).fetchone()[0])
    def put(t,rs,rowids=False):
        data=[tuple(r) for r in rs]
        if data:out.executemany(f'INSERT INTO {t}'+('(rowid,'+','.join(data_columns[t])+')' if rowids else '')+' VALUES('+','.join('?'*len(data[0]))+')',data)
    def selected(t,key,ids):
        ids=list(ids)
        for i in range(0,len(ids),250):
            q=ids[i:i+250]
            yield from c.execute(f'SELECT * FROM {t} WHERE {key} IN ('+','.join('?'*len(q))+')',q)
    cids={r[k] for r in rows for k in ['left_id','right_id']}
    groups=list(selected('person_group','cid',cids));pids={r['person_id'] for r in groups if r['person_id']}
    # Bring whole existing clusters, not just sampled endpoints, into the fixture.
    groups=[r for r in c.execute('SELECT * FROM person_group') if r['cid'] in cids or r['person_id'] in pids]
    cids.update(r['cid'] for r in groups)
    credits=list(selected('credit','cid',cids));asins={r['asin'] for r in credits}
    put('run',c.execute('SELECT * FROM run'));put('phase',c.execute('SELECT * FROM phase'))
    put('product',selected('product','asin',asins));put('credit',credits)
    put('source_assertion',selected('source_assertion','asin',asins));put('person',selected('person','person_id',pids));put('person_group',groups)
    put('person_alias',selected('person_alias','credit_id',cids))
    evidence=list(selected('relationship_evidence','credit_id',cids));put('relationship_evidence',evidence)
    triples={(r['movie_id'],r['person_id'],r['role']) for r in evidence}
    if triples:out.executemany('INSERT INTO movie_person VALUES(?,?,?)',sorted(triples))
    put('movie',selected('movie','movie_id',{r['movie_id'] for r in evidence}))
    # Keep source rowids so the exact same 1000 pairs can be replayed and audited.
    data_columns={'decision':[r[1] for r in c.execute('PRAGMA table_info(decision)')]}
    rids=[r['source_rowid'] for r in rows]
    for i in range(0,len(rids),250):
        chunk=rids[i:i+250];put('decision',c.execute('SELECT rowid,* FROM decision WHERE rowid IN ('+','.join('?'*len(chunk))+')',chunk),True)
    out.execute('CREATE INDEX assertion_product ON source_assertion(asin,field_name)')
    out.execute('CREATE INDEX decision_state ON decision(kind,decision)')
    out.commit();out.close();c.close()
    (root/'fixture_manifest.json').write_text(json.dumps(dict(source=str(source.resolve()),frozen_sample_sha256=hashlib.sha256(sample.read_bytes()).hexdigest(),pairs=1000,credits=len(cids),complete_baseline_groups=len(pids)),indent=2),encoding='utf-8')
    return path


def snapshot(c):
    return {t:c.execute('SELECT * FROM '+t+' ORDER BY 1,2').fetchall() for t in list(etl.TABLES)+['decision_revision','person_redirect']}


def main():
    root=TASK/'output/person_rule_update_verification';source=prepare(root)
    run_root=root/('checks_'+uuid.uuid4().hex[:8]);run_root.mkdir()
    args=type('Args',(),dict(pilot=True,batch_size=100,max_batches=0,fail_before_commit=False,fail_after_commit=False))()
    work=run_root/'resumed'
    c=etl.connect(source,work,True)
    try:c.execute('UPDATE baseline.phase SET finalized=finalized');raise AssertionError('Baseline must be read-only')
    except sqlite3.OperationalError as e:assert 'readonly' in str(e)
    args.fail_before_commit=True
    try:etl.run(c,args);raise AssertionError('Expected before-commit failure')
    except RuntimeError as e:assert 'TEST injected' in str(e)
    assert c.execute('SELECT processed FROM update_run').fetchone()[0]==0
    args.fail_before_commit=False;args.fail_after_commit=True
    try:etl.run(c,args);raise AssertionError('Expected after-commit failure')
    except RuntimeError as e:assert 'TEST injected' in str(e)
    assert c.execute('SELECT processed FROM update_run').fetchone()[0]==100
    c.close();args.fail_after_commit=False
    # Recover through a new connection/process-equivalent state.
    c=etl.connect(source,work,True);etl.run(c,args);result=etl.verify(c,True)
    assert result['state']['processed']==1000 and result['state']['proposed']==131
    before=snapshot(c);etl.run(c,args);assert snapshot(c)==before
    c.close()
    one=etl.connect(source,run_root/'one_pass',True);args.batch_size=1000;etl.run(one,args);etl.verify(one,True)
    # Compare business data, entity IDs and revision evidence, not commit timestamps.
    expected={t:[tuple(r) for r in rs] for t,rs in before.items()}
    assert {t:[tuple(r) for r in rs] for t,rs in snapshot(one).items()}==expected
    one.close()
    sample=[json.loads(x) for x in (TASK/'output/person_rule_replay1000_20261103/sample.jsonl').open(encoding='utf-8')]
    proposed=[]
    for r in sample:
        a,b=(rules.identity(r[s]['credit'],r[s]['product'],r[s]['matching_assertions']) for s in ['left','right'])
        if rules.upgrade(r['old_raw_decision'],r['old_cluster_decision'],r['features'],a,b)[0]!=r['old_effective_decision']:proposed.append(r['source_rowid'])
    assert len(proposed)==131
    result.update(fixed_pairs=1000,before_commit_rollback=True,after_commit_recovery=True,repeated_run_idempotent=True,one_pass_matches_resumed=True,shared_rule_replay_proposals=len(proposed))
    (root/'verification.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(result,ensure_ascii=False))


if __name__=='__main__':main()
