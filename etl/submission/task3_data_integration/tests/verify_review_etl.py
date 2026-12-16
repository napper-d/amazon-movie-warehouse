"""Isolated review ETL recovery, whole-sample equivalence and scale-boundary checks."""
import copy
import csv
import json
from pathlib import Path
import sqlite3
import sys
import time
from types import SimpleNamespace
import uuid

TASK=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(TASK/'tools'))
import review_clean_etl as etl
import review_clean_demo as demo


def args(work,pilot=demo.OUT,rows=137,mib=1):
    return SimpleNamespace(work=work,source_work=TASK/'output/entity_merge_verification/kitchen_collections_v2',
        mode='pilot',pilot_input=pilot,batch_rows=rows,batch_mib=mib,max_record_mib=16,min_free_gb=0,
        max_batches=0,fail_before_commit=False,fail_after_commit=False)


def gate(a):
    with (a.work/'quality_input.csv').open(newline='',encoding='utf-8') as f:row=next(csv.DictReader(f))
    row['quality_ok']='Y'
    with (a.work/'quality_checked.csv').open('w',newline='',encoding='utf-8') as f:
        w=csv.DictWriter(f,fieldnames=list(row));w.writeheader();w.writerow(row)


def state(a):
    with etl.database(a.work,True) as c:return dict(c.execute('SELECT * FROM run').fetchone())


def finish_all(a):
    while not state(a)['complete']:
        etl.initialize(a)
        with (a.work/'batch_plan.csv').open() as f:n=len(list(csv.DictReader(f)))
        for _ in range(n):etl.compute(a);gate(a);etl.commit(a)
        etl.finish(a)


def expect_fail(fn):
    try:fn()
    except (ValueError,RuntimeError):return
    raise AssertionError('Expected failure did not occur')


def fixture(folder,large=False):
    folder.mkdir()
    real=demo.OUT/'input_reviews.json';base=etl.read(real)[0]
    products={k:dict(asin=k,title=k,movie_id=movie,cross_eligible=ok) for k,movie,ok in [('A','M',True),('B','M',True),('C','OTHER',True),('PACK',None,False)]}
    rows=[]
    for n in range(1,1001):
        r=dict(base,source_row_num=n,product_id='A',reviewer_id='USER' if large or n<=12 else 'unknown',
            review_summary='Summary',review_text='A & B',review_score='5.0',review_time_epoch=1200000000)
        rows.append(r)
    if not large:
        rows[2]['product_id']='B'
        rows[3]['review_text']='<p>A &amp; B</p>'
        rows[4]['product_id']='C'
        rows[5]['product_id']='PACK'
        rows[6]['review_score']='4.0'
        rows[7]['review_time_epoch']+=1
        rows[8]['reviewer_id']='OTHER'
        rows[9]['review_text']='A & B!'
        rows[10].update(product_id='B',review_text='<p>A &amp; B</p>')
        rows[11].update(product_id='C',review_text='A &amp; B')
        # Put the normalized variant in the next 137-row batch without hundreds
        # of artificial 3-row batches for the unknown-user filler records.
        rows=rows[:3]+rows[12:146]+rows[3:12]+rows[146:]
        for n,r in enumerate(rows,1):r['source_row_num']=n
    etl.atomic(folder/'input_reviews.json',rows);etl.atomic(folder/'input_products.json',products)
    etl.atomic(folder/'manifest.json',dict(input_sha256=demo.digest(rows),products_sha256=demo.digest(products)))


