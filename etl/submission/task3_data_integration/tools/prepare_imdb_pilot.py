"""Freeze 1000 already committed products; never write to the source database."""
import datetime as dt
import hashlib
import json
from collections import Counter
from pathlib import Path

import staging

TASK = Path(__file__).resolve().parents[1]
WORK = TASK / 'output/full_v6'
OUT = TASK / 'output/imdb_pilot1000'


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    if (OUT / 'sample.json').exists():
        raise SystemExit('Frozen sample already exists; reuse it rather than resampling.')
    rid = json.loads((WORK / 'latest.json').read_text())['run_id']
    with staging.connect('postgres', WORK, readonly=True) as c:
        c.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ')
        run = c.execute('SELECT input_count,last_batch,rule_version FROM stage3.etl_run WHERE run_id=%s', (rid,)).fetchone()
        counts = c.execute('SELECT content_class,count(*) FROM stage3.product WHERE run_id=%s GROUP BY content_class', (rid,)).fetchall()
        # Entire committed prefix is the sampling frame, including every content class.
        rows = c.execute("""SELECT seq,batch_no,asin,evidence_id,raw_title,normalized_title,
            content_class,page_status,quality_state,source_record,rule_version
            FROM stage3.product WHERE run_id=%s AND batch_no<=%s
            ORDER BY md5(asin || ':imdb-pilot-20261031-v1'),seq LIMIT 1000""", (rid, run[1])).fetchall()
        seqs = [r[0] for r in rows]
        fields = c.execute('''SELECT seq,field_name,member_no,raw_value,normalized_value,field_location,quality_state
            FROM stage3.field_value WHERE run_id=%s AND seq=ANY(%s) ORDER BY seq,field_name,member_no''', (rid, seqs)).fetchall()
        credits = c.execute('''SELECT seq,credit_no,role,raw_name,normalized_name,field_location,quality_state
            FROM stage3.credit WHERE run_id=%s AND seq=ANY(%s) ORDER BY seq,credit_no''', (rid, seqs)).fetchall()
    names = ['seq','upstream_batch','asin','evidence_id','raw_title','normalized_title','content_class','page_status','quality_state','source','rule_version']
    products = {r[0]: dict(zip(names, r), run_id=rid, fields={}, credits=[]) for r in rows}
    for seq, name, no, raw, norm, loc, quality in fields:
        products[seq]['fields'].setdefault(name, []).append(dict(member_no=no, raw=raw, value=norm, location=loc, quality=quality))
    for seq, no, role, raw, norm, loc, quality in credits:
        products[seq]['credits'].append(dict(credit_no=no, role=role, raw_name=raw, name=norm, location=loc, quality=quality))
    sample = sorted(products.values(), key=lambda p:p['seq'])
    for i, p in enumerate(sample):
        p['pilot_seq'] = i+1
        p['pilot_batch'] = i//100+1
    content = json.dumps(sample, ensure_ascii=False, indent=2, default=str).encode('utf-8')
    (OUT / 'sample.json').write_bytes(content)
    ready = [p for p in sample if p['page_status']=='valid_product' and p['normalized_title']]
    usable_director = lambda p: any(x['role']=='director' and x['quality']=='source_named_credit' and x['name'].lower() not in ('n/a','unknown','cartoon') for x in p['credits'])
    summary = dict(created_at=dt.datetime.now(dt.timezone.utc).isoformat(),run_id=rid,
        upstream_last_batch=run[1],upstream_rule=run[2],upstream_total=run[0],
        committed_class_counts=dict(counts),sample_size=len(sample),
        sample_sha256=hashlib.sha256(content).hexdigest(),sampling='md5(asin + fixed seed), then original seq order',
        scope='committed prefix only; not a random sample of the future complete database',
        sample_classes=dict(Counter(p['content_class'] for p in sample)),
        title_ready=len(ready),with_director=sum(usable_director(p) for p in ready),
        with_runtime=sum(bool(p['fields'].get('runtime_minutes')) for p in ready),
        with_source_year=sum(bool(p['fields'].get('source_release_year')) for p in ready),
        input_unique_asins=len({p['asin'] for p in sample}),
        imdb_matching_executed=False,source_database_writes=0)
    (OUT / 'readiness.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2),encoding='utf-8')
    print(json.dumps(summary,ensure_ascii=False),flush=True)


if __name__ == '__main__':
    main()
