"""Run the explicitly requested 1000-product enriched-input demo, not production integration."""
import collections
import hashlib
import importlib.metadata
import json
from pathlib import Path
import re
import time

import recordlinkage_demo as base

TASK = Path(__file__).resolve().parents[1]
OUT = TASK / 'output/recordlinkage_enriched1000_20261101'
RULE_VERSION = 'enriched-demo-v3-title-unique-eligible'


def movie_guard(a, b, features, decision, reason):
    if decision == 'suggest_merge':
        if a['identity_flags'] or b['identity_flags']:
            return 'review', '存在分集、卷号或特殊包装线索，先核实身份层级；不直接作为普通电影合并'
        if a['year'] is not None and b['year'] is not None and abs(a['year']-b['year']) > 1:
            return 'review', '补全后的作品年份存在冲突，先核实是否翻拍或错误匹配'
        if a['enrichment_status'] == 'matched_title_unique' or b['enrichment_status'] == 'matched_title_unique':
            return decision, reason + '；含标题唯一匹配的补充值，按同一多字段规则给出建议，尚未人工核实'
        return decision, reason + '；已使用补充值，建议继承上游匹配的不确定性'
    return decision, reason


def person_guard(a, b, left_name, right_name, features, decision, reason):
    if re.search(r'\b(multimedia|productions?|studios?|entertainment|company|various|unknown|cartoon)\b',
                 left_name+' '+right_name, re.I):
        return 'review', '含疑似组织、团体或占位署名，先核实主体类型'
    if decision == 'suggest_merge':
        if a['asin'] == b['asin']:
            return decision, '同一商品内的职业角色署名对应；角色分别保留，不表示作品合并'
        if a['enrichment_status'] == 'matched_title_unique' or b['enrichment_status'] == 'matched_title_unique':
            return decision, '跨商品人物署名对应；含标题唯一匹配的补充来源，依赖电影建议，尚未人工核实'
        return decision, '跨商品人物署名对应；依赖电影建议和补全来源，尚待独立核实'
    return decision, reason


def source_text(p):
    labels = {'amazon_existing':'Amazon原值','imdb_rule_match':'IMDb补充','missing':'缺失'}
    fields = [('directors','导演'),('actors','演员'),('runtime_minutes','片长'),('work_release_year','年份')]
    result = []
    model_keys = {'directors':'directors','actors':'actors','runtime_minutes':'runtime','work_release_year':'year'}
    for field, label in fields:
        source = labels.get(p['field_lineage'][field]['selected_source'],'其他')
        if not p[model_keys[field]]:
            source = '缺失或未可靠解析'
        result.append(label+'：'+source)
    return '；'.join(result)


def attach_context(rows, products):
    for row in rows:
        for side in ('left','right'):
            asin = row.get(side+'_asin', row[side+'_id'])
            p = products[asin]
            row[side+'_sources'] = source_text(p)
            row[side+'_match_status'] = '有线索匹配' if p['enrichment_status']=='matched_supporting_evidence' else '标题唯一匹配'
            row[side+'_identity_flags'] = p['identity_flags']
            row[side+'_new_fields'] = p['newly_filled_fields']
        a = products[row.get('left_asin', row['left_id'])]
        b = products[row.get('right_asin', row['right_id'])]
        row['cohort'] = 'supporting' if a['enrichment_status']==b['enrichment_status']=='matched_supporting_evidence' else 'title_unique'


def visible(rows, feature):
    selected = []
    for decision in ('suggest_merge','review','do_not_merge'):
        candidates = [r for r in rows if r['decision']==decision and
                      (r.get(feature,0)>=.85 or r['decision']=='suggest_merge')]
        selected.extend(candidates[:100])
    return selected


