"""Local, read-only recordlinkage demo. All decisions are provisional suggestions."""
from __future__ import annotations

import csv
import hashlib
import importlib.metadata
import json
from pathlib import Path
import re
import sys
import time
import unicodedata
from collections import Counter

import numpy as np
import pandas as pd
import recordlinkage as rl

TASK = Path(__file__).resolve().parents[1]
OUT = TASK / 'output/recordlinkage_demo20261101'
PRIMARY = TASK / 'output/merge_preview1000_20261101/products.json'
sys.path.append(str(TASK / 'imdb_enrichment/vendor'))
from nameparser import HumanName


def key(value):
    value = unicodedata.normalize('NFKC', str(value or '')).casefold()
    return re.sub(r'\s+', ' ', value).strip()


def title_key(value):
    value = key(value)
    # Remove explicit carrier descriptions only; keep cut names, numbers, and subtitles.
    value = re.sub(r'\[\s*(?:vhs|dvd|blu[ -]?ray)\s*\]', ' ', value)
    value = re.sub(r'\b(?:vhs|dvd|blu[ -]?ray)\s*$', ' ', value)
    value = re.sub(r'[^\w\s]', ' ', value)
    return re.sub(r'\s+', ' ', value).strip()


def overlap(left, right):
    return np.array([len(set(a) & set(b)) if a and b else np.nan
                     for a, b in zip(left, right)], dtype=float)


def numbers(value):
    return tuple(re.findall(r'\b\d+\b', value))


def scalar(value):
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (float, np.floating)):
        return round(float(value), 6) if np.isfinite(value) else None
    return value


def write_csv(path, rows):
    if not rows:
        path.write_text('decision\n', encoding='utf-8-sig')
        return
    fields = list(dict.fromkeys(k for r in rows for k in r))
    with path.open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list, tuple))
                             else v for k, v in row.items()})


