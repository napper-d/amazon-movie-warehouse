"""One isolated regression for append mode; never writes production databases."""
import contextlib
import csv
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import uuid

TASK=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(TASK/'tools'))
import entity_merge_etl as base
import merge_incremental as inc
import person_rule_update_etl as person
import merge_progress


def product(seq,asin,title='Shared Story',directors=None,runtime=100,status='matched_supporting_evidence',kind='movie'):
    return dict(seq=seq,asin=asin,raw_title=title,title=title,directors=directors or ['Alpha Smith'],actors=['Alice Jones'],
        runtime=runtime,year=2000,page_status='valid_product',content_class=kind,imdb_title_type='movie',
        original_title=title,evidence_id=seq,source_sha256='fixture',enrichment_status=status,
        enrichment_support=['director'],enrichment_warnings=[],newly_filled_fields=['work_release_year'],
        field_lineage={},identity_flags=[],cohort='primary')


def fixture(root):
    root.mkdir(parents=True)
    baseline=root/'baseline.sqlite';final=root/'person.sqlite';source=root/'enrichment';source.mkdir()
    c=sqlite3.connect(baseline,isolation_level=None);c.row_factory=sqlite3.Row
    c.executescript((TASK/'sql/04_entity_merge.sql').read_text(encoding='utf8'))
    merge_progress.install(c)
    with base.transaction(c):merge_progress.seed(c)
    c.execute('INSERT INTO run VALUES(?,?,?)',('baseline','{}',9))
    for phase in base.PHASES:c.execute('INSERT INTO phase VALUES(?,1,1,1)',(phase,))
    originals=[product(1,'A'),product(2,'B',runtime=110),product(3,'X',directors=['Beta Smith'])]
    new=[product(4,'0C'),product(5,'F',runtime=90),product(6,'E',directors=['Alpha Smith','Beta Smith']),
         product(7,'Y',title='Independent Film',directors=['Gamma Smith']),
         product(8,'Z',title='Independent Film',directors=['Gamma Smith']),
         product(9,'K',title='Double Feature: North & South',kind='collection',status='not_applicable')]
    for p in originals:
        c.execute('INSERT INTO product VALUES(?,?,?,?,?,NULL,?,?)',(p['seq'],p['asin'],1,p['seq'],base.rules.base.title_key(p['title']),base.rules.base.key(p['directors'][0]),base.dumps(p)))
        mid='oldAB' if p['asin'] in {'A','B'} else 'oldX'
        c.execute('INSERT OR IGNORE INTO movie VALUES(?,?,0,?,?)',(mid,'A' if mid=='oldAB' else 'X',p['title'],'rule_assigned'))
        c.execute('INSERT INTO movie_group VALUES(?,?,?,?)',(p['asin'],'A' if mid=='oldAB' else 'X',mid,'rule_assigned'))
        c.execute("INSERT INTO product_movie VALUES(?,?,'single_work',0,'rule_assigned','{}')",(p['asin'],mid))
        for cr in base.rules.credit_rows(p):
            order=c.execute('SELECT count(*)+1 FROM credit').fetchone()[0];cr['order_no']=order
            c.execute('INSERT INTO credit VALUES(?,?,?,?,NULL,?,?)',(order,cr['cid'],cr['asin'],cr['name_key'],cr['family'],base.dumps(cr)))
            pid='old:'+cr['name_key'];c.execute('INSERT OR IGNORE INTO person VALUES(?,?,0)',(pid,cr['cid']))
            c.execute("INSERT INTO person_group VALUES(?,?,'rule_assigned')",(cr['cid'],pid))
            c.execute('INSERT INTO person_alias VALUES(?,?,?)',(cr['cid'],pid,cr['name']))
            c.execute('INSERT OR IGNORE INTO movie_person VALUES(?,?,?)',(mid,pid,cr['role']))
            c.execute('INSERT INTO relationship_evidence VALUES(?,?,?,?)',(cr['cid'],mid,pid,cr['role']))
    for p in new:
        old=dict(p,enrichment_status='not_ready',newly_filled_fields=[],page_status='not_acquired')
        c.execute('INSERT INTO product VALUES(?,?,0,NULL,NULL,NULL,NULL,?)',(p['seq'],p['asin'],base.dumps(old)))
    c.execute("INSERT INTO decision VALUES('movie','B','A','suggest_merge','fixture','{}',1,NULL,NULL)")
    c.close()
    # A minimal completed final-person projection using the same schema as production.
    f=sqlite3.connect(final,isolation_level=None);f.executescript(person.SCHEMA)
    f.execute('ATTACH DATABASE ? AS b',(str(baseline),))
    for t in person.TABLES:f.execute(f'INSERT INTO main.{t} SELECT * FROM b.{t}')
    s=baseline.stat();signature=dict(source=str(baseline),source_run_id='baseline',source_size=s.st_size,source_mtime_ns=s.st_mtime_ns,rule=inc.person_rules.VERSION)
    f.execute('INSERT INTO update_run(id,signature,complete,initialized) VALUES(1,?,1,1)',(base.dumps(signature),));f.close()
    e=sqlite3.connect(source/'enrichment.sqlite')
    e.executescript('''CREATE TABLE etl_run(run_id,total,last_batch);CREATE TABLE batch(run_id,batch_no,input_rows,assertion_count);
      CREATE TABLE result(run_id,seq,asin,payload);CREATE TABLE candidate(run_id,seq,payload);
      CREATE TABLE effective(run_id,seq,payload);CREATE TABLE assertion(run_id,seq,payload);''')
    raws=[];assertion_count=0
    for p in new:
        raw=dict(seq=p['seq'],asin=p['asin'],run_id='upstream',raw_title=p['title'],normalized_title=p['title'],
            directors=[dict(name=n,quality='source_named_credit') for n in p['directors']],actors=[dict(name='Alice Jones')],
            runtime_minutes=p['runtime'],source_release_year=2000,page_status='valid_product',content_class=p['content_class'],
            evidence_id=p['seq'],source_sha256='fixture')
        raws.append(raw)
        result=dict(seq=p['seq'],asin=p['asin'],run_id='enrichment',status=p['enrichment_status'],support=['director'],quality_warnings=[])
        effective=dict(newly_filled_fields=p['newly_filled_fields'],effective_fields={})
        e.execute('INSERT INTO result VALUES(?,?,?,?)',('enrichment',p['seq'],p['asin'],base.dumps(result)))
        e.execute('INSERT INTO effective VALUES(?,?,?)',('enrichment',p['seq'],base.dumps(effective)))
        e.execute('INSERT INTO candidate VALUES(?,?,?)',('enrichment',p['seq'],'{}'))
    rawpath=source/'products.json';rawpath.write_text(base.dumps(raws),encoding='utf8')
    e.execute('INSERT INTO etl_run VALUES(?,?,?)',('enrichment',len(new),1));e.execute('INSERT INTO batch VALUES(?,?,?,0)',('enrichment',1,len(new)));e.commit();e.close()
    m=dict(run_id='enrichment',upstream_run_id='upstream',total=len(new),batches=[dict(batch=1,path=str(rawpath),sha256=base.sha(rawpath),rows=len(new),seqs=[p['seq'] for p in new],asins=[p['asin'] for p in new])])
    (source/'manifest.json').write_text(base.dumps(m),encoding='utf8')
    config=dict(active_task='fixture',tasks=[dict(id='fixture',name='isolated fixture',mode='incremental',work_dir=str(root/'result'),source_work=str(source),baseline_database=str(baseline),person_database=str(final))])
    path=root/'task.json';path.write_text(base.dumps(config),encoding='utf8')
    return path,config['tasks'][0]


