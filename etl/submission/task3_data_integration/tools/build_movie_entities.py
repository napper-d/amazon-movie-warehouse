"""movie-only 实体构建：tconst 实体 → 共享评论 → 标题簇 → 单例。

输入只读，输出独立结果库。分层与判定：
  第 1 层 tconst     同一 tconst 的商品直接同实体（IMDb 独立身份，最强证据）
  第 2 层 共享评论   只生成候选对，判定交给 entity_merge_rules.movie_decision
  第 3 层 标题簇     仅用于无 tconst 商品，按已批准的放宽档 strict_pass 判定，
                     再经 movie_guard 否决年份冲突与身份冲突
  第 4 层 单例       未与任何商品合并的商品单独成实体

置信度只约束“谁可以主动发起合并”，不改变判定函数：
  low 商品不主动发起边；low 与 low 之间不合并；low 可被 high/medium 拉入。

分类层已判定合集、剧集、演唱会等形态，本层只读 content_class='movie'，
不再单独判断合集（原合并阶段的 collection_product 判定已停用）。
"""
import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import time
from collections import Counter, defaultdict

TASK = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TASK / 'tools'))
import entity_merge_rules as rules  # noqa: E402  (needs numpy/pandas/recordlinkage)

BASE = rules.base
RULE = 'movie-entity-build-v8'
CHUNK = 20000

STOP_WORDS = (
    r'\b(?:edition|editions|version|versions|widescreen|fullscreen|special|anniversary|'
    r'unrated|extended|remastered|restored|deluxe|limited|ultimate|disc|discs|'
    r'collectors|collector|bd|live|digital|copy|the|movie)\b')


def base_title_key(value):
    import re
    v = BASE.title_key(value or '')
    v = re.sub(STOP_WORDS, ' ', v)
    return re.sub(r'\s+', ' ', v).strip()


class UnionFind:
    """Union-find that also tracks the IMDb tconst set of each root.

    tconst is authoritative: a merge that would place two different tconsts in
    one entity must be refused even when it is reached through a third product.
    """

    def __init__(self):
        self.parent = {}
        self.tags = {}

    def find(self, x):
        self.parent.setdefault(x, x)
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def add_tag(self, x, tag):
        self.tags.setdefault(self.find(x), set()).add(tag)

    def tags_of(self, x):
        return self.tags.get(self.find(x), set())

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return False
        moved = self.tags.pop(rb, None)
        if moved:
            self.tags.setdefault(ra, set()).update(moved)
        self.parent[rb] = ra
        return True


def load_movie(path):
    c = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)
    try:
        c.execute('PRAGMA query_only=ON')
        rows = c.execute("""SELECT asin,title,tconst,v8_confidence,v8_reason,category_path
                            FROM product_v8 WHERE v8_class='movie'""")
        return {a: dict(asin=a, title=t or '', tconst=tc, confidence=cf, reason=rs, category=cat or '')
                for a, t, tc, cf, rs, cat in rows}
    finally:
        c.close()


def load_payloads(path, asins):
    """Only products whose v8 class is movie; content_class is forced to movie."""
    c = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=600)
    try:
        c.execute('PRAGMA query_only=ON')
        out = {}
        ordered = sorted(asins)
        for start in range(0, len(ordered), 300):
            batch = ordered[start:start + 300]
            for asin, payload in c.execute(
                    'SELECT asin,payload FROM product WHERE asin IN ('
                    + ','.join('?' * len(batch)) + ')', batch):
                p = json.loads(payload)
                p['content_class'] = 'movie'
                out[asin] = p
            if start and start % 30000 == 0:
                print('  payload %d / %d' % (start, len(ordered)), flush=True)
        return out
    finally:
        c.close()


def review_candidate_pairs(path, movie):
    """ASIN pairs that share at least one globally deduplicated review."""
    c = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=900)
    try:
        c.execute('PRAGMA query_only=ON')
        groups = defaultdict(set)
        for asin, parent in c.execute(
                'SELECT r.asin, c.parent FROM review r '
                'JOIN component c ON c.source_row_num=r.source_row_num'):
            if asin in movie:
                groups[parent].add(asin)
        pairs = set()
        hub = 0
        for members in groups.values():
            if len(members) < 2:
                continue
            hub = max(hub, len(members))
            ordered = sorted(members)
            for i in range(len(ordered)):
                for j in range(i + 1, len(ordered)):
                    pairs.add((ordered[i], ordered[j]))
        return pairs, dict(components=len(groups), max_component=hub)
    finally:
        c.close()


