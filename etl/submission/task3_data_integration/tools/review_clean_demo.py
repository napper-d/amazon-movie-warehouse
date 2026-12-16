"""Frozen 1000-real-review demo. Only --prepare reads PostgreSQL; never writes upstream.

Default execution reproduces the SQLite/JSON/HTML report entirely offline.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import datetime as dt
from decimal import Decimal
import hashlib
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import sqlite3
import sys

TASK = Path(__file__).resolve().parents[1]
ROOT = TASK.parent
OUT = TASK / 'output/review_clean1000_20261102'
UPSTREAM = TASK / 'output/entity_merge_verification/kitchen_collections_v2/integration.sqlite'
RULE = 'review-clean-demo-v2-global-text-identity'
LABELS = {'exact': '原文重复', 'normalized': '清洗后重复'}


def dump(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


class TextOnly(HTMLParser):
    """Decode entities once; preserve text and paragraph boundaries, never run HTML."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)

    def handle_starttag(self, tag, attrs):
        if tag in ('br', 'p', 'div', 'li', 'blockquote', 'hr', 'tr', 'h1', 'h2', 'h3'):
            self.parts.append('\n')
        elif tag in ('td', 'th'):
            self.parts.append(' ')

    def handle_endtag(self, tag):
        if tag in ('p', 'div', 'li', 'blockquote', 'tr', 'h1', 'h2', 'h3'):
            self.parts.append('\n')


def clean(value):
    if value is None:
        return None
    parser = TextOnly()
    parser.feed(value)
    parser.close()
    text = ''.join(parser.parts).replace('\r\n', '\n').replace('\r', '\n')
    text = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]', '', text)
    text = re.sub(r'[^\S\n]+', ' ', text)
    text = re.sub(r' *\n *', '\n', text)
    return re.sub(r'\n{3,}', '\n\n', text).strip()


def issues(r):
    found = []
    if not r.get('reviewer_id') or r['reviewer_id'].strip().lower() in ('unknown', 'anonymous'):
        found.append('invalid_reviewer')
    if r.get('review_score') is None or not 1 <= Decimal(str(r['review_score'])) <= 5:
        found.append('invalid_score')
    epoch = r.get('review_time_epoch')
    if not isinstance(epoch, int) or not 0 < epoch <= 1793635200:
        found.append('invalid_time')
    n, d = r.get('helpfulness_numerator'), r.get('helpfulness_denominator')
    if n is None or d is None or n < 0 or d < 0 or n > d:
        found.append('invalid_helpfulness')
    if not clean(r.get('review_text')):
        found.append('empty_text')
    if '\ufffd' in (r.get('review_summary') or '') + (r.get('review_text') or ''):
        found.append('replacement_character')
    return found


def identity(r):
    # Malformed identity/text cannot establish an automatic duplicate relationship.
    if set(issues(r)) & {'invalid_reviewer', 'invalid_score', 'invalid_time', 'empty_text', 'replacement_character'}:
        return None
    return r['reviewer_id'], r['review_time_epoch'], r['review_score']


def classify(a, b):
    """One text is one review, wherever Amazon displays it.

    Product identity is deliberately absent: deciding "is this the same review"
    must not depend on deciding "is this the same movie".
    """
    if identity(a) is None or identity(a) != identity(b):
        return None
    if (a['review_summary'], a['review_text']) == (b['review_summary'], b['review_text']):
        return 'exact'
    if (clean(a['review_summary']), clean(a['review_text'])) == (clean(b['review_summary']), clean(b['review_text'])):
        return 'normalized'
    return None


def key_value(kind, raw, clean_texts):
    """Global dedup key: identity plus the raw or the cleaned text.

    No product, movie or edition scope is applied. ``kind`` selects raw (E) or
    cleaned (N) text; both are global, so N is a coarsening of E.
    """
    texts = clean_texts if kind == 'N' else [raw['review_summary'], raw['review_text']]
    return [list(identity(raw)), texts]


def pairs(rows):
    blocks = defaultdict(list)
    for r in rows:
        if identity(r) is not None:
            blocks[identity(r)].append(r)
    for block in blocks.values():
        for i, a in enumerate(block):
            for b in block[i + 1:]:
                case = classify(a, b)
                if case:
                    yield a, b, case


