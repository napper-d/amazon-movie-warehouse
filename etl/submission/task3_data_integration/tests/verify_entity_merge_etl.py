"""Isolated real-1000 regression, cross-batch and transactional recovery verification."""
import contextlib
import csv
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import time
import uuid
from unittest.mock import patch

TASK=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(TASK/'tools'))
import entity_merge_etl as etl
from enriched_merge_input import adapt


def quality(args):
    """Test-only stand-in; the separate Kitchen run exercises native PDI quality."""
    ctx=etl.read(args.work/'current.json')
    assert 0<ctx['input_rows']<=100 and ctx['result_rows']==ctx['input_rows'] and ctx['candidate_rows']==ctx['view_rows']
    fields=['input_rows','result_rows','candidate_rows','view_rows','assertions','quality_ok']
    with (args.work/'quality_checked.csv').open('w',encoding='utf-8',newline='') as f:
        w=csv.DictWriter(f,fieldnames=fields);w.writeheader();w.writerow({**{k:ctx[k] for k in fields[:-1]},'quality_ok':'Y'})


def main(report_name='verification_collections.json'):
    start=time.perf_counter();source=TASK/'samples/movie_merge'
    root=TASK/'output/entity_merge_verification';root.mkdir(exist_ok=True)
    work=root/('python_collections_'+uuid.uuid4().hex[:8])
    args=etl.parser().parse_args(['init','--work',str(work),'--mode','pilot','--source-work',str(source),'--min-free-gb','0'])
    os.environ['MERGE_SESSION_TOKEN']=uuid.uuid4().hex;os.environ['MERGE_OWNER_PID']=str(os.getpid())
    capture=io.StringIO()
    with contextlib.redirect_stdout(capture):
        for phase in etl.PHASES:
            args.phase=phase;etl.initialize(args)
            while True:
                with etl.db(work,True) as c:
                    state=c.execute('SELECT * FROM phase WHERE name=?',(phase,)).fetchone()
                    if state['last_batch']==state['total_batches']:break
                etl.compute(args);quality(args)
                if phase=='input' and state['last_batch']==0:
                    args.fail_before_commit=True
                    try:etl.commit(args);raise AssertionError('Expected pre-commit fault')
                    except RuntimeError as e:assert 'TEST failure' in str(e)
                    with etl.db(work,True) as c:assert c.execute('SELECT count(*) FROM product').fetchone()[0]==0
                    args.fail_before_commit=False;args.fail_after_commit=True
                    try:etl.commit(args);raise AssertionError('Expected post-commit fault')
                    except RuntimeError as e:assert 'TEST failure' in str(e)
                    args.fail_after_commit=False
                    try:etl.commit(args);raise AssertionError('Expected stale checkpoint rejection')
                    except ValueError:pass
                    # A new initialization resumes at batch 2, not the committed batch 1.
                    etl.initialize(args)
                    with etl.db(work,True) as c:assert c.execute('SELECT last_batch FROM phase WHERE name=\'input\'').fetchone()[0]==1
                elif phase=='input' and state['last_batch']==1:
                    real_atomic=etl.atomic
                    def locked_display(path,value):
                        if Path(path).name=='latest.json':raise PermissionError('TEST locked display')
                        return real_atomic(path,value)
                    with patch.object(etl,'atomic',side_effect=locked_display):etl.commit(args)
                    with etl.db(work,True) as c:
                        assert c.execute("SELECT last_batch FROM phase WHERE name='input'").fetchone()[0]==2
                else:etl.commit(args)
            etl.finish(args)
        first=etl.status(args)
        for phase in etl.PHASES:
            args.phase=phase;etl.initialize(args);etl.finish(args)
        second=etl.status(args)
    assert first['counts']==second['counts'] and first['decisions']==second['decisions'] and second['complete']
    differences=[]
    with etl.db(work,True) as c:
        collection_asins={r[0] for r in c.execute('SELECT asin FROM collection_product')}
        for kind in ['movie','person']:
            expected={}
            with (source/('movie_comparisons.csv' if kind=='movie' else 'person_comparisons.csv')).open(encoding='utf-8-sig',newline='') as f:
                for r in csv.DictReader(f):expected[tuple(sorted((r['left_id'],r['right_id'])))]=r['decision']
            actual={tuple(sorted((r['left_id'],r['right_id']))):r['decision'] for r in c.execute('SELECT * FROM decision WHERE kind=? AND decision!=\'not_displayed\'',(kind,))}
            assert set(actual)==set(expected),(kind,len(actual),len(expected))
            for pair in actual:
                if actual[pair]!=expected[pair]:
                    assert kind=='movie' and set(pair)&collection_asins and actual[pair]=='review',(kind,pair,actual[pair],expected[pair])
                    differences.append(dict(kind=kind,pair=pair,before=expected[pair],after=actual[pair],reason='collection special-form routing'))
        assert c.execute('SELECT count(*) FROM decision WHERE kind=\'movie\'').fetchone()[0]==2238
        assert c.execute('SELECT count(*) FROM decision WHERE kind=\'person\'').fetchone()[0]==9934
        assert c.execute("SELECT count(*) FROM effective_decision WHERE kind='movie' AND decision='suggest_merge'").fetchone()[0]==19
        assert c.execute("SELECT count(*) FROM effective_decision WHERE kind='person' AND decision='suggest_merge'").fetchone()[0]==84
        cross=c.execute('''SELECT count(*) FROM effective_decision d JOIN product a ON a.asin=d.left_id JOIN product b ON b.asin=d.right_id
            WHERE d.kind='movie' AND d.decision='suggest_merge' AND ((a.movie_order-1)/100)!=((b.movie_order-1)/100)''').fetchone()[0]
        assert cross>0
        assert c.execute('SELECT count(*) FROM collection_product').fetchone()[0]==4
        assert c.execute('SELECT count(*) FROM collection_member').fetchone()[0]==8
        assert c.execute("SELECT count(*) FROM product_movie WHERE asin='0783111231'").fetchone()[0]==6
        assert c.execute("SELECT count(*) FROM product_movie WHERE asin='B000059TCE'").fetchone()[0]==2
        assert c.execute('SELECT count(*) FROM product_outcome').fetchone()[0]==1000
        assert not c.execute('SELECT 1 FROM collection_product JOIN review_movie_attribution USING(asin)').fetchone()
        assert not c.execute('SELECT 1 FROM relationship_evidence e JOIN collection_member cm ON cm.movie_id=e.movie_id').fetchone()
        assert not c.execute('PRAGMA foreign_key_check').fetchall()
    # A-B and B-C alone must not silently merge A with C.
    c=sqlite3.connect(':memory:');c.execute('CREATE TABLE decision(kind,left_id,right_id,decision,cluster_decision,cluster_reason)')
    c.executemany('INSERT INTO decision VALUES (?,?,?,?,NULL,NULL)',[('movie','B','A','suggest_merge'),('movie','C','B','suggest_merge')])
    assert etl.groups(c,'movie',['A','B','C'])=={'A':'A','B':'B','C':'C'}
    assert c.execute("SELECT count(*) FROM decision WHERE cluster_decision='review'").fetchone()[0]==2;c.close()
    # Check the production adapter against all 1000 frozen inputs, including field lineage.
    frozen={}
    with (source/'enrichment_snapshot.jsonl').open(encoding='utf-8') as f:
        for line in f:
            item=json.loads(line);frozen[item['result']['seq']]=item
    products={p['seq']:p for p in etl.read(source/'products.json')};verified=0
    for batch in etl.read(source/'manifest.json')['source_batches']:
        assert etl.sha(batch['path'])==batch['sha256']
        for p in etl.read(batch['path']):
            if p['seq'] in products:
                item=frozen[p['seq']];assert adapt(p,item['result'],item['effective'])==products[p['seq']];verified+=1
    assert verified==1000
    result=dict(work=str(work),complete=True,source_adapter_verified=verified,
                exact_movie_candidate_pairs=2238,exact_person_candidate_pairs=9934,
                movie_suggestions=19,person_pair_suggestions=84,cross_batch_movie_suggestions=cross,
                transaction_faults='before rollback / after-commit resume / stale commit rejected',
                rerun_no_duplicates=True,clique_conflict_guard=True,foreign_keys_valid=True,
                collection_rule=etl.collections_rule.VERSION,collection_products=4,collection_members=8,
                collection_routing_changes=differences,
                locked_display_does_not_fail_committed_batch=True,
                final_counts=second['counts'],seconds=time.perf_counter()-start,
                note='Python transaction verification uses a test quality file. Native PDI is verified in a separate Kitchen run.')
    etl.atomic(root/report_name,result)
    print(json.dumps(result,ensure_ascii=False,indent=2))


if __name__=='__main__':main()