def title_candidate_pairs(movie):
    """Blocking by stripped title key plus neighbour ranks; each pair once."""
    keys = {a: base_title_key(v['title']) for a, v in movie.items()}
    groups = defaultdict(list)
    for asin, key in keys.items():
        if key:
            groups[key].append(asin)
    ordered = sorted(groups)
    pairs = set()
    for key in ordered:
        members = sorted(groups[key])
        for i in range(len(members)):
            for j in range(i + 1, len(members)):
                pairs.add((members[i], members[j]))
    for i, key in enumerate(ordered):
        for delta in (-2, -1, 1, 2):
            j = i + delta
            if j < 0 or j >= len(ordered):
                continue
            for a in groups[key]:
                for b in groups[ordered[j]]:
                    pairs.add((a, b) if a < b else (b, a))
    return pairs


def title_cluster_decision(a, b, f):
    """Approved relaxed title pass, then the shared guard as a veto."""
    na, nb = BASE.numbers(BASE.title_key(a['title'])), BASE.numbers(BASE.title_key(b['title']))
    if na != nb and bool(na or nb):
        return 'do_not_merge', '标题数字不同，可能为续集或不同作品'
    if a['runtime'] is not None and b['runtime'] is not None and \
            abs(a['runtime'] - b['runtime']) > max(15, .15 * min(a['runtime'], b['runtime'])):
        return 'do_not_merge', '片长差异过大，不是同一作品的不同版本'
    if a['year'] is not None and b['year'] is not None and abs(a['year'] - b['year']) > 1:
        return 'do_not_merge', '发行年差异超过一年'
    if not (f['title_jaro'] >= .94 and f['title_edit'] >= .78):
        return 'do_not_merge', '标题相似度未达放宽档阈值'
    return rules.movie_guard(a, b, f, 'suggest_merge', '标题高度一致，按版本组归并')


