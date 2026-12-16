"""Prepare the agreed 2026-11-05 scope for the existing enrichment job; no matching."""
import base64
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import xml.etree.ElementTree as ET

import staging
import imdb_etl as etl
import imdb_lookup as lookup
from product_row import project


def main():
    root = staging.ROOT
    scope_path = root / '维护记录/20261105增量ETL评估/差异清单与影响统计_不提交.json'
    scope = etl.read(scope_path)
    selected = [r for r in scope['changed_rows'] if r['new_capture_status'] == 'success']
    assert len(selected) == len({r['asin'] for r in selected}) == 449
    source = staging.TASK / 'output/incremental_449_20261105'
    work = staging.TASK / 'output/imdb_etl_incremental_449_20261105'
    if source.exists() or work.exists():
        raise RuntimeError('Prepared directories already exist; keep the frozen input unchanged.')
    # Read exactly the previously selected evidence, without reassessing the scope.
    import psycopg
    from amazon_pages import settings
    from amazon_pages.utils.db import build_dsn
    with psycopg.connect(build_dsn(vars(settings)), host='127.0.0.1',
                         connect_timeout=15, sslmode='disable', gssencmode='disable',
                         options='-c default_transaction_read_only=on -c statement_timeout=120000') as c:
        records = c.execute('''SELECT p.product_id,p.evidence_id,a.outcome,p.page_kind,
            p.storage_path,encode(p.content_sha256,'hex'),p.final_url,p.fetched_at,
            p.http_status,r.review_id,r.classifier_version
            FROM crawl.page_evidence p JOIN crawl.crawl_attempts a USING(attempt_id)
            LEFT JOIN LATERAL (SELECT review_id,classifier_version FROM crawl.page_classification_reviews
              WHERE evidence_id=p.evidence_id AND input_sha256=p.content_sha256
              ORDER BY review_id DESC LIMIT 1) r ON true
            WHERE p.evidence_id=ANY(%s)''', ([r['new_evidence_id'] for r in selected],)).fetchall()
    by_id = {r[1]: r for r in records}
    items = []
    for r in selected:
        v = by_id[r['new_evidence_id']]
        assert v[0] == r['asin'] and v[5] == r['new_sha256']
        path = Path(v[4])
        if not path.is_absolute():
            path = root / path
        items.append(dict(seq=r['seq'], asin=r['asin'], evidence_id=v[1],
            capture_status='success', page_kind='product', path=str(path.resolve()),
            sha256=v[5], url=v[6], fetched_at=str(v[7]), http_status=v[8],
            original_outcome=v[2], review_id=v[9], review_classifier_version=v[10]))
    with ThreadPoolExecutor(max_workers=8) as pool:
        rows = list(pool.map(staging.parse_page, items))
    # Execute the unchanged normalization/classification scripts from the existing KTR.
    ktr = staging.TASK / 'etl/t3_stage_pages.ktr'
    scripts = [s.findtext('jsScripts/jsScript/jsScript_script') for s in ET.parse(ktr).getroot().findall('step')
               if s.findtext('type') == 'ScriptValueMod']
    program = r'''const fs=require('fs'),vm=require('vm');
const input=JSON.parse(fs.readFileSync(0,'utf8'));
const script=new vm.Script(input.scripts.join('\n'));
process.stdout.write(JSON.stringify(input.rows.map(row=>{
 const ctx=vm.createContext({...row});script.runInContext(ctx);
 return {...row,...Object.fromEntries(['normalized_title','content_class','class_reason','quality_state','pdi_rule_version'].map(k=>[k,ctx[k]]))};
})));'''
    result = subprocess.run(['node', '-e', program], input=json.dumps(dict(scripts=scripts, rows=rows)),
                            text=True, encoding='utf-8', capture_output=True, check=True)
    rows = json.loads(result.stdout)
    upstream = lookup.digest(dict(baseline=scope['baseline_run_id'], items=items,
                                  parser=staging.VERSION, ktr_sha256=etl.file_hash(ktr)))
    products = []
    for row in rows:
        data = json.loads(base64.b64decode(row['payload_b64']))
        data['fields']['title'] = dict(data['fields'].get('title', {}),
            raw_value=row['raw_title'] or None, normalized_value=row['normalized_title'] or None,
            field_location=data['fields'].get('title', {}).get('field_location', 'title missing'))
        products.append(project(row, data, upstream, len(products)//100+1, staging.VERSION))
    batches = []
    for start in range(0, len(products), 100):
        part = products[start:start+100]
        path = source / 'batches' / f'{start//100+1:06d}.products.json'
        etl.atomic(path, part)
        batches.append(dict(batch=start//100+1, path=str(path.resolve()), sha256=etl.file_hash(path),
                            rows=len(part), seqs=[p['seq'] for p in part], asins=[p['asin'] for p in part]))
    sources = lookup.metadata()
    index = lookup.DATA / 'enrichment_full_lookup.sqlite'
    m = dict(workflow=etl.WORKFLOW_VERSION, rule=etl.policy.VERSION, packages=etl.base.PACKAGES,
             input_limit=0, upstream_run_id=upstream, mode='full', batches=batches, sources=sources,
             index=str(index.resolve()), index_signature=lookup.signature(sources, dict(kind='full')),
             scope=dict(kind='full'))
    m['run_id'] = lookup.digest(m)
    m['total'] = len(products)
    etl.atomic(work / 'manifest.json', m)
    etl.atomic(source / 'selection.json', dict(selection_source=str(scope_path.resolve()),
        selection_sha256=etl.file_hash(scope_path), baseline_run_id=scope['baseline_run_id'],
        upstream_run_id=upstream, rows=items, total=len(items),
        page_status_counts=dict(Counter(p['page_status'] for p in products)),
        content_class_counts=dict(Counter(p['content_class'] for p in products))))
    (source / 'asins.txt').write_text(''.join(p['asin']+'\n' for p in products), encoding='utf-8')
    print(json.dumps(dict(total=len(products), batches=len(batches), work=str(work),
        page_status=dict(Counter(p['page_status'] for p in products)),
        content_class=dict(Counter(p['content_class'] for p in products))), ensure_ascii=False))


if __name__ == '__main__':
    main()