def main():
    root=TASK/'output/review_etl_verification'/uuid.uuid4().hex;root.mkdir(parents=True)
    started=time.perf_counter();a=args(root/'real1000');etl.initialize(a)
    etl.compute(a);gate(a)
    # Missing/stale native gate must never commit.
    check=a.work/'quality_checked.csv';original=check.read_bytes();check.write_bytes(original.replace(b'Y',b'N'))
    expect_fail(lambda:etl.commit(a));assert state(a)['processed']==0
    check.write_bytes(original)
    a.fail_before_commit=True;expect_fail(lambda:etl.commit(a));a.fail_before_commit=False
    assert state(a)['processed']==0
    with etl.database(a.work,True) as c:
        assert c.execute('SELECT count(*) FROM review').fetchone()[0]==0
        assert c.execute('SELECT count(*) FROM key_bucket').fetchone()[0]==0
    a.fail_after_commit=True;expect_fail(lambda:etl.commit(a));a.fail_after_commit=False
    committed=state(a)['processed'];assert 0<committed<=137
    expect_fail(lambda:etl.commit(a));assert state(a)['processed']==committed
    # Release the test's own metadata lock; initialize must resume, not erase data.
    etl.finish(a)
    a.batch_rows=400;a.batch_mib=2 # change resource limits on recovery, same run/data
    finish_all(a)
    expected={r['source_row_num']:int(r['logical_id'].split(':')[1]) for r in etl.read(demo.OUT/'results.json')['reviews']}
    frozen={r['source_row_num']:r for r in etl.read(demo.OUT/'input_reviews.json')}
    with etl.database(a.work,True) as c:
        actual=dict(c.execute('SELECT source_row_num,representative_row FROM review_mapping'))
        assert actual==expected
        assert sum(r['member_count'] for r in c.execute('SELECT member_count FROM logical_review'))==1000
        # A spanning forest stores exactly one edge per successful union.
        assert c.execute('SELECT count(*) FROM duplicate_evidence').fetchone()[0]==1000-len(set(expected.values()))
        assert not c.execute('PRAGMA foreign_key_check').fetchall()
        for n in frozen:
            raw,clean=etl.review(c,n)
            assert raw==frozen[n]
            assert clean==[demo.clean(raw['review_summary']),demo.clean(raw['review_text'])]
    count_before=state(a);etl.initialize(a);etl.finish(a);assert state(a)==count_before
    # Force all content keys to collide; full-value comparison must protect identity.
    source=root/'collision_input';fixture(source)
    b=args(root/'collision',source,rows=137)
    original_hash=etl.key_digest
    try:
        etl.key_digest=lambda value:b'forced-collision'
        etl.initialize(b);finish_all(b)
    finally:etl.key_digest=original_hash
    reference=demo.build(copy.deepcopy(etl.read(source/'input_reviews.json')),etl.read(source/'input_products.json'))[0]
    with etl.database(b.work,True) as c:
        assert dict(c.execute('SELECT source_row_num,representative_row FROM review_mapping'))=={r['source_row_num']:int(r['logical_id'].split(':')[1]) for r in reference}
    # A 1000-member group must store 999 forest edges, not 499500 pairs.
    source2=root/'large_input';fixture(source2,True)
    d=args(root/'large_group',source2,rows=500)
    etl.initialize(d);finish_all(d)
    with etl.database(d.work,True) as c:
        assert c.execute('SELECT count(*) FROM duplicate_evidence').fetchone()[0]==999
        assert c.execute('SELECT count(*) FROM logical_review').fetchone()[0]==1
        assert c.execute('SELECT member_count FROM logical_review').fetchone()[0]==1000
    # Disk rejection occurs before changing committed progress.
    disk=etl.shutil.disk_usage;before=state(d)
    try:
        etl.shutil.disk_usage=lambda _:SimpleNamespace(free=0)
        expect_fail(lambda:etl.capacity(d))
    finally:etl.shutil.disk_usage=disk
    assert state(d)==before
    assert etl.project_remaining(1000000,10000,201*1024**2,200*1024**2)<200*1024**2
    # Byte budget is effective even with a much larger row limit.
    big=args(root/'byte_capped',rows=50000,mib=1);etl.initialize(big);etl.compute(big)
    meta=etl.read(big.work/'current.json');assert meta['input_rows']<1000
    etl.finish(big)
    size=(a.work/'reviews.sqlite').stat().st_size
    result=dict(real1000_state=state(a),real1000_components_equal_demo=True,raw_and_clean_values_equal=True,
        rollback=True,post_commit_recovery=True,stale_commit_rejected=True,native_gate_required=True,
        idempotence=True,forced_hash_collision_safe=True,large_group_edges=999,
        disk_guard_preserves_progress=True,byte_cap_rows=meta['input_rows'],
        resource_limit_change_on_resume=True,fixed_storage_excluded_from_projection=True,
        result_bytes=size,elapsed_seconds=round(time.perf_counter()-started,2),
        note='Python quality-gate simulation here; actual Kitchen is verified separately. No full task started.')
    etl.atomic(root/'verification.json',result)
    print('VERIFICATION_RESULT '+etl.dumps(dict(directory=str(root),**result)))


if __name__=='__main__':main()