def main():
    started = time.perf_counter()
    manifest = json.loads((OUT/'manifest.json').read_text(encoding='utf-8'))
    raw = (OUT/'products.json').read_bytes()
    assert hashlib.sha256(raw).hexdigest() == manifest['products_sha256']
    products = json.loads(raw)
    assert len(products)==len({p['asin'] for p in products})==1000
    assert all(p['newly_filled_fields'] for p in products)
    movies, movie_stats, groups = base.movie_demo(products, guard=movie_guard)
    people, person_stats = base.person_demo(products, groups, guard=person_guard)
    by_asin = {p['asin']:p for p in products}
    attach_context(movies, by_asin)
    attach_context(people, by_asin)
    def order(row):
        return ({'suggest_merge':0,'review':1,'do_not_merge':2}[row['decision']],
                -(row.get('title_jaro') or row.get('name_jaro') or 0),row['left_id'],row['right_id'])
    movies.sort(key=order);people.sort(key=order)
    summary = dict(libraries={name:importlib.metadata.version(name) for name in
                   ['recordlinkage','pandas','numpy','scipy','scikit-learn','jellyfish']},
                   rule_version=RULE_VERSION, title_unique_merge_eligible=True,
                   primary_products=1000, supplementary_products=0, actually_enriched_products=1000,
                   original_fields_only=False, imdb_values_consumed=True, imdb_id_used_as_feature=False,
                   local_demo_authorized_before_full_completion=True, production_entities_merged=0,
                   models_trained=False, products_sha256=manifest['products_sha256'],
                   sample_statuses=manifest['status_counts'], field_coverage=manifest['coverage'],
                   field_source_counts=manifest['field_source_counts'], movies=movie_stats, persons=person_stats,
                   person_same_product_suggestions=sum(r['decision']=='suggest_merge' and r['same_product']==1 for r in people),
                   person_cross_product_suggestions=sum(r['decision']=='suggest_merge' and r['same_product']!=1 for r in people),
                   analysis_seconds=time.perf_counter()-started,
                   caveat='Algorithmic demo suggestions, not human labels or calibrated accuracy. Enrichment uncertainty is inherited.')
    base.write_csv(OUT/'movie_comparisons.csv', movies)
    base.write_csv(OUT/'person_comparisons.csv', people)
    (OUT/'summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    payload = dict(summary=summary,movies=visible(movies,'title_jaro'),people=visible(people,'name_jaro'))
    template=(TASK/'tools/recordlinkage_demo_view.html').read_text(encoding='utf-8')
    template=template.replace('<title>Recordlinkage 合并演示</title>','<title>补全后1000条 Recordlinkage 演示</title>')
    template=template.replace('从“名字相似”到“多字段证据”','补全后的电影与人物合并预览')
    template=re.sub(r'<p class="intro"><strong>历史演示：.*?</strong></p>','',template)
    template=re.sub(r'<p class="intro">固定 1,000 条真实产品，另列 8 条.*?</p>',
        '<p class="intro">固定 1,000 条均已实际补入信息，全部接入补充值和来源；没有额外商品。标题唯一匹配按相同的多字段规则参与合并，保留来源标记；分集、卷号和年份冲突仍单独复核。结果由 recordlinkage 特征与演示规则自动产生，尚未经独立人工评价。</p>',template)
    template=template.replace('<option value="primary">只看原始千条</option><option value="supplement">涉及补充案例</option>',
        '<option value="supporting">双方有线索匹配</option><option value="title_unique">含标题唯一匹配</option>')
    template=template.replace('const suggestions=data.filter(r=>r.decision===\'suggest_merge\').length;',
        "const suggestions=stats.decisions.suggest_merge||0;")
    template=template.replace('建议配对（含补充案例）','建议配对（完整结果）')
    template=template.replace('真实千条与补充案例可分别筛选','全部1,000条均实际补入信息；每类判定最多展示100对，完整结果见CSV')
    template=template.replace("r.cohort==='primary'?'原始千条':'涉及补充案例'",
        "r.cohort==='supporting'?'双方有线索匹配':'含标题唯一匹配'")
    template=template.replace('证据 ID：${esc(r[prefix+\'_evidence\'])}</p>',
        '证据 ID：${esc(r[prefix+\'_evidence\'])}<br>补全状态：${esc(r[prefix+\'_match_status\'])}<br>字段来源：${esc(r[prefix+\'_sources\'])}<br>身份标记：${esc(r[prefix+\'_identity_flags\'].join(\'、\')||\'无显式标记\')}</p>')
    template=re.sub(r'<p class="foot">“建议合并”.*?</p>',
        '<p class="foot">建议由未校准演示规则自动生成，保留补全映射的不确定性。共享的 IMDb 派生字段不等于多份独立证据。人物同商品署名对应与跨商品人物对应分别说明；都不直接改写正式实体。每种判定最多展示100对，全部比较保存在CSV。</p>',template)
    template=template.replace('原始字段 → 候选索引','补全后字段及来源 → 候选索引')
    assert '历史演示：' not in template and '另列 8 条' not in template
    assert '字段来源：' in template
    safe_json=json.dumps(payload,ensure_ascii=False,allow_nan=False).replace('<',chr(92)+'u003c')
    (OUT/'demo.html').write_text(template.replace('__DEMO_DATA__',safe_json),encoding='utf-8')
    print(json.dumps(summary,ensure_ascii=False,indent=2))
    print('MOVIE SUGGESTIONS',json.dumps([r for r in movies if r['decision']=='suggest_merge'][:5],ensure_ascii=False))
    print('OUTPUT',OUT/'demo.html')


if __name__=='__main__':
    main()