def apply_layer(products, movie, pairs, layer, uf, via, edges, decide):
    pairs = [(a, b) for a, b in pairs
             if not (movie[a]['confidence'] == 'low' and movie[b]['confidence'] == 'low')]
    pairs = sorted({(a, b) for a, b in pairs if uf.find(a) != uf.find(b)})
    decided = Counter()
    for start in range(0, len(pairs), CHUNK):
        if start and (start // CHUNK) % 4 == 0:
            print('    %d / %d' % (start, len(pairs)), flush=True)
        chunk = pairs[start:start + CHUNK]
        subset = {a: products[a] for a in {x for pair in chunk for x in pair}}
        features = rules.movie_compare(subset, chunk)
        for (a, b), vector in features.iterrows():
            f = {k: BASE.scalar(v) for k, v in vector.items()}
            ta, tb = movie[a]['tconst'], movie[b]['tconst']
            if ta and tb and ta != tb:
                decision, reason = 'do_not_merge', 'tconst 不同，属不同作品'
            else:
                decision, reason = decide(products[a], products[b], f)
            decided[decision] += 1
            anchored = int(any(products[x].get('runtime') is not None
                               or products[x].get('year') is not None for x in (a, b)))
            if decision == 'suggest_merge':
                left, right = uf.tags_of(a), uf.tags_of(b)
                if left and right and left != right:
                    decision, reason = 'review', '链式合并会令两个不同 tconst 落入同一实体，需人工核实'
                    decided['suggest_merge'] -= 1
                    decided['review'] += 1
                elif uf.union(a, b):
                    for x in (a, b):
                        if via[x] in (None, 'singleton'):
                            via[x] = layer
            edges.append((a, b, layer, decision, reason,
                          _round(f.get('title_jaro')), _round(f.get('title_edit')),
                          int(f.get('director_shared') or 0), int(f.get('actor_shared') or 0),
                          _round(f.get('runtime_similarity')), anchored))
    return len(pairs), dict(decided)


def _round(value):
    try:
        return round(float(value), 4)
    except (TypeError, ValueError):
        return None


def build(args):
    started = time.time()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    target = output / 'movie_entities.sqlite'
    temporary = output / 'movie_entities.building.sqlite'
    if temporary.exists():
        raise SystemExit('存在未完成的输出，先检查: ' + str(temporary))

    movie = load_movie(args.products_v8)
    if not movie:
        raise SystemExit('products_v8 中没有 movie')
    print('movie 商品 %d 件，读取集成库 payload…' % len(movie), flush=True)
    products = load_payloads(args.integration, movie.keys())
    missing = [a for a in movie if a not in products]
    if missing:
        raise SystemExit('集成库缺少 %d 个 movie 商品，例如 %s' % (len(missing), missing[:3]))

    uf = UnionFind()
    via = {a: None for a in movie}
    edges = []
    layer_stats = {}

    # 第 1 层：同一 tconst
    print('第 1 层 tconst 实体…', flush=True)
    by_tconst = defaultdict(list)
    for asin, item in movie.items():
        if item['tconst']:
            by_tconst[item['tconst']].append(asin)
    for tconst, members in by_tconst.items():
        members.sort()
        for asin in members:
            via[asin] = 'tconst'
            uf.find(asin)
            uf.add_tag(asin, tconst)
        for asin in members[1:]:
            uf.union(members[0], asin)
    layer_stats['tconst'] = dict(groups=len(by_tconst),
                                 products=sum(len(v) for v in by_tconst.values()))
    print('  %d 个 tconst，%d 件商品' % (len(by_tconst), layer_stats['tconst']['products']), flush=True)

    # 第 2 层：共享评论
    print('第 2 层 共享评论（扫描评论去重库，约 2 分钟）…', flush=True)
    review_pairs, review_info = review_candidate_pairs(args.reviews, movie)
    print('  候选对 %d 个，开始判定…' % len(review_pairs), flush=True)
    count, decided = apply_layer(products, movie, review_pairs, 'review_shared',
                                 uf, via, edges, rules.movie_decision)
    layer_stats['review_shared'] = dict(candidates=count, decisions=decided, **review_info)
    print('  候选对 %d：%s' % (count, decided), flush=True)

    # 第 3 层：标题簇，只用于没有 tconst 的商品
    print('第 3 层 标题簇…', flush=True)
    no_tconst = {a for a, v in movie.items() if not v['tconst']}
    title_pairs = {(a, b) for a, b in title_candidate_pairs(movie) if a in no_tconst and b in no_tconst}
    print('  候选对 %d 个，开始判定…' % len(title_pairs), flush=True)
    count, decided = apply_layer(products, movie, title_pairs, 'title_cluster',
                                 uf, via, edges, title_cluster_decision)
    layer_stats['title_cluster'] = dict(candidates=count, decisions=decided)
    print('  候选对 %d：%s' % (count, decided), flush=True)

    # 第 4 层：单例
    print('第 4 层 单例与结果写入…', flush=True)
    for asin in movie:
        uf.find(asin)
        if via[asin] is None:
            via[asin] = 'singleton'

    members = defaultdict(list)
    for asin in movie:
        members[uf.find(asin)].append(asin)

    # 实体证据标签：只描述合并依据的来源，不改变任何判定。
    joined = defaultdict(list)
    for a, b, layer, decision, _reason, *_rest in edges:
        if decision == 'suggest_merge':
            joined[uf.find(a)].append((layer, _rest[-1]))

    def evidence(root, group, tconst):
        if tconst:
            return 'tconst' if all(movie[a]['tconst'] for a in group) else 'tconst_partial'
        if len(group) == 1:
            return 'singleton'
        layers = joined.get(root, [])
        if any(layer == 'review_shared' for layer, _ in layers):
            return 'review_shared'
        if any(layer == 'title_cluster' and anchored for layer, anchored in layers):
            return 'title_anchored'
        return 'title_only'

    generated = dt.datetime.now(dt.timezone.utc).isoformat()
    entities = []
    for root, group in members.items():
        group.sort()
        tconsts = {movie[a]['tconst'] for a in group if movie[a]['tconst']}
        if len(tconsts) > 1:
            raise SystemExit('实体内部 tconst 冲突: %s' % sorted(tconsts))
        tconst = next(iter(tconsts)) if tconsts else None
        confidences = {movie[a]['confidence'] for a in group}
        confidence = 'low' if confidences == {'low'} else (
            'high' if 'high' in confidences else 'medium')
        methods = {via[a] for a in group}
        if tconst:
            method = 'tconst'
        elif 'review_shared' in methods:
            method = 'review_shared'
        elif 'title_cluster' in methods:
            method = 'title_cluster'
        else:
            method = 'singleton'
        entity_id = 'E' + group[0]
        title = max((movie[a]['title'] for a in group), key=len) or group[0]
        basis = evidence(root, group, tconst)
        if basis == 'title_only':
            # 仅凭字面同名、无任何年份或时长佐证，不能按高置信度呈现。
            confidence = 'low'
        entities.append((entity_id, tconst, len(group), method, confidence,
                         basis, group[0], title))

    c = sqlite3.connect(temporary)
    try:
        c.executescript('''
          CREATE TABLE entity(
            entity_id TEXT PRIMARY KEY, tconst TEXT, size INTEGER NOT NULL,
            method TEXT NOT NULL, confidence TEXT NOT NULL, evidence TEXT NOT NULL,
            representative_asin TEXT NOT NULL, display_title TEXT NOT NULL);
          CREATE TABLE entity_product(
            asin TEXT PRIMARY KEY, entity_id TEXT NOT NULL, confidence TEXT NOT NULL,
            joined_by TEXT NOT NULL, has_tconst INTEGER NOT NULL);
          CREATE TABLE edge(
            asin_a TEXT NOT NULL, asin_b TEXT NOT NULL, layer TEXT NOT NULL,
            decision TEXT NOT NULL, reason TEXT NOT NULL, title_jaro REAL, title_edit REAL,
            director_shared INTEGER, actor_shared INTEGER, runtime_similarity REAL,
            anchored INTEGER NOT NULL);
          CREATE TABLE metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL);
        ''')
        with c:
            c.executemany('INSERT INTO entity VALUES (?,?,?,?,?,?,?,?)', entities)
            rows = []
            for root, group in members.items():
                entity_id = 'E' + group[0]
                for asin in group:
                    rows.append((asin, entity_id, movie[asin]['confidence'], via[asin],
                                 int(bool(movie[asin]['tconst']))))
            c.executemany('INSERT INTO entity_product VALUES (?,?,?,?,?)', rows)
            c.executemany('INSERT INTO edge VALUES (?,?,?,?,?,?,?,?,?,?,?)', edges)

            total_products = c.execute('SELECT count(*) FROM entity_product').fetchone()[0]
            total_entities = c.execute('SELECT count(*) FROM entity').fetchone()[0]
            size_sum = c.execute('SELECT sum(size) FROM entity').fetchone()[0]
            if total_products != len(movie) or size_sum != len(movie):
                raise SystemExit('商品数不守恒: %d / %d / %d' % (total_products, size_sum, len(movie)))
            if total_entities != len(members):
                raise SystemExit('实体数不守恒')

            def group_counts(column):
                return dict(c.execute('SELECT %s,count(*) FROM entity GROUP BY 1' % column))

            size_dist = dict(c.execute("""SELECT CASE WHEN size=1 THEN '1' WHEN size=2 THEN '2'
                WHEN size<=5 THEN '3-5' WHEN size<=20 THEN '6-20' WHEN size<=100 THEN '21-100'
                ELSE '100+' END, count(*) FROM entity GROUP BY 1"""))
            edge_counts = dict(c.execute('SELECT layer||\":\"||decision,count(*) FROM edge GROUP BY 1'))
            summary = dict(
                rule=RULE, generated_at=generated,
                movie_products=len(movie), entities=total_entities,
                confidence_products=dict(Counter(v['confidence'] for v in movie.values())),
                entity_confidence=group_counts('confidence'),
                entity_method=group_counts('method'),
                entity_evidence=group_counts('evidence'),
                size_distribution=size_dist,
                max_size=c.execute('SELECT max(size) FROM entity').fetchone()[0],
                edges=edge_counts, layers=layer_stats,
                rules='entity_merge_rules.movie_decision (review_shared), '
                      'title strict_pass + movie_guard (title_cluster)',
                caveat='算法建议，非人工标注；置信度只约束谁可发起合并，不改变判定函数。')
            c.execute('INSERT INTO metadata VALUES (?,?)',
                      ('summary', json.dumps(summary, ensure_ascii=False)))
        if c.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
            raise SystemExit('输出完整性检查失败')
    finally:
        c.close()
    os.replace(temporary, target)
    summary['seconds'] = round(time.time() - started, 1)
    (output / 'summary.json.tmp').write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    os.replace(output / 'summary.json.tmp', output / 'summary.json')
    return summary


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--products-v8', type=Path,
                        default=TASK / 'output' / 'product_classification_v8_20261130' / 'products_v8.sqlite')
    parser.add_argument('--integration', type=Path,
                        default=TASK / 'output' / 'merge_extract_20261201' / 'merge_extract.sqlite',
                        help='合并库导出包（只含商品属性 payload）')
    parser.add_argument('--reviews', type=Path,
                        default=TASK / 'output' / 'review_clean_v2_full' / 'reviews.sqlite')
    args = parser.parse_args()
    print(json.dumps(build(args), ensure_ascii=False, indent=2))