def movie_demo(products, guard=None):
    records = []
    for p in products:
        if not p['title'] or p['page_status'] != 'valid_product' or p['content_class'] in {'non_movie', 'not_applicable'}:
            continue
        directors = tuple(sorted({key(n) for n in p['directors']}))
        records.append(dict(id=p['asin'], title=title_key(p['title']),
                            directors=directors, actors=tuple(sorted({key(n) for n in p['actors']})),
                            director_block=directors[0] if directors else None,
                            runtime=p['runtime'] if p['runtime'] is not None else np.nan,
                            year=p['year'] if p['year'] is not None else np.nan))
    df = pd.DataFrame(records).set_index('id')
    start = time.perf_counter()
    indexer = rl.Index()
    indexer.sortedneighbourhood('title', window=5)
    indexer.block('director_block')
    pairs = indexer.index(df)
    indexed = time.perf_counter() - start
    compare = rl.Compare(n_jobs=1)
    compare.string('title', 'title', method='jarowinkler', missing_value=np.nan, label='title_jaro')
    compare.string('title', 'title', method='levenshtein', missing_value=np.nan, label='title_edit')
    compare.compare_vectorized(overlap, 'directors', 'directors', label='director_shared')
    compare.compare_vectorized(overlap, 'actors', 'actors', label='actor_shared')
    compare.numeric('runtime', 'runtime', method='linear', offset=5, scale=30,
                    missing_value=np.nan, label='runtime_similarity')
    compare.numeric('year', 'year', method='linear', offset=0, scale=2,
                    missing_value=np.nan, label='year_similarity')
    start = time.perf_counter()
    features = compare.compute(pairs, df)
    compared = time.perf_counter() - start
    source = {p['asin']: p for p in products}
    rows = []
    suggested_edges = []
    for (left, right), fs in features.iterrows():
        a, b = source[left], source[right]
        f = {k: scalar(v) for k, v in fs.items()}
        na, nb = numbers(df.loc[left, 'title']), numbers(df.loc[right, 'title'])
        special_type = a['content_class'] in {'series', 'collection', 'concert_or_other'} or b['content_class'] in {'series', 'collection', 'concert_or_other'}
        numeric_conflict = na != nb and bool(na or nb)
        runtime_conflict = a['runtime'] is not None and b['runtime'] is not None and abs(a['runtime'] - b['runtime']) > max(15, .15 * min(a['runtime'], b['runtime']))
        title_high = f['title_jaro'] >= .94 and f['title_edit'] >= .78
        supporting = (f['director_shared'] or 0) >= 1 and ((f['actor_shared'] or 0) >= 1 or (f['runtime_similarity'] or 0) >= .9)
        if special_type:
            decision, reason = 'review', '特殊作品形态单独复核，不作为普通电影直接合并'
        elif numeric_conflict:
            decision, reason = 'do_not_merge', '标题数字不同，可能为续集或不同作品，当前不建议合并'
        elif runtime_conflict:
            decision, reason = 'review', '片长差异较大，先核实作品与版本'
        elif title_high and supporting:
            decision, reason = 'suggest_merge', '标题接近、导演相同，且有演员或片长支持'
        elif f['title_jaro'] >= .88:
            decision, reason = 'review', '标题接近，但独立身份依据不足或未达演示阈值'
        else:
            decision, reason = 'do_not_merge', '标题依据不足，不因导演相同而合并作品'
        if guard is not None:
            decision, reason = guard(a, b, f, decision, reason)
        if decision == 'suggest_merge':
            suggested_edges.append((left, right))
        rows.append(dict(left_id=left, right_id=right, left_title=a['raw_title'], right_title=b['raw_title'],
                         cohort='primary' if a['cohort'] == b['cohort'] == 'primary' else 'supplement',
                         decision=decision, reason=reason, **f,
                         left_directors=a['directors'], right_directors=b['directors'],
                         left_actors=a['actors'], right_actors=b['actors'],
                         left_runtime=a['runtime'], right_runtime=b['runtime'],
                         left_year=a['year'], right_year=b['year'],
                         left_evidence=a['evidence_id'], right_evidence=b['evidence_id']))
    # Cluster suggestions must be pairwise consistent: no silent transitive closure.
    graph = {p['asin']: set() for p in products}
    for a, b in suggested_edges:
        graph[a].add(b)
        graph[b].add(a)
    group = {}
    seen = set()
    conflict_clusters = 0
    for node in graph:
        if node in seen:
            continue
        members, todo = set(), [node]
        while todo:
            cur = todo.pop()
            if cur in members:
                continue
            members.add(cur)
            todo.extend(graph[cur] - members)
        seen |= members
        consistent = all(len(graph[x] & members) == len(members) - 1 for x in members)
        if len(members) > 1 and not consistent:
            conflict_clusters += 1
            for row in rows:
                if row['left_id'] in members and row['right_id'] in members and row['decision'] == 'suggest_merge':
                    row.update(decision='review', reason='簇中存在未经独立支持的传递连接，整体转复核')
        for x in members:
            group[x] = min(members) if consistent else x
    stats = dict(records=len(df), candidate_pairs=len(pairs), all_possible_pairs=len(df)*(len(df)-1)//2,
                 indexing_seconds=indexed, comparison_seconds=compared,
                 decisions=dict(Counter(r['decision'] for r in rows)),
                 primary_decisions=dict(Counter(r['decision'] for r in rows if r['cohort'] == 'primary')),
                 supplement_decisions=dict(Counter(r['decision'] for r in rows if r['cohort'] == 'supplement')),
                 conflict_clusters=conflict_clusters)
    return rows, stats, group