def quality(args):
    ctx=base.read(args.work/'current.json');fields=['input_rows','result_rows','candidate_rows','view_rows','assertions','quality_ok']
    with (args.work/'quality_checked.csv').open('w',newline='',encoding='utf8') as f:
        w=csv.DictWriter(f,fieldnames=fields);w.writeheader();w.writerow({**{k:ctx[k] for k in fields[:-1]},'quality_ok':'Y'})


def main():
    root=TASK/'output/entity_merge_verification'/('incremental_'+uuid.uuid4().hex[:8])
    cfg,task=fixture(root);os.environ['MERGE_TASK_CONFIG']=str(cfg);os.environ['MERGE_TASK_ID']='fixture'
    os.environ['MERGE_SESSION_TOKEN']=uuid.uuid4().hex
    args=base.parser().parse_args(['init','--work',task['work_dir'],'--source-work',task['source_work'],'--min-free-gb','0'])
    before={p:base.sha(task[p]) for p in ['baseline_database','person_database']}
    with contextlib.redirect_stdout(io.StringIO()):
        for phase in base.PHASES:
            args.phase=phase;inc.initialize(args)
            while True:
                with base.db(args.work,True) as c:
                    state=c.execute('SELECT * FROM phase WHERE name=?',(phase,)).fetchone()
                if state['last_batch']==state['total_batches']:break
                inc.compute(args);quality(args)
                if phase=='input':
                    args.fail_before_commit=True
                    try:inc.commit(args);raise AssertionError('Expected rollback')
                    except RuntimeError as ex:assert 'TEST failure' in str(ex)
                    with base.db(args.work,True) as c:assert c.execute('SELECT count(*) FROM delta_product').fetchone()[0]==0
                    args.fail_before_commit=False;args.fail_after_commit=True
                    try:inc.commit(args);raise AssertionError('Expected post-commit interruption')
                    except RuntimeError as ex:assert 'TEST failure' in str(ex)
                    args.fail_after_commit=False
                    try:inc.commit(args);raise AssertionError('Expected stale batch refusal')
                    except (ValueError,RuntimeError):pass
                    inc.initialize(args)
                else:inc.commit(args)
            inc.finish(args)
        result=inc.status(args)
        for phase in base.PHASES:args.phase=phase;inc.initialize(args);inc.finish(args)
        assert inc.status(args)['counts']==result['counts']
    with base.db(args.work,True) as c:
        mapping=dict(c.execute('SELECT asin,movie_id FROM movie_group'))
        assert mapping['A']==mapping['B']==mapping['0C']=='oldAB',mapping
        assert mapping['X']=='oldX' and mapping['F']!='oldAB' and mapping['E'] not in {'oldAB','oldX'}
        assert mapping['Y']==mapping['Z'] and mapping['Y'] not in {'oldAB','oldX'}
        assert c.execute("SELECT decision,cluster_decision FROM decision WHERE kind='movie' AND left_id='B' AND right_id='A'").fetchone()[:]==('suggest_merge',None)
        assert not c.execute('SELECT 1 FROM decision WHERE left_id<=right_id').fetchone()
        assert c.execute("SELECT count(*) FROM collection_member WHERE asin='K'").fetchone()[0]==2
        assert not c.execute("SELECT 1 FROM review_movie_attribution WHERE asin='K'").fetchone()
        assert not c.execute('PRAGMA foreign_key_check').fetchone()
        counts=merge_progress.snapshot(c)[0]
        assert counts=={t:c.execute('SELECT count(*) FROM '+t).fetchone()[0] for t in merge_progress.TABLES}
    assert all(base.sha(task[p])==v for p,v in before.items())
    # Leave a fresh configuration for one native Kitchen run over this same tiny fixture.
    config=base.read(cfg);config['tasks'][0]['work_dir']=str(root/'native');native=root/'native-task.json';native.write_text(base.dumps(config),encoding='utf8')
    summary=dict(passed=True,work=str(args.work),native_config=str(native),old_groups_preserved=True,new_old_and_new_new_pairs=True,
        rollback_and_resume=True,idempotent=True,clique_and_bridge_guards=True,collection_isolated=True,source_unchanged=True,counts=result['counts'])
    (root/'verification.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf8')
    print(json.dumps(summary,ensure_ascii=False))


if __name__=='__main__':main()
