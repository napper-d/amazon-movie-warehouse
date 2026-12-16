"""Read-only replay of frozen existing person pairs; never updates production results."""
import collections
import csv
import hashlib
import html
import json
from pathlib import Path
import random
import re
import sqlite3
import time
import unicodedata
import person_identity_rules as identity_rules

TASK = Path(__file__).resolve().parents[1]
OUT = TASK / 'output/person_rule_replay1000_20261103'
SEED = 'person-incremental-replay-20261103-v1'
RULE = 'person-cross-work-unique-nconst-v1'
ORG = re.compile(r'\b(multimedia|productions?|studios?|entertainment|company|various|unknown|cartoon)\b', re.I)


def norm(value):
    value = unicodedata.normalize('NFKC', str(value or '')).casefold()
    value = re.sub(r'\s*\([ivx]+\)\s*$', '', value)
    return re.sub(r'[^\w]', '', value)


def dump(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def side(c, cid, cache):
    if cid in cache:
        return cache[cid]
    credit = json.loads(c.execute('SELECT payload FROM credit WHERE cid=?', (cid,)).fetchone()[0])
    product = json.loads(c.execute('SELECT payload FROM product WHERE asin=?', (credit['asin'],)).fetchone()[0])
    field = 'directors' if credit['role'] == 'director' else 'actors'
    evidence = [json.loads(r[0]) for r in c.execute('SELECT payload FROM source_assertion WHERE asin=? AND field_name=?', (credit['asin'], field))]
    evidence = [a for a in evidence if norm(a.get('normalized_value')) == norm(credit['name']) and a.get('nconst')]
    ids = sorted({a['nconst'] for a in evidence})
    value = dict(credit=credit, product=product, matching_assertions=evidence, name_ids=ids)
    cache[cid] = value
    return value


def decide(row):
    return identity_rules.upgrade(row['old_raw_decision'], row['old_cluster_decision'], row['features'],
        identity_rules.identity(row['left']['credit'], row['left']['product'], row['left']['matching_assertions']),
        identity_rules.identity(row['right']['credit'], row['right']['product'], row['right']['matching_assertions']))



def report(rows, summary):
    reviews = json.loads((OUT/'manual_review.json').read_text(encoding='utf-8-sig')) if (OUT/'manual_review.json').exists() else {}
    changed = {r['sample_id']: r for r in rows if r['changed']}
    assert set(reviews) <= set(changed)
    assert all(v['label'] in {'同一实体','非同一实体'} and v['sources'] for v in reviews.values())
    dump(OUT/'audit_summary.json', dict(reviewed_changed_pairs=len(reviews),
        supported_improvements=sum(v['label']=='同一实体' for v in reviews.values()),
        new_false_merges=sum(v['label']=='非同一实体' for v in reviews.values()),
        changed_not_externally_reviewed=len(changed)-len(reviews),
        selection='Purposive coverage of cross-work, cross-role, punctuation, capitalization, enriched-only, compilation and commentary cases; not a random accuracy estimate.',
        labels_independent_of_rule='Manual review based on linked external film/performer credits; equal nconst is input evidence, not ground truth.',
        full_sample_precision_recall_f1=None))
    labels={'not_displayed':'低相似度未展示','review':'待复核','do_not_merge':'不合并','suggest_merge':'建议合并'}
    esc=lambda x:html.escape(str(x if x is not None else ''),quote=True)
    def product_cell(side):
        cr,p=side['credit'],side['product'];field='actors' if cr['role']=='actor' else 'directors'
        src={'amazon_existing':'原页','imdb_rule_match':'补全'}.get(p['field_lineage'][field]['selected_source'],'其他')
        return (f'<a href="https://www.amazon.com/dp/{esc(cr["asin"])}" target="_blank" rel="noopener">{esc(p["title"])}</a>'
                f'<small>{esc(p["year"])} · {"演员" if cr["role"]=="actor" else "导演"}（{src}）<br>{esc(cr["asin"])}</small>')
    lines=[]
    for r in rows:
        a,b=r['left'],r['right'];v=reviews.get(r['sample_id']);cid=','.join(a['name_ids'])
        name=esc(a['credit']['name'])
        if a['credit']['name']!=b['credit']['name']:name+=' / '+esc(b['credit']['name'])
        note=('同一实体' if v and v['label']=='同一实体' else '非同一实体') if v else ('未做外部核查' if r['changed'] else '未审阅')
        details=esc(v['reason']) if v else ''
        if v:details+='<div class="sources">'+''.join(f'<a href="{esc(url)}" target="_blank" rel="noopener">{esc(title)}</a>' for title,url in v['sources'])+'</div>'
        attrs=f'data-changed="{int(r["changed"])}" data-reviewed="{int(bool(v))}"'
        lines.append(f'<tr {attrs}><td>{r["sample_id"]}</td><td>{name}<small>{esc(cid)}<br>姓名相似度 {r["features"].get("name_jaro")}</small></td><td>{product_cell(a)}</td><td>{product_cell(b)}</td><td>{labels[r["old_effective_decision"]]}</td><td>{labels[r["new_decision"]]}</td><td><strong>{note}</strong><div>{details}</div></td></tr>')
    page='''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>人物配对规则回放 · 1000对</title>
<style>body{font:15px/1.6 system-ui,"Microsoft YaHei",sans-serif;color:#172b4d;margin:28px;background:#f7f9fc}h1{font-size:24px;margin:0 0 12px}p{max-width:1100px;margin:8px 0}nav{display:flex;gap:12px;margin:18px 0;flex-wrap:wrap}select,input{font:inherit;padding:8px;border:1px solid #bcc7d6;border-radius:4px;background:white}input{width:330px}table{border-collapse:collapse;width:100%;background:white;table-layout:fixed}th,td{text-align:left;vertical-align:top;padding:12px;border-bottom:1px solid #dce3ec;overflow-wrap:anywhere}th{background:#243b53;color:white;position:sticky;top:0}th:first-child{width:65px}th:nth-child(2){width:150px}th:nth-child(5),th:nth-child(6){width:88px}th:last-child{width:31%}small{display:block;color:#63758a;font-size:12px;margin-top:5px}.sources a{display:block;font-size:13px;margin-top:7px}a{color:#155c9d}strong{font-weight:600}#count{align-self:center;color:#526579}td strong{color:#196448}</style>
<h1>人物配对规则回放 · 1000对</h1>
<p>__CHANGED__ 对由待复核变为建议合并，__UNCHANGED__ 对不变。已外部核查 __REVIEWED__ 对变化，均支持同一实体；其余 __PENDING__ 对尚未外部核查。</p>
<p>新增规则：姓名相似度 ≥ 0.97，双方角色署名唯一对应同一人物标识，无匹配警告时，不再要求属于同一建议作品。保留组织署名及簇级复核限制。</p>
<p>固定种子随机抽样，排除原人物标注表的相同配对；可能存在相同人物。这里只评价配对判定，未更新实体簇或生产库，也未对全部1000对建立真值标签。</p>
<nav><select id="mode"><option value="reviewed">已核查的变化</option><option value="changed">全部变化</option><option value="all">全部1000对</option></select><input id="search" placeholder="搜索姓名、片名、ASIN或样本ID"><span id="count"></span><a href="results.csv">下载1000对CSV</a></nav>
<table><thead><tr><th>样本ID</th><th>左右署名</th><th>左侧作品</th><th>右侧作品</th><th>原判定</th><th>新判定</th><th>审阅及证据</th></tr></thead><tbody>__ROWS__</tbody></table>
<script>const mode=document.getElementById('mode'),search=document.getElementById('search'),count=document.getElementById('count');function filter(){let n=0;for(const r of document.querySelectorAll('tbody tr')){const m=mode.value;const show=(m==='all'||m==='changed'&&r.dataset.changed==='1'||m==='reviewed'&&r.dataset.reviewed==='1')&&r.textContent.toLowerCase().includes(search.value.trim().toLowerCase());r.hidden=!show;if(show)n++;}count.textContent='显示 '+n+' 对';}mode.addEventListener('change',filter);search.addEventListener('input',filter);filter();</script></html>'''
    replacements={'__CHANGED__':str(summary['changed']),'__UNCHANGED__':str(summary['unchanged']),'__REVIEWED__':str(len(reviews)),'__PENDING__':str(summary['changed']-len(reviews)),'__ROWS__':''.join(lines)}
    for k,v in replacements.items():page=page.replace(k,v)
    (OUT/'demo.html').write_text(page,encoding='utf-8')
    with (OUT/'changed_review.csv').open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.writer(f);w.writerow(['样本ID','姓名','左作品','右作品','原判定','新判定','人工审阅标签','理由','证据链接'])
        for r in rows:
            if not r['changed']:continue
            v=reviews.get(r['sample_id'],{});w.writerow([r['sample_id'],r['left']['credit']['name'],r['left']['product']['title'],r['right']['product']['title'],labels[r['old_effective_decision']],labels[r['new_decision']],v.get('label',''),v.get('reason',''),'\n'.join(url for title,url in v.get('sources',[]))])


def main():
    OUT.mkdir(exist_ok=True)
    start = time.perf_counter()
    frozen = OUT / 'sample.jsonl'
    if not frozen.exists():
        path = TASK / 'output/entity_merge_full/integration.sqlite'
        c = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=5)
        c.row_factory = sqlite3.Row
        assert all(r['finalized'] for r in c.execute('SELECT * FROM phase'))
        metrics = {(r['scope'], r['key']): r['n'] for r in c.execute('SELECT * FROM progress_metric')}
        movie_n = sum(n for (s, k), n in metrics.items() if s == 'decision:movie')
        total = c.execute('SELECT max(rowid) FROM decision').fetchone()[0]
        person_n = sum(n for (s, k), n in metrics.items() if s == 'decision:person')
        assert movie_n + person_n == total
        # Exclusion is fixed before examining replay outcomes; no label-driven sampling.
        previous = [json.loads(line) for line in (TASK / 'output/annotation_20261103/samples.jsonl').open(encoding='utf-8')]
        blocked = {tuple(sorted((r['left_id'], r['right_id']))) for r in previous if r['kind'] == 'person'}
        rng, chosen, seen, cache = random.Random(SEED), [], set(), {}
        while len(chosen) < 1000:
            rid = rng.randrange(movie_n + 1, total + 1)
            if rid in seen:
                continue
            seen.add(rid)
            r = c.execute('SELECT rowid rid,* FROM decision WHERE rowid=?', (rid,)).fetchone()
            assert r['kind'] == 'person'
            if tuple(sorted((r['left_id'], r['right_id']))) in blocked:
                continue
            chosen.append(dict(sample_id='R' + f'{len(chosen)+1:04d}', source_rowid=rid,
                left_id=r['left_id'], right_id=r['right_id'], old_raw_decision=r['decision'],
                old_cluster_decision=r['cluster_decision'], old_cluster_reason=r['cluster_reason'],
                old_effective_decision=r['cluster_decision'] or r['decision'], old_reason=r['reason'],
                original_batch=r['batch_no'], features=json.loads(r['features']),
                left=side(c, r['left_id'], cache), right=side(c, r['right_id'], cache)))
        run_id = c.execute('SELECT run_id FROM run').fetchone()[0]
        c.close()
        frozen.write_text(''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in chosen), encoding='utf-8')
        dump(OUT/'manifest.json', dict(seed=SEED, method='uniform rowid rejection sample of existing person decisions',
            size=1000, population=person_n, excluded_previous_exact_pairs=len(blocked),
            exclusion_limit='Only previous exact pairs excluded; identities may overlap.',
            source_run_id=run_id, source_database=str(path.resolve()), production_access='SQLite mode=ro',
            sample_sha256=hashlib.sha256(frozen.read_bytes()).hexdigest()))
    manifest = json.loads((OUT/'manifest.json').read_text(encoding='utf-8'))
    assert hashlib.sha256(frozen.read_bytes()).hexdigest() == manifest['sample_sha256']
    rows = [json.loads(line) for line in frozen.open(encoding='utf-8')]
    previous_summary = json.loads((OUT/'summary.json').read_text(encoding='utf-8')) if (OUT/'summary.json').exists() else {}
    rule_start = time.perf_counter()
    changes = []
    for r in rows:
        r['new_decision'], r['new_reason'] = decide(r)
        r['changed'] = r['new_decision'] != r['old_effective_decision']
        if r['changed']:
            changes.append(r)
    rule_seconds = time.perf_counter() - rule_start
    (OUT/'results.jsonl').write_text(''.join(json.dumps(r, ensure_ascii=False)+'\n' for r in rows), encoding='utf-8')
    dump(OUT/'changed.json', changes)
    summary = dict(rule=RULE, sampled=1000, changed=len(changes), unchanged=1000-len(changes),
        old_counts=dict(collections.Counter(r['old_effective_decision'] for r in rows)),
        new_counts=dict(collections.Counter(r['new_decision'] for r in rows)),
        elapsed_seconds=round(time.perf_counter()-start,3), production_modified=False,
        first_run_elapsed_seconds=previous_summary.get('first_run_elapsed_seconds', previous_summary.get('elapsed_seconds', round(time.perf_counter()-start,3))),
        rule_only_seconds=round(rule_seconds,6),
        scope='Pair-level offline replay only; clusters and production entity relationships are not materialized.')
    dump(OUT/'summary.json', summary)
    report(rows, summary)
    with (OUT/'results.csv').open('w', encoding='utf-8-sig', newline='') as f:
        w=csv.writer(f);w.writerow(['样本ID','原判定','新判定','左姓名','右姓名','左作品','右作品','左ASIN','右ASIN','左人物标识','右人物标识','新规则理由'])
        for r in rows:
            a,b=r['left'],r['right'];w.writerow([r['sample_id'],r['old_effective_decision'],r['new_decision'],a['credit']['name'],b['credit']['name'],a['product']['title'],b['product']['title'],a['credit']['asin'],b['credit']['asin'],';'.join(a['name_ids']),';'.join(b['name_ids']),r['new_reason']])
    print(json.dumps(summary,ensure_ascii=False))
    for r in changes:
        a,b=r['left'],r['right']
        print(json.dumps(dict(id=r['sample_id'],names=[a['credit']['name'],b['credit']['name']],works=[a['product']['title'],b['product']['title']],years=[a['product']['year'],b['product']['year']],nconst=a['name_ids'],status=[a['product']['enrichment_status'],b['product']['enrichment_status']],field_sources=[a['product']['field_lineage']['actors' if a['credit']['role']=='actor' else 'directors']['selected_source'],b['product']['field_lineage']['actors' if b['credit']['role']=='actor' else 'directors']['selected_source']]),ensure_ascii=False))


if __name__=='__main__':
    main()