def person_demo(products, movie_groups, guard=None):
    records, source = [], {}
    for p in products:
        for role, field in [('director', 'directors'), ('actor', 'actors')]:
            for name in p[field]:
                n = HumanName(name)
                rid = p['asin'] + '|' + role + '|' + key(name)
                if rid in source:
                    continue
                source[rid] = (p, name, role)
                records.append(dict(id=rid, name=key(name), given=key(n.first) or None,
                                    family=key(n.last) or None, role=role, asin=p['asin'],
                                    proposed_work=movie_groups.get(p['asin'], p['asin'])))
    df = pd.DataFrame(records).set_index('id')
    start = time.perf_counter()
    indexer = rl.Index()
    indexer.block('family')
    indexer.sortedneighbourhood('name', window=3)
    pairs = indexer.index(df)
    indexed = time.perf_counter() - start
    compare = rl.Compare(n_jobs=1)
    compare.string('name', 'name', method='jarowinkler', missing_value=np.nan, label='name_jaro')
    compare.string('given', 'given', method='jarowinkler', missing_value=np.nan, label='given_similarity')
    compare.exact('family', 'family', missing_value=np.nan, label='family_equal')
    compare.exact('role', 'role', label='role_equal')
    compare.exact('asin', 'asin', label='same_product')
    compare.exact('proposed_work', 'proposed_work', label='same_proposed_work')
    start = time.perf_counter()
    features = compare.compute(pairs, df)
    compared = time.perf_counter() - start
    rows = []
    for (left, right), fs in features.iterrows():
        a, an, ar = source[left]
        b, bn, br = source[right]
        f = {k: scalar(v) for k, v in fs.items()}
        if f['name_jaro'] < .85 and not f['same_product']:
            continue
        if f['family_equal'] == 0:
            decision, reason = 'do_not_merge', '姓氏不同，不因名字接近直接合并'
        elif f['name_jaro'] >= .97 and f['same_proposed_work']:
            decision = 'suggest_merge'
            reason = '姓名吻合且属于同商品或同一建议作品；跨商品决定依赖电影建议，尚待核实'
        else:
            decision, reason = 'review', '仅同名或近似名，作品/身份上下文不足'
        if guard is not None:
            decision, reason = guard(a, b, an, bn, f, decision, reason)
        rows.append(dict(left_id=left, right_id=right, left_title=an, right_title=bn,
                         cohort='primary' if a['cohort'] == b['cohort'] == 'primary' else 'supplement',
                         decision=decision, reason=reason, **f,
                         left_work=a['raw_title'], right_work=b['raw_title'],
                         left_asin=a['asin'], right_asin=b['asin'], left_role=ar, right_role=br,
                         left_evidence=a['evidence_id'], right_evidence=b['evidence_id']))
    stats = dict(credit_records=len(df), candidate_pairs=len(pairs), displayed_pairs=len(rows),
                 indexing_seconds=indexed, comparison_seconds=compared,
                 decisions=dict(Counter(r['decision'] for r in rows)),
                 primary_decisions=dict(Counter(r['decision'] for r in rows if r['cohort'] == 'primary')),
                 supplement_decisions=dict(Counter(r['decision'] for r in rows if r['cohort'] == 'supplement')))
    return rows, stats


def main():
    start = time.perf_counter()
    products = json.loads(PRIMARY.read_text(encoding='utf-8'))
    assert len(products) == 1000
    for p in products:
        p['cohort'] = 'primary'
    companions = json.loads((OUT/'companions.json').read_text(encoding='utf-8'))
    for p in companions:
        p['cohort'] = 'supplement'
    products += companions
    assert len({p['asin'] for p in products}) == len(products)
    movies, movie_stats, groups = movie_demo(products)
    people, person_stats = person_demo(products, groups)
    version_names = ['recordlinkage', 'pandas', 'numpy', 'scipy', 'scikit-learn', 'jellyfish']
    summary = dict(libraries={n: importlib.metadata.version(n) for n in version_names},
                   primary_products=1000, supplementary_products=len(companions),
                   original_fields_only=True, imdb_id_used_as_feature=False,
                   models_trained=False, production_entities_merged=0,
                   primary_snapshot_sha256=hashlib.sha256(PRIMARY.read_bytes()).hexdigest(),
                   movies=movie_stats, persons=person_stats,
                   analysis_seconds=time.perf_counter()-start,
                   caveat='Untrained demonstration thresholds; suggestions are not verified identity decisions or accuracy estimates.')
    def order(r):
        return ({'suggest_merge':0, 'review':1, 'do_not_merge':2}[r['decision']],
                -(r.get('title_jaro') or r.get('name_jaro') or 0), r['left_id'], r['right_id'])
    movies.sort(key=order)
    people.sort(key=order)
    write_csv(OUT/'movie_comparisons.csv', movies)
    write_csv(OUT/'person_comparisons.csv', people)
    (OUT/'summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
    # Keep only useful movie candidates in the viewer; full comparison vectors are in CSV.
    visible_movies = [r for r in movies if r['title_jaro'] >= .85 or r['decision']=='suggest_merge']
    payload = dict(summary=summary, movies=visible_movies, people=people)
    template = (TASK/'tools/recordlinkage_demo_view.html').read_text(encoding='utf-8')
    safe_json = json.dumps(payload, ensure_ascii=False, allow_nan=False).replace('<', '\\u003c')
    (OUT/'demo.html').write_text(template.replace('__DEMO_DATA__', safe_json), encoding='utf-8')
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print('MOVIE SUGGESTIONS', json.dumps([r for r in movies if r['decision']=='suggest_merge'][:10], ensure_ascii=False))
    print('Output:', OUT/'demo.html')


if __name__ == '__main__':
    if '--historical-preview' not in sys.argv[1:]:
        raise SystemExit('Historical original-fields demo retired from the integration workflow. '
                         'Complete enrichment and use enriched integration input. '
                         'Use --historical-preview only to explicitly reproduce the archived demo.')
    main()