def prepare():
    if (OUT / 'manifest.json').exists():
        raise RuntimeError('Frozen input exists; use default offline rerun, not --prepare')
    OUT.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(UPSTREAM.resolve().as_uri() + '?mode=ro', uri=True)
    with c:
        phases = c.execute('SELECT name,last_batch,total_batches,finalized FROM phase').fetchall()
        if len(phases) != 3 or any(not p[3] or p[1] != p[2] for p in phases):
            raise RuntimeError('Upstream phases are incomplete')
        run_id = c.execute('SELECT run_id FROM run').fetchone()[0]
        products = {}
        for asin, payload, movie_id, status in c.execute('''SELECT p.asin,p.payload,a.movie_id,pm.status
            FROM product p LEFT JOIN review_movie_attribution a ON a.asin=p.asin
            LEFT JOIN product_movie pm ON pm.asin=a.asin AND pm.movie_id=a.movie_id ORDER BY p.asin'''):
            p = json.loads(payload)
            products[asin] = dict(asin=asin, title=p['title'], movie_id=movie_id,
                mapping_status=status, enrichment_status=p['enrichment_status'],
                identity_flags=p.get('identity_flags', []), evidence_id=p.get('evidence_id'),
                cross_eligible=bool(movie_id and status == 'rule_assigned'
                    and p['enrichment_status'] == 'matched_supporting_evidence' and not p.get('identity_flags')),
                upstream_human_verified=False)
    c.close()
    sys.path.insert(0, str(ROOT / 'task2_page_collection/scrapy/amazon_pages'))
    from amazon_pages import settings
    from amazon_pages.utils.db import build_dsn
    import psycopg
    from psycopg.rows import dict_row
    # Indexed per-product bounded lookup. This intentionally over-represents early records.
    query = '''SELECT r.* FROM unnest(%s::text[]) wanted(asin) CROSS JOIN LATERAL (
        SELECT source_row_num,product_id,reviewer_id,profile_name,helpfulness_raw,
               helpfulness_numerator,helpfulness_denominator,review_score,review_time_epoch,
               review_summary,review_text,record_status,error_message,source_file
        FROM staging.review_raw WHERE product_id=wanted.asin ORDER BY source_row_num LIMIT 100
    ) r ORDER BY r.source_row_num'''
    with psycopg.connect(build_dsn(vars(settings)), connect_timeout=5, row_factory=dict_row,
            options='-c default_transaction_read_only=on -c statement_timeout=90000',
            application_name='review_clean_demo_readonly') as pg:
        pool = pg.execute(query, (list(products),)).fetchall()
    for r in pool:
        r['review_score'] = str(r['review_score']) if r['review_score'] is not None else None
    print('candidate_pool', len(pool), flush=True)
    selected = {}
    counts = Counter()
    # Cover scarce real cases first, then cross editions; bound duplicate-rich quota.
    examples = list(pairs(pool))
    for case in LABELS:
        for a, b, found in examples:
            if found != case or counts[case] >= 60:
                continue
            new = {r['source_row_num']: r for r in (a, b) if r['source_row_num'] not in selected}
            if len(selected) + len(new) <= 400:
                selected.update(new)
                counts[case] += 1
    # Include changed text and quality examples, then spread remaining rows over products.
    changed = [r for r in pool if clean(r['review_text']) != r['review_text'] or clean(r['review_summary']) != r['review_summary']]
    anomalous = [r for r in pool if issues(r)]
    for subset in (changed[:80], anomalous[:40]):
        selected.update({r['source_row_num']: r for r in subset})
    by_asin = defaultdict(list)
    for r in pool:
        by_asin[r['product_id']].append(r)
    for depth in range(100):
        for asin in sorted(by_asin):
            if len(selected) == 1000:
                break
            rows = by_asin[asin]
            if depth < len(rows):
                r = rows[depth]
                selected[r['source_row_num']] = r
        if len(selected) == 1000:
            break
    if len(selected) != 1000:
        raise RuntimeError('Insufficient real records')
    rows = sorted(selected.values(), key=lambda r: r['source_row_num'])
    manifest = dict(rule=RULE, upstream_path=str(UPSTREAM.relative_to(ROOT)), upstream_run_id=run_id,
        upstream_phases=phases, selected_at=dt.datetime.now(dt.timezone.utc).isoformat(),
        source='PostgreSQL staging.review_raw; existing fully completed 1000-product pilot',
        source_record_identity=['source_file', 'source_row_num'], candidate_pool_size=len(pool),
        pool_products=len(products), pool_duplicate_pairs=dict(Counter(case for _, _, case in examples)),
        sample_method='Up to 100 earliest rows/product; prioritize up to 60 pairs/case, 80 cleaning and 40 quality examples; fill round robin by ASIN',
        representative_of_population=False, production_writes=0, rows=1000,
        input_sha256=digest(rows), products_sha256=digest(products))
    dump(OUT / 'input_reviews.json', rows)
    dump(OUT / 'input_products.json', products)
    dump(OUT / 'manifest.json', manifest)
    print(json.dumps(manifest, ensure_ascii=True), flush=True)


def build(rows, products):
    parent = {r['source_row_num']: r['source_row_num'] for r in rows}
    def find(n):
        while parent[n] != n:
            parent[n] = parent[parent[n]]
            n = parent[n]
        return n
    decisions = []
    for a, b, case in pairs(rows):
        left, right = a['source_row_num'], b['source_row_num']
        x, y = find(left), find(right)
        parent[max(x, y)] = min(x, y)
        decisions.append(dict(left=left, right=right, case=case, label=LABELS[case],
            helpfulness_differs=a['helpfulness_raw'] != b['helpfulness_raw'],
            profile_name_differs=a['profile_name'] != b['profile_name'],
            rule=RULE, movie_id=products[a['product_id']].get('movie_id')))
    groups = defaultdict(list)
    for r in rows:
        groups[find(r['source_row_num'])].append(r)
    for r in rows:
        r['clean_summary'], r['clean_text'] = clean(r['review_summary']), clean(r['review_text'])
        r['quality_issues'] = issues(r)
        r['changed'] = (r['clean_summary'], r['clean_text']) != (r['review_summary'], r['review_text'])
        r['logical_id'] = 'lr:' + str(find(r['source_row_num']))
    stats = dict(raw_reviews=len(rows), logical_reviews=len(groups), collapsed_rows=len(rows) - len(groups),
        duplicate_groups=sum(len(g) > 1 for g in groups.values()), duplicate_pairs=len(decisions),
        pairs_by_case={case: sum(d['case'] == case for d in decisions) for case in LABELS},
        changed_reviews=sum(r['changed'] for r in rows), quality_reviews=sum(bool(r['quality_issues']) for r in rows),
        quality_issues=dict(Counter(issue for r in rows for issue in r['quality_issues'])),
        products=len({r['product_id'] for r in rows}), approximate_matching=False,
        raw_deletions=0, helpfulness_votes_added=False)
    return rows, groups, decisions, stats


def verify_boundaries():
    def row(num, **kw):
        return dict(source_row_num=num, product_id='A', reviewer_id='USER', profile_name='Name',
            helpfulness_raw='1/2', helpfulness_numerator=1, helpfulness_denominator=2,
            review_score='5.0', review_time_epoch=1200000000, review_summary='Good', review_text='A & B', **kw)
    a = row(1)
    tests = []
    for name, updates, expected in [
        ('same_identity_same_text', {}, 'exact'),
        ('same_identity_html_variant', {'review_text': '<p>A &amp; B</p>'}, 'normalized'),
        ('different_product_same_text', {'product_id': 'B'}, 'exact'),
        ('different_product_html_variant', {'product_id': 'B', 'review_text': '<b>A &amp; B</b>'}, 'normalized'),
        ('score_conflict', {'review_score': '4.0'}, None),
        ('time_conflict', {'review_time_epoch': 1200000001}, None),
        ('reviewer_conflict', {'reviewer_id': 'OTHER'}, None),
        ('near_text_not_merged', {'review_text': 'A & B!'}, None),
        ('helpfulness_preserved', {'helpfulness_raw': '2/3', 'helpfulness_numerator': 2, 'helpfulness_denominator': 3}, 'exact'),
    ]:
        b = row(2); b.update(updates)
        result = classify(a, b)
        assert result == expected, (name, result, expected)
        tests.append(dict(test=name, passed=True))
    for text, expected in [('2 < 3 and 5 > 4', '2 < 3 and 5 > 4'), ('&amp;lt;b&amp;gt;', '&lt;b&gt;'), ('A<br>B', 'A\nB')]:
        assert clean(text) == expected, (text, clean(text))
        tests.append(dict(test='text_preserved:' + text, passed=True))
    empty_a, empty_b = row(1), row(2)
    empty_a['review_text'] = empty_b['review_text'] = ''
    assert classify(empty_a, empty_b) is None
    tests.append(dict(test='empty_text_not_merged', passed=True))
    # Product identity must not influence the decision in either direction.
    other = row(1); other['product_id'] = 'B'
    assert key_value('E', row(1), None) == key_value('E', other, None)
    tests.append(dict(test='product_absent_from_dedup_key', passed=True))
    return tests


def run():
    manifest = json.loads((OUT / 'manifest.json').read_text(encoding='utf-8'))
    rows = json.loads((OUT / 'input_reviews.json').read_text(encoding='utf-8'))
    products = json.loads((OUT / 'input_products.json').read_text(encoding='utf-8'))
    assert digest(rows) == manifest['input_sha256'] and digest(products) == manifest['products_sha256']
    assert len(rows) == len({r['source_row_num'] for r in rows}) == 1000
    rows, groups, decisions, stats = build(rows, products)
    checks = verify_boundaries()
    database = OUT / 'reviews.sqlite'
    db = sqlite3.connect(database)
    db.execute('PRAGMA foreign_keys=ON')
    # Only demo-owned result tables are replaced; frozen inputs remain untouched.
    with db:
        for name in ['review_mapping', 'duplicate_decision', 'logical_review', 'clean_review', 'demo_run']:
            db.execute('DROP TABLE IF EXISTS ' + name)
        db.executescript('''CREATE TABLE demo_run(rule TEXT PRIMARY KEY,input_sha256 TEXT,summary TEXT);
            CREATE TABLE clean_review(source_row_num INTEGER PRIMARY KEY,product_id TEXT,raw_payload TEXT NOT NULL,clean_summary TEXT,clean_text TEXT,quality_issues TEXT);
            CREATE TABLE logical_review(logical_id TEXT PRIMARY KEY,representative_row INTEGER NOT NULL REFERENCES clean_review(source_row_num),member_count INTEGER NOT NULL);
            CREATE TABLE review_mapping(source_row_num INTEGER PRIMARY KEY REFERENCES clean_review(source_row_num),logical_id TEXT NOT NULL REFERENCES logical_review(logical_id));
            CREATE TABLE duplicate_decision(left_row INTEGER REFERENCES clean_review(source_row_num),right_row INTEGER REFERENCES clean_review(source_row_num),case_name TEXT,details TEXT,PRIMARY KEY(left_row,right_row));''')
        for r in rows:
            raw = {k: v for k, v in r.items() if k not in ('clean_summary', 'clean_text', 'quality_issues', 'changed', 'logical_id')}
            db.execute('INSERT INTO clean_review VALUES (?,?,?,?,?,?)', (r['source_row_num'], r['product_id'], json.dumps(raw, ensure_ascii=False), r['clean_summary'], r['clean_text'], json.dumps(r['quality_issues'])))
        for representative, members in groups.items():
            logical_id = 'lr:' + str(representative)
            db.execute('INSERT INTO logical_review VALUES (?,?,?)', (logical_id, representative, len(members)))
            db.executemany('INSERT INTO review_mapping VALUES (?,?)', [(r['source_row_num'], logical_id) for r in members])
        db.executemany('INSERT INTO duplicate_decision VALUES (?,?,?,?)', [(d['left'], d['right'], d['case'], json.dumps(d, ensure_ascii=False)) for d in decisions])
        db.execute('INSERT INTO demo_run VALUES (?,?,?)', (RULE, manifest['input_sha256'], json.dumps(stats)))
    assert not db.execute('PRAGMA foreign_key_check').fetchall()
    assert db.execute('SELECT count(*) FROM review_mapping').fetchone()[0] == 1000
    assert sum(len(m) - 1 for m in groups.values()) == stats['collapsed_rows']
    db.close()
    payload = dict(manifest=manifest, stats=stats, reviews=rows, products=products, decisions=decisions,
        groups=[dict(logical_id='lr:' + str(k), members=[r['source_row_num'] for r in v]) for k, v in groups.items() if len(v) > 1],
        checks=checks)
    dump(OUT / 'results.json', payload)
    dump(OUT / 'summary.json', stats)
    dump(OUT / 'verification.json', dict(boundary_checks=checks, mapping_rows=1000, foreign_keys=True,
        input_hash_verified=True, approximate_matching=False, production_writes=0))
    template = (Path(__file__).with_name('review_clean_demo.html')).read_text(encoding='utf-8')
    # Source reviews are untrusted text, never executable HTML or script.
    safe = json.dumps(payload, ensure_ascii=False).replace('&', '\\u0026').replace('<', '\\u003c').replace('>', '\\u003e')
    (OUT / 'demo.html').write_text(template.replace('__DEMO_DATA__', safe), encoding='utf-8')
    print(json.dumps(stats, ensure_ascii=True))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--prepare', action='store_true', help='Freeze fresh real sample via read-only PostgreSQL')
    args = parser.parse_args()
    if args.prepare:
        prepare()
    run()
