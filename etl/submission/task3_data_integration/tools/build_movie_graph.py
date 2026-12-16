"""v8 实体关系重建：电影—类型、电影—人物。

输入全部只读，输出独立结果库。八步：
  第 1 步 类型维度与别名
  第 2 步 商品类型（IMDb 断言 + Amazon 页面）
  第 3 步 实体类型（按成员商品汇总）
  第 4 步 实体属性（年份、片长、IMDb 作品类型）
  第 5 步 IMDb 演职员（crew 导演 + principal 演员）
  第 6 步 页面演职员（署名格式判定 + nconst 锚定）
  第 7 步 聚合与校验
  第 8 步 摘要与覆盖率

页面署名的三条口径（2026-12-01 用户确认）：
  1. 人物只取 director / actor / starring，排除 contributor / writer / producer；
     contributor 是页面把导演与演员拼在一起的摘要，用它只会造出拼接假名。
  2. 先判格式再决定怎么拆：多词段各自成一个人名；连续单词段按 (姓, 名) 配对，
     配对结果能在 IMDb 名字表查到才算成立；配不上或段数为奇数时退回单词段，
     以 surname_only 低置信度收录，不丢弃。
  3. 名字证据只查 IMDb 名字表，不再使用旧合并库的名字字典。

人物身份归并（2026-12-01 用户要求，共三层）：
  1. 完全同名：`p:` 节点 ID 取自名字键，同名自动落同一节点（原有行为）。
  2. 写法不同：名字键去掉重音、标点、大小写差异后相同即视为同一人，
     例如 `Kata Dobó` 与 `Kata Dobo` 不再分裂成两个节点。
  3. 页面 → IMDb：页面人物若与“本库 IMDb 人物”中的某一个名字键唯一相同，
     直接并入该 `nm…` 节点；同名对应多个人时保持独立，不猜。
     词序不同的写法（`Woo-sung Jung` / `Jung Woo-sung`）在唯一对应时也并入，
     记为 link_method='token_order'，与完全同名的 'unique_name' 区分。
  归并只在“本库已出现的 IMDb 人物”范围内进行，不拿 IMDb 全库做同名判断。
"""
import argparse
import csv
import datetime as dt
import hashlib
import json
import os
import re
import sqlite3
import sys
import time
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

TASK = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TASK / 'tools'))
import person_identity_rules as rules  # noqa: E402  (纯标准库)

RULE = 'movie-graph-v8'
CHUNK = 500
BATCH_PREFIX = 'task3_data_integration'

# 人物只取这三种角色；starring 在本批数据里没有出现，保留以防上游补齐。
PERSON_ROLES = ('director', 'actor', 'starring')
ROLE_TO_ASSERTION = {'director': 'directors', 'actor': 'actors', 'starring': 'actors'}
# 页面署名里实测的占位值与分类词，2026-12-01 全量核对后逐个确认（各给过 ASIN 与原文）。
# NA 与真实姓氏 Na 存在冲突，按整段完全匹配过滤；其余 12 个不是人名。
BAD_NAMES = {'n/a', 'none', 'unknown', 'various', 'various artists', 'cartoon', 'see more',
             'artist not provided', '*', 'sinister cinema', '-', '.', 'na', 'multi',
             'documentary', 'dr. who', 'national geographic', 'biography', 'unkn'}

# IMDb 28 个类型值 → 27 类受控词表。Action 与 Adventure 合并为 ACTION_ADVENTURE。
IMDB_GENRE = {
    'Action': 'G_ACTION_ADVENTURE', 'Adventure': 'G_ACTION_ADVENTURE',
    'Adult': 'G_ADULT', 'Animation': 'G_ANIMATION', 'Biography': 'G_BIOGRAPHY',
    'Comedy': 'G_COMEDY', 'Crime': 'G_CRIME', 'Documentary': 'G_DOCUMENTARY',
    'Drama': 'G_DRAMA', 'Family': 'G_FAMILY', 'Fantasy': 'G_FANTASY',
    'Film-Noir': 'G_FILM_NOIR', 'Game-Show': 'G_GAME_SHOW', 'History': 'G_HISTORY',
    'Horror': 'G_HORROR', 'Music': 'G_MUSIC', 'Musical': 'G_MUSICAL',
    'Mystery': 'G_MYSTERY', 'News': 'G_NEWS', 'Reality-TV': 'G_REALITY_TV',
    'Romance': 'G_ROMANCE', 'Sci-Fi': 'G_SCI_FI', 'Short': 'G_SHORT',
    'Sport': 'G_SPORT', 'Talk-Show': 'G_TALK_SHOW', 'Thriller': 'G_THRILLER',
    'War': 'G_WAR', 'Western': 'G_WESTERN',
}
# 别名表用不带前缀的 code，且 ACTION / ADVENTURE 都要落到合并类目。
ALIAS_CODE = {'ACTION': 'G_ACTION_ADVENTURE', 'ADVENTURE': 'G_ACTION_ADVENTURE'}


def fold(value):
    """比较用的宽松键：NFKC + casefold + 空白归一，不去标点。"""
    v = unicodedata.normalize('NFKC', str(value or '')).casefold()
    return re.sub(r'\s+', ' ', v).strip()


def imdb_key(value):
    """IMDb 名字表 nkey 口径：括号后缀转空格、去标点、casefold，保留重音。

    原实现只处理末尾括号，保留句点等标点，导致 `F. Murray Abraham` 这类
    带缩写点的名字查不到 IMDb 的 `f murray abraham`。
    """
    v = unicodedata.normalize('NFKC', str(value or ''))
    m = re.search(r'\s*\(([^)]*)\)\s*$', v)
    if m:
        v = v[:m.start()] + ' ' + m.group(1)
    v = re.sub(r'[_\W]+', ' ', v.casefold())
    return ' '.join(v.split())


def person_key(value):
    """人物身份键：在 IMDb nkey 基础上再去重音，让同名的不同拼写落到同一节点。

    只在拉丁字母上去掉组合音标；其他文字（中日韩、天城文等）保留原样，
    避免把本来不同的名字折成同一个键。
    """
    v = unicodedata.normalize('NFKD', imdb_key(value))
    kept = []
    for ch in v:
        if unicodedata.combining(ch) and kept and ord(kept[-1]) < 128:
            continue
        kept.append(ch)
    return ' '.join(''.join(kept).split())


def person_id_for(key):
    return 'p:' + hashlib.sha1(key.encode('utf-8')).hexdigest()[:16]


def read_only(path):
    c = sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True, timeout=900)
    c.execute('PRAGMA query_only=ON')
    return c


def chunks(values, size=CHUNK):
    ordered = list(values)
    for i in range(0, len(ordered), size):
        yield ordered[i:i + size]


# ---------------------------------------------------------------- 第 1 步

def load_genre_dim(path):
    rows = list(csv.DictReader(open(path, encoding='utf-8-sig')))
    dim = []
    for r in rows:
        dim.append((r['genre_id'], r['code'], r['name_en'], r['name_zh'],
                    r['parent_id'] or None, r['definition'], r['scope_note'], r['status']))
    if len(dim) != 27:
        raise SystemExit('类型维度应为 27 行，实际 %d' % len(dim))
    ids = {r[0] for r in dim}
    active = sum(1 for r in dim if r[7] == 'active')
    if active != 23:
        raise SystemExit('active 应为 23，实际 %d' % active)
    return dim, ids


def build_genre_alias(path, dim_ids, dim):
    """100 行既有映射直接采用；长尾只做完全同名匹配，不猜。"""
    alias = {}          # (source, raw_value) -> (genre_ids, disposition, mapping_type, note)
    for r in csv.DictReader(open(path, encoding='utf-8-sig')):
        raw = r['raw_value']
        if not raw:
            continue
        codes = [t.strip() for t in (r['genre_codes'] or '').split(';') if t.strip()]
        gids = []
        for tok in codes:
            gid = ALIAS_CODE.get(tok, 'G_' + tok)
            if gid not in dim_ids:
                raise SystemExit('别名表指向未知类型: %s -> %s' % (raw, gid))
            if gid not in gids:
                gids.append(gid)
        alias[('amazon', raw)] = (gids, r['disposition'], r['mapping_type'], r['note'] or '')

    exact = {}
    for gid, code, name_en, *_rest in dim:
        exact[fold(name_en)] = gid
        exact[fold(code)] = gid
    for raw, gid in IMDB_GENRE.items():
        exact[fold(raw)] = gid
        exact[fold(raw.replace('-', ' '))] = gid
    return alias, exact


def amazon_genres(raw_values, alias, exact):
    """返回 (命中类型列表, 命中的原始值, 未命中的原始值, 仅靠同名命中的原始值)。"""
    hits, used, missed = [], [], []
    matched = {}
    for raw in raw_values:
        entry = alias.get(('amazon', raw))
        if entry is None:
            gid = exact.get(fold(raw))
            if gid:
                entry = ([gid], 'genre', 'exact_name', '')
                matched[raw] = gid
        if entry is None:
            missed.append(raw)
            continue
        gids, disposition, _mapping, _note = entry
        used.append(raw)
        for gid in gids:
            if gid not in hits:
                hits.append(gid)
    return hits, used, missed, matched


# ---------------------------------------------------------------- 第 2 步

def load_imdb_assertions(path, movie, wanted):
    """一次扫描取类型、年份、片长、作品类型与演职员 nconst 映射。"""
    c = read_only(path)
    try:
        out = {name: {} for name in wanted}
        for field, payload in c.execute('SELECT field_name,payload FROM assertion'):
            if field not in out:
                continue
            d = json.loads(payload)
            asin = d.get('asin')
            if asin not in movie:
                continue
            if field in ('actors', 'directors'):
                value, nconst = d.get('normalized_value'), d.get('nconst')
                if value and nconst:
                    out[field].setdefault(asin, defaultdict(set))[rules.norm(value)].add(nconst)
            else:
                value = d.get('normalized_value')
                if value not in (None, ''):
                    out[field].setdefault(asin, []).append(value)
        return out
    finally:
        c.close()


def load_pages(batch_dir, movie):
    """扫描页面批次：类型、年份、片长、导演/演员署名原文。"""
    files = sorted(batch_dir.glob('*.products.json'))
    if not files:
        raise SystemExit('批次目录为空: %s' % batch_dir)
    genres = {}
    credits = defaultdict(list)
    year = {}
    runtime = {}
    for n, path in enumerate(files, 1):
        with open(path, encoding='utf-8') as handle:
            rows = json.load(handle)
        for p in rows:
            asin = p.get('asin')
            if asin not in movie:
                continue
            g = [str(x) for x in (p.get('genres') or []) if x]
            if g:
                genres[asin] = g
            if p.get('source_release_year'):
                year[asin] = p['source_release_year']
            if p.get('runtime_minutes'):
                runtime[asin] = p['runtime_minutes']
            for c in p.get('credits') or []:
                if c.get('role') in PERSON_ROLES and c.get('raw_name'):
                    credits[asin].append((c['role'], c['raw_name'], c.get('quality') or ''))
        if n % 400 == 0:
            print('  批次 %d / %d' % (n, len(files)), flush=True)
    return genres, credits, year, runtime


# ---------------------------------------------------------------- 第 6 步

SUFFIX = {'jr', 'sr', 'ii', 'iii', 'iv', 'v', 'phd', 'md'}

# 同一 (实体, 人物, 角色) 出现多条页面证据时，保留强度最高的一条记入 page_link_method。
PAGE_RANK = {'assertion': 4, 'unique_name': 3, 'token_order': 2, 'page_only': 1}


def is_suffix(seg):
    """`Jr.`、`(III)`、`Ph.D.` 这类后缀段：去掉括号和句点后比对。"""
    return re.sub(r'[().]', '', fold(seg)) in SUFFIX


def split_credit(raw, quality):
    """把一条署名原文拆成 (姓名, 形态) 候选，不做任何身份合并。

    形态：
      full          成立的人名（单段署名、多词段、或 姓+后缀）
      reordered     (姓, 名) 配对成立的人名
      surname_only  只剩姓氏，低置信度
    """
    segs = [s.strip() for s in re.split(r'[,;]', str(raw))]
    # 把 `Carter (III)` 拆成 `Carter` + `(III)`，后缀才能跟对人名。
    expanded = []
    for s in segs:
        m = re.match(r'^(.*?)\s*\(([^)]*)\)$', s)
        if m and is_suffix(m.group(2)):
            expanded.extend([m.group(1).strip(), m.group(2)])
        else:
            expanded.append(s)
    segs = [s for s in expanded if s and fold(s) not in BAD_NAMES]
    if not segs:
        return [], 'empty'
    if len(segs) == 1:
        if is_suffix(segs[0]):
            return [], 'suffix_only'
        # 详情表只给一个值，没有歧义，直接是这个人。
        return [(segs[0], 'full', None)], 'single'
    if quality == 'source_named_credit':
        # byline 的一个 span 就是一个人，逗号只能是「姓, 名」或「名, 后缀」。
        if len(segs) == 2 and is_suffix(segs[1]):
            return [(segs[0] + ' ' + segs[1], 'full', None)], 'suffix'
        if len(segs) == 3 and is_suffix(segs[2]) and not is_suffix(segs[1]):
            # 姓, 名, 后缀 → 名 姓 后缀（`Rankin, Arthur, Jr.` → `Arthur Rankin Jr.`）
            return [(segs[1] + ' ' + segs[0] + ' ' + segs[2], 'reordered_named',
                     (segs[0], segs[1]))], 'named_suffix'
        if len(segs) == 2 and not is_suffix(segs[1]):
            return [(segs[1] + ' ' + segs[0], 'reordered_named', (segs[0], segs[1]))], 'named_pair'

    out = []
    run = []
    suffix = None
    suffix_index = None

    def flush_run():
        # 连续单词段：偶数两两配对，奇数一律退回姓氏；后缀跟在该段对应的人名后。
        nonlocal run, suffix, suffix_index
        if len(run) >= 2 and len(run) % 2 == 0:
            for i in range(0, len(run), 2):
                name = run[i + 1] + ' ' + run[i]
                pair = (run[i], run[i + 1])
                if suffix and suffix_index == i:
                    name += ' ' + suffix
                out.append((name, 'reordered', pair))
        else:
            for j, item in enumerate(run):
                if suffix and suffix_index == j:
                    item += ' ' + suffix
                out.append((item, 'surname_only', None))
        run = []
        suffix = None
        suffix_index = None

    for seg in segs:
        if is_suffix(seg):
            # 后缀依附前一个人名；整条署名以裸后缀开头时无法判定归属，丢弃。
            if run:
                suffix = seg
                suffix_index = len(run) - 1
            elif out:
                name, form, pair = out[-1]
                out[-1] = (name + ' ' + seg, form, pair)
            continue
        if ' ' in seg:
            if run:
                flush_run()
            out.append((seg, 'full', None))
        else:
            run.append(seg)
    if run:
        flush_run()
    return out, 'parsed'


def resolve_page_credits(credits_by_asin, name_keys):
    """先收集全部候选名字键，再统一查 IMDb 名字表，最后定稿人物。"""
    candidates = defaultdict(list)   # asin -> [(role, name, form, pair, quality)]
    for asin, rows in credits_by_asin.items():
        for role, raw, quality in rows:
            parts, _status = split_credit(raw, quality)
            for name, form, pair in parts:
                candidates[asin].append((role, name, form, pair, quality))
                name_keys.add(imdb_key(name))
                if pair:
                    name_keys.add(imdb_key(pair[0]))
                    name_keys.add(imdb_key(pair[1]))
    return candidates


def finalize_page_credits(candidates, imdb_keys, assert_maps):
    """配对成立与否由 IMDb 名字表决定；配不上就退回姓氏，不丢弃。"""
    resolved = {}                    # asin -> {(role, person_key): record}
    stats = Counter()
    for asin, rows in candidates.items():
        table = resolved.setdefault(asin, {})
        for role, name, form, pair, quality in rows:
            if form == 'reordered_named':
                # byline 的一个 span 已确定是一个人，换序结果直接成立。
                stats['named_reordered'] += 1
                _put(table, role, name, 'reordered', asin, assert_maps, stats)
            elif form == 'reordered':
                if imdb_key(name) in imdb_keys:
                    stats['reordered_hit'] += 1
                    _put(table, role, name, 'reordered', asin, assert_maps, stats)
                else:
                    stats['reordered_miss'] += 1
                    for item in pair:
                        _put(table, role, item, 'surname_only', asin, assert_maps, stats)
            elif form == 'surname_only':
                _put(table, role, name, 'surname_only', asin, assert_maps, stats)
            else:
                _put(table, role, name, 'full', asin, assert_maps, stats)
    return resolved, stats


def _put(table, role, name, form, asin, assert_maps, stats):
    key = person_key(name)
    if not key:
        return
    nconsts = set()
    if form != 'surname_only':
        field = ROLE_TO_ASSERTION[role]
        nconsts = assert_maps.get(field, {}).get(asin, {}).get(rules.norm(name), set())
    nconst = next(iter(nconsts)) if len(nconsts) == 1 else None
    if len(nconsts) > 1:
        stats['ambiguous_nconst'] += 1
    record = dict(name=name, form=form, nconst=nconst)
    old = table.get((role, key))
    if old is None:
        table[(role, key)] = record
    else:
        # 同一商品同一角色同一名字，优先保留锚定到 IMDb 的解析。
        if old['nconst'] is None and record['nconst'] is not None:
            table[(role, key)] = record
        elif old['form'] == 'surname_only' and record['form'] != 'surname_only':
            table[(role, key)] = record


# ---------------------------------------------------------------- 第 5 步

def load_imdb_credits(lookup, tconsts):
    c = read_only(lookup)
    try:
        credits = []
        for tid, data in c.execute('SELECT tid,data FROM crew'):
            if tid not in tconsts:
                continue
            for nid in json.loads(data).get('ids') or []:
                credits.append((tid, nid, 'director', None, None))
        for tid, ordering, data in c.execute('SELECT tid,ordering,data FROM principal'):
            if tid not in tconsts:
                continue
            d = json.loads(data)
            nid = d.get('nconst')
            category = (d.get('category') or '').lower()
            if not nid or category not in ('actor', 'actress'):
                continue
            credits.append((tid, nid, 'actor', d.get('characters'), d.get('ordering') or ordering))
        return credits
    finally:
        c.close()


def load_names(lookup, want_nids, want_keys):
    """一次扫描取两类命中：需要的人物姓名，以及页面候选名字是否存在。"""
    c = read_only(lookup)
    try:
        by_nid = {}
        keys = set()
        for nid, nkey, name in c.execute('SELECT nid,nkey,name FROM names'):
            if nid in want_nids:
                by_nid[nid] = (name, nkey)
            if nkey in want_keys:
                keys.add(nkey)
        return by_nid, keys
    finally:
        c.close()


# ---------------------------------------------------------------- 第 7 步

def validate(c, movie, dim_ids, product_entity, entities):
    checks = []

    def check(name, ok, detail=''):
        checks.append((name, bool(ok), detail))

    products = c.execute('SELECT count(*) FROM entity_product').fetchone()[0]
    size_sum = c.execute('SELECT sum(size) FROM entity').fetchone()[0]
    check('商品守恒', products == len(movie) and size_sum == len(movie),
          '%d / %d / %d' % (products, size_sum, len(movie)))
    check('成员归属', not (set(product_entity) - set(movie)) and len(product_entity) == len(movie),
          '%d 件成员全部是 v8 movie' % len(product_entity))
    multi = 0
    seen = defaultdict(set)
    for asin, eid in product_entity.items():
        if movie[asin]['tconst']:
            seen[eid].add(movie[asin]['tconst'])
    multi = sum(1 for v in seen.values() if len(v) > 1)
    check('tconst 唯一', multi == 0, '含多个 tconst 的实体 %d 个' % multi)
    check('类型参照', c.execute('SELECT count(*) FROM entity_genre WHERE genre_id NOT IN (%s)'
                                % ','.join('?' * len(dim_ids)), tuple(sorted(dim_ids))).fetchone()[0] == 0, '')
    check('商品类型参照', c.execute('SELECT count(*) FROM product_genre WHERE genre_id NOT IN (%s)'
                                    % ','.join('?' * len(dim_ids)),
                                    tuple(sorted(dim_ids))).fetchone()[0] == 0, '')
    check('人物参照', c.execute('SELECT count(*) FROM entity_person ep LEFT JOIN person p '
                                'ON p.person_id=ep.person_id WHERE p.person_id IS NULL').fetchone()[0] == 0, '')
    check('来源约束', c.execute(
        "SELECT count(*) FROM entity_person ep JOIN entity e ON e.entity_id=ep.entity_id "
        "WHERE ep.sources IN ('imdb','imdb,page') AND e.tconst IS NULL").fetchone()[0] == 0, '')
    check('空值约束', c.execute(
        "SELECT count(*) FROM entity_person WHERE role IS NULL OR sources IS NULL "
        "OR confidence IS NULL OR link_method IS NULL").fetchone()[0] == 0, '')
    check('来源取值', c.execute(
        "SELECT count(*) FROM entity_person WHERE sources NOT IN ('imdb','page','imdb,page')"
    ).fetchone()[0] == 0, '')
    check('归并指向 IMDb', c.execute(
        "SELECT count(*) FROM entity_person WHERE (link_method IN ('unique_name','token_order') "
        "OR page_link_method IN ('unique_name','token_order')) AND person_id NOT LIKE 'nm%'"
    ).fetchone()[0] == 0, '')
    check('归并来源', c.execute(
        "SELECT count(*) FROM entity_person WHERE (link_method='imdb_credit') "
        "<> (sources IN ('imdb','imdb,page'))").fetchone()[0] == 0, '')
    check('页面证据', c.execute(
        "SELECT count(*) FROM entity_person WHERE (page_link_method IS NULL) "
        "<> (sources='imdb')").fetchone()[0] == 0, '')
    check('别名参照', c.execute('SELECT count(*) FROM person_alias a LEFT JOIN person p '
                                'ON p.person_id=a.person_id WHERE p.person_id IS NULL').fetchone()[0] == 0, '')
    check('类型维度', c.execute('SELECT count(*) FROM genre_dim').fetchone()[0] == 27, '')
    return checks


def main(args):
    started = time.time()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    target = output / 'movie_graph.sqlite'
    temporary = output / 'movie_graph.building.sqlite'
    if temporary.exists():
        raise SystemExit('存在未完成的输出，先检查: ' + str(temporary))

    # ---- 输入
    print('读取 v8 分类与实体…', flush=True)
    v = read_only(args.products_v8)
    try:
        movie = {}
        for asin, title, tconst, conf, reason in v.execute(
                "SELECT asin,title,tconst,v8_confidence,v8_reason FROM product_v8 "
                "WHERE v8_class='movie'"):
            movie[asin] = dict(title=title or '', tconst=tconst, confidence=conf, reason=reason)
    finally:
        v.close()
    print('  movie 商品 %d 件' % len(movie), flush=True)

    e = read_only(args.entities)
    try:
        entities = {}
        for row in e.execute('SELECT entity_id,tconst,size,method,confidence,evidence,'
                             'representative_asin,display_title FROM entity'):
            entities[row[0]] = dict(tconst=row[1], size=row[2], method=row[3], confidence=row[4],
                                    evidence=row[5], representative_asin=row[6], display_title=row[7])
        product_entity = {r[0]: r[1] for r in e.execute('SELECT asin,entity_id FROM entity_product')}
        edges = list(e.execute('SELECT asin_a,asin_b,layer,decision,reason,title_jaro,title_edit,'
                               'director_shared,actor_shared,runtime_similarity,anchored FROM edge'))
    finally:
        e.close()
    if set(product_entity) != set(movie):
        raise SystemExit('实体库成员与 v8 movie 不一致: %d / %d'
                         % (len(product_entity), len(movie)))
    print('  实体 %d，成员 %d，版本边 %d' % (len(entities), len(product_entity), len(edges)), flush=True)

    print('第 1 步 类型维度与别名…', flush=True)
    dim, dim_ids = load_genre_dim(args.genre_dim)
    alias, exact = build_genre_alias(args.genre_alias, dim_ids, dim)
    print('  27 类，active %d / inactive %d；既有别名 %d 条'
          % (sum(1 for r in dim if r[7] == 'active'),
             sum(1 for r in dim if r[7] != 'active'), len(alias)), flush=True)

    print('第 2 步 商品类型（读取 IMDb 断言与页面批次）…', flush=True)
    assertions = load_imdb_assertions(args.enrichment, movie,
                                      ['genres', 'work_release_year', 'runtime_minutes',
                                       'imdb_title_type', 'actors', 'directors'])
    print('  IMDb 类型断言覆盖 %d 件商品' % len(assertions['genres']), flush=True)
    page_genres, page_credits, page_year, page_runtime = load_pages(args.batches, movie)
    print('  Amazon 类型覆盖 %d 件商品；有导演/演员署名的商品 %d 件'
          % (len(page_genres), len(page_credits)), flush=True)

    product_genre = []          # (asin, genre_id, source)
    amazon_used = Counter()
    amazon_missed = Counter()
    amazon_exact = {}
    for asin in sorted(movie):
        for raw in assertions['genres'].get(asin, []):
            gid = IMDB_GENRE.get(raw) or exact.get(fold(raw))
            if gid:
                product_genre.append((asin, gid, 'imdb'))
        hits, used, missed, matched = amazon_genres(page_genres.get(asin, []), alias, exact)
        for gid in hits:
            product_genre.append((asin, gid, 'amazon'))
        amazon_used.update(used)
        amazon_missed.update(missed)
        amazon_exact.update(matched)
    product_genre = sorted(set(product_genre))
    imdb_rows = sum(1 for r in product_genre if r[2] == 'imdb')
    amazon_rows = sum(1 for r in product_genre if r[2] == 'amazon')
    print('  product_genre %d 行：IMDb %d / Amazon %d' % (len(product_genre), imdb_rows, amazon_rows),
          flush=True)
    print('  Amazon 值 %d 个，命中 %d 个，未映射 %d 个'
          % (len(amazon_used) + len(amazon_missed), len(amazon_used), len(amazon_missed)), flush=True)

    print('第 3 步 实体类型…', flush=True)
    by_entity = defaultdict(lambda: defaultdict(set))
    for asin, gid, source in product_genre:
        by_entity[product_entity[asin]][gid].add(source)
    entity_genre = [(eid, gid, source)
                    for eid, table in by_entity.items()
                    for gid, sources in table.items()
                    for source in sorted(sources)]
    print('  entity_genre %d 行，覆盖 %d 个实体' % (len(entity_genre), len(by_entity)), flush=True)

    print('第 4 步 实体属性…', flush=True)
    imdb_year = {a: min(v) for a, v in assertions['work_release_year'].items()}
    imdb_runtime = {a: v[0] for a, v in assertions['runtime_minutes'].items()}
    imdb_type = {a: v[0] for a, v in assertions['imdb_title_type'].items()}
    members = defaultdict(list)
    for asin, eid in product_entity.items():
        members[eid].append(asin)

    def mode(values):
        values = [v for v in values if v is not None]
        if not values:
            return None, 0
        counts = Counter(values)
        top = counts.most_common()
        return top[0][0], len(counts)

    def median(values):
        values = sorted(v for v in values if v is not None)
        if not values:
            return None
        mid = len(values) // 2
        if len(values) % 2:
            return float(values[mid])
        return round((values[mid - 1] + values[mid]) / 2, 1)

    attributes = {}
    for eid, group in members.items():
        y, ykinds = mode([imdb_year.get(a, page_year.get(a)) for a in group])
        r = median([imdb_runtime.get(a, page_runtime.get(a)) for a in group])
        t = next((imdb_type[a] for a in group if a in imdb_type), None)
        attributes[eid] = dict(year=y, year_conflict=int(ykinds > 1), runtime=r,
                               imdb_title_type=t)
    print('  年份 %d 个实体，片长 %d 个，IMDb 作品类型 %d 个'
          % (sum(1 for a in attributes.values() if a['year'] is not None),
             sum(1 for a in attributes.values() if a['runtime'] is not None),
             sum(1 for a in attributes.values() if a['imdb_title_type'])), flush=True)

    print('第 5 步 IMDb 演职员…', flush=True)
    tconsts = {ent['tconst'] for ent in entities.values() if ent['tconst']}
    imdb_credits = load_imdb_credits(args.lookup, tconsts)
    want_nids = {c[1] for c in imdb_credits}
    print('  %d 个 tconst，%d 条署名，%d 个 nconst'
          % (len(tconsts), len(imdb_credits), len(want_nids)), flush=True)

    print('第 6 步 页面演职员（解析署名格式）…', flush=True)
    name_keys = set()
    candidates = resolve_page_credits(page_credits, name_keys)
    print('  候选名字键 %d 个，查询 IMDb 名字表…' % len(name_keys), flush=True)
    names_by_nid, imdb_keys = load_names(args.lookup, want_nids, name_keys)
    print('  命中 IMDb 名字 %d 个；取到 %d 个人物姓名' % (len(imdb_keys), len(names_by_nid)), flush=True)
    assert_maps = {'actors': assertions['actors'], 'directors': assertions['directors']}
    resolved, credit_stats = finalize_page_credits(candidates, imdb_keys, assert_maps)
    print('  姓名换序 %d 条，配对成立 %d 条，配对失败退回姓氏 %d 条，nconst 歧义 %d 条'
          % (credit_stats['named_reordered'], credit_stats['reordered_hit'],
             credit_stats['reordered_miss'], credit_stats['ambiguous_nconst']), flush=True)

    print('第 7 步 聚合与写入…', flush=True)
    person = {}
    person_alias = {}
    # (entity_id, person_id, role) -> 合并后的一行；同一人同角色多来源只留一行
    entity_person = {}
    tconst_entity = {ent['tconst']: eid for eid, ent in entities.items() if ent['tconst']}

    def put_credit(eid, pid, role, source, confidence, method, via_asin=None,
                   ordering=None, character=None):
        """写入一条人物边；同键已存在时合并来源，返回合并前的来源状态。"""
        key = (eid, pid, role)
        row = entity_person.get(key)
        if row is None:
            entity_person[key] = {
                'sources': {source}, 'confidence': confidence, 'link_method': method,
                'page_link_method': method if source == 'page' else None,
                'via_asin': via_asin, 'ordering': ordering, 'character': character}
            return 'new'
        prior = 'imdb' if 'imdb' in row['sources'] else 'page'
        row['sources'].add(source)
        if source == 'imdb':
            row['link_method'] = 'imdb_credit'
            row['confidence'] = 'high'
            if ordering is not None:
                row['ordering'] = ordering
            if character is not None:
                row['character'] = character
        else:
            if PAGE_RANK[method] > PAGE_RANK.get(row['page_link_method'], 0):
                row['page_link_method'] = method
            if row['via_asin'] is None:
                row['via_asin'] = via_asin
            if row['link_method'] != 'imdb_credit':
                row['link_method'] = method
                row['confidence'] = confidence
        return prior

    # 本库 IMDb 人物的名字索引，只用于页面人物归并；不拿 IMDb 全库判断同名。
    imdb_name_index = defaultdict(set)
    imdb_perm_index = defaultdict(set)
    for nid in want_nids:
        name = names_by_nid.get(nid, (None, ''))[0]
        if not name:
            continue
        k = person_key(name)
        if not k:
            continue
        imdb_name_index[k].add(nid)
        tokens = k.split()
        if len(tokens) > 1:
            imdb_perm_index[' '.join(sorted(tokens))].add(nid)

    for tid, nid, role, character, ordering in imdb_credits:
        name = names_by_nid.get(nid, (nid, ''))[0]
        if nid not in person:
            person[nid] = dict(person_id=nid, name=name, name_key=person_key(name),
                               source='imdb', name_form='full', imdb_name_match=1)
        eid = tconst_entity[tid]
        put_credit(eid, nid, role, 'imdb', 'high', 'imdb_credit',
                   ordering=ordering, character=character)
        person_alias[(nid, name)] = (nid, name, person_key(name), 'imdb', 'full')

    link_stats = Counter()
    for asin, table in resolved.items():
        eid = product_entity[asin]
        for (role, key), record in table.items():
            if record['nconst']:
                pid, method = record['nconst'], 'assertion'
            elif record['form'] == 'surname_only':
                pid, method = person_id_for(key), 'page_only'
            else:
                exact = imdb_name_index.get(key) or set()
                if len(exact) == 1:
                    pid, method = next(iter(exact)), 'unique_name'
                else:
                    tokens = key.split()
                    perm = ' '.join(sorted(tokens)) if len(tokens) > 1 else ''
                    perm_hit = (imdb_perm_index.get(perm) or set()) if perm else set()
                    if not exact and len(perm_hit) == 1:
                        pid, method = next(iter(perm_hit)), 'token_order'
                    else:
                        pid, method = person_id_for(key), 'page_only'
            if pid not in person:
                person[pid] = dict(person_id=pid, name=record['name'], name_key=key,
                                   source='page', name_form=record['form'],
                                   imdb_name_match=int(imdb_key(record['name']) in imdb_keys))
            confidence = 'low' if record['form'] == 'surname_only' else 'medium'
            prior = put_credit(eid, pid, role, 'page', confidence, method, asin)
            link_stats[method] += 1
            if prior == 'imdb':
                link_stats['merged_imdb'] += 1
            elif prior == 'page':
                link_stats['merged_page'] += 1
            person_alias[(pid, record['name'])] = (pid, record['name'], key, 'page', record['form'])
    print('  人物 %d 个（IMDb %d / 仅页面 %d），人物边 %d 条'
          % (len(person), sum(1 for p in person.values() if p['source'] == 'imdb'),
             sum(1 for p in person.values() if p['source'] == 'page'),
             len(entity_person)), flush=True)
    print('  页面证据条目 %d 条：同名 %d、词序 %d、断言 %d、独立 %d；'
          '其中并入 IMDb 行 %d 条，页面内部重复 %d 条'
          % (link_stats['unique_name'] + link_stats['token_order'] + link_stats['assertion']
             + link_stats['page_only'], link_stats['unique_name'], link_stats['token_order'],
             link_stats['assertion'], link_stats['page_only'],
             link_stats['merged_imdb'], link_stats['merged_page']), flush=True)

    person_count = Counter()
    has_imdb = Counter()
    for (eid, _pid, _role), row in entity_person.items():
        person_count[eid] += 1
        if 'imdb' in row['sources']:
            has_imdb[eid] = 1
    genre_count = Counter(eid for eid, _g, _s in entity_genre)

    c = sqlite3.connect(temporary)
    try:
        c.executescript('''
          CREATE TABLE genre_dim(
            genre_id TEXT PRIMARY KEY, code TEXT NOT NULL, name_en TEXT NOT NULL,
            name_zh TEXT NOT NULL, parent_id TEXT, definition TEXT NOT NULL,
            scope_note TEXT NOT NULL, status TEXT NOT NULL);
          CREATE TABLE genre_alias(
            source TEXT NOT NULL, raw_value TEXT NOT NULL, genre_ids TEXT NOT NULL,
            disposition TEXT NOT NULL, mapping_type TEXT NOT NULL, note TEXT NOT NULL,
            product_rows INTEGER NOT NULL,
            PRIMARY KEY(source, raw_value));
          CREATE TABLE entity(
            entity_id TEXT PRIMARY KEY, tconst TEXT, size INTEGER NOT NULL,
            method TEXT NOT NULL, confidence TEXT NOT NULL, evidence TEXT NOT NULL,
            representative_asin TEXT NOT NULL, display_title TEXT NOT NULL,
            year INTEGER, year_conflict INTEGER NOT NULL, runtime_minutes REAL,
            imdb_title_type TEXT, genre_count INTEGER NOT NULL,
            person_count INTEGER NOT NULL, has_imdb_credit INTEGER NOT NULL);
          CREATE TABLE entity_product(
            asin TEXT PRIMARY KEY, entity_id TEXT NOT NULL);
          CREATE TABLE product_genre(
            asin TEXT NOT NULL, genre_id TEXT NOT NULL, source TEXT NOT NULL,
            PRIMARY KEY(asin, genre_id, source));
          CREATE TABLE entity_genre(
            entity_id TEXT NOT NULL, genre_id TEXT NOT NULL, source TEXT NOT NULL,
            PRIMARY KEY(entity_id, genre_id, source));
          CREATE TABLE person(
            person_id TEXT PRIMARY KEY, name TEXT NOT NULL, name_key TEXT NOT NULL,
            source TEXT NOT NULL, name_form TEXT NOT NULL, imdb_name_match INTEGER NOT NULL);
          CREATE TABLE person_alias(
            person_id TEXT NOT NULL, raw_name TEXT NOT NULL, name_key TEXT NOT NULL,
            source TEXT NOT NULL, name_form TEXT NOT NULL,
            PRIMARY KEY(person_id, raw_name));
          CREATE TABLE entity_person(
            entity_id TEXT NOT NULL, person_id TEXT NOT NULL, role TEXT NOT NULL,
            sources TEXT NOT NULL, confidence TEXT NOT NULL, link_method TEXT NOT NULL,
            page_link_method TEXT, via_asin TEXT, ordering TEXT, character TEXT,
            PRIMARY KEY(entity_id, person_id, role));
          CREATE TABLE entity_edge(
            asin_a TEXT NOT NULL, asin_b TEXT NOT NULL, layer TEXT NOT NULL,
            decision TEXT NOT NULL, reason TEXT NOT NULL, title_jaro REAL, title_edit REAL,
            director_shared INTEGER, actor_shared INTEGER, runtime_similarity REAL,
            anchored INTEGER NOT NULL);
          CREATE TABLE metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL);
          CREATE INDEX entity_tconst ON entity(tconst);
          CREATE INDEX entity_person_person ON entity_person(person_id);
          CREATE INDEX entity_genre_genre ON entity_genre(genre_id);
          CREATE INDEX product_genre_genre ON product_genre(genre_id);
        ''')
        with c:
            c.executemany('INSERT INTO genre_dim VALUES (?,?,?,?,?,?,?,?)', dim)
            alias_rows = []
            for (source, raw), (gids, disposition, mapping, note) in sorted(alias.items()):
                alias_rows.append((source, raw, ';'.join(gids), disposition, mapping, note,
                                   amazon_used.get(raw, 0)))
            for raw, gid in sorted(amazon_exact.items()):
                alias_rows.append(('amazon', raw, gid, 'genre', 'exact_name',
                                   '与受控词表同名，自动对应', amazon_used.get(raw, 0)))
            for raw, n in sorted(amazon_missed.items()):
                alias_rows.append(('amazon', raw, '', 'unmapped', 'unmapped',
                                   '与受控词表不同名，不猜', n))
            c.executemany('INSERT INTO genre_alias VALUES (?,?,?,?,?,?,?)', alias_rows)
            entity_rows = []
            for eid, ent in entities.items():
                a = attributes[eid]
                entity_rows.append((eid, ent['tconst'], ent['size'], ent['method'],
                                    ent['confidence'], ent['evidence'], ent['representative_asin'],
                                    ent['display_title'], a['year'], a['year_conflict'],
                                    a['runtime'], a['imdb_title_type'], genre_count.get(eid, 0),
                                    person_count.get(eid, 0), has_imdb.get(eid, 0)))
            c.executemany('INSERT INTO entity VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)', entity_rows)
            c.executemany('INSERT INTO entity_product VALUES (?,?)',
                          sorted(product_entity.items()))
            c.executemany('INSERT INTO product_genre VALUES (?,?,?)', product_genre)
            c.executemany('INSERT INTO entity_genre VALUES (?,?,?)', sorted(entity_genre))
            c.executemany('INSERT INTO person VALUES (?,?,?,?,?,?)',
                          [(p['person_id'], p['name'], p['name_key'], p['source'],
                            p['name_form'], p['imdb_name_match'])
                           for p in sorted(person.values(), key=lambda x: x['person_id'])])
            c.executemany('INSERT INTO person_alias VALUES (?,?,?,?,?)',
                          sorted(person_alias.values()))
            ep_rows = []
            for (eid, pid, role), row in entity_person.items():
                ep_rows.append((eid, pid, role,
                                ','.join(s for s in ('imdb', 'page') if s in row['sources']),
                                row['confidence'], row['link_method'],
                                row['page_link_method'], row['via_asin'],
                                row['ordering'], row['character']))
            c.executemany('INSERT INTO entity_person VALUES (?,?,?,?,?,?,?,?,?,?)',
                          sorted(ep_rows,
                                 key=lambda r: tuple('' if x is None else str(x) for x in r)))
            c.executemany('INSERT INTO entity_edge VALUES (?,?,?,?,?,?,?,?,?,?,?)', edges)

            checks = validate(c, movie, dim_ids, product_entity, entities)
            failed = [name for name, ok, _d in checks if not ok]
            if failed:
                raise SystemExit('校验失败: %s' % ', '.join(failed))

            size_dist = dict(c.execute("""SELECT CASE WHEN size=1 THEN '1' WHEN size=2 THEN '2'
                WHEN size<=5 THEN '3-5' WHEN size<=20 THEN '6-20' WHEN size<=100 THEN '21-100'
                ELSE '100+' END, count(*) FROM entity GROUP BY 1"""))
            summary = dict(
                rule=RULE, generated_at=dt.datetime.now(dt.timezone.utc).isoformat(),
                movie_products=len(movie), entities=len(entities),
                entity_confidence=dict(c.execute('SELECT confidence,count(*) FROM entity GROUP BY 1')),
                entity_evidence=dict(c.execute('SELECT evidence,count(*) FROM entity GROUP BY 1')),
                size_distribution=size_dist,
                max_size=c.execute('SELECT max(size) FROM entity').fetchone()[0],
                product_genre=dict(c.execute('SELECT source,count(*) FROM product_genre GROUP BY 1')),
                product_genre_products=dict(c.execute(
                    'SELECT source,count(distinct asin) FROM product_genre GROUP BY 1')),
                product_genre_entities=dict(c.execute(
                    'SELECT source,count(distinct ep.entity_id) FROM product_genre pg '
                    'JOIN entity_product ep ON ep.asin=pg.asin GROUP BY 1')),
                entity_genre_rows=c.execute('SELECT count(*) FROM entity_genre').fetchone()[0],
                entity_genre_entities=c.execute(
                    'SELECT count(distinct entity_id) FROM entity_genre').fetchone()[0],
                entities_with_year=c.execute(
                    'SELECT count(*) FROM entity WHERE year IS NOT NULL').fetchone()[0],
                entities_with_runtime=c.execute(
                    'SELECT count(*) FROM entity WHERE runtime_minutes IS NOT NULL').fetchone()[0],
                entities_with_imdb_title_type=c.execute(
                    'SELECT count(*) FROM entity WHERE imdb_title_type IS NOT NULL').fetchone()[0],
                persons=dict(c.execute('SELECT source,count(*) FROM person GROUP BY 1')),
                person_forms=dict(c.execute('SELECT name_form,count(*) FROM person GROUP BY 1')),
                person_link=dict(c.execute(
                    'SELECT link_method,count(*) FROM entity_person GROUP BY 1')),
                person_link_entities=dict(c.execute(
                    'SELECT link_method,count(distinct entity_id) FROM entity_person '
                    'GROUP BY 1')),
                person_page_link=dict(c.execute(
                    'SELECT page_link_method,count(*) FROM entity_person '
                    'WHERE page_link_method IS NOT NULL GROUP BY 1')),
                person_page_link_entities=dict(c.execute(
                    'SELECT page_link_method,count(distinct entity_id) FROM entity_person '
                    'WHERE page_link_method IS NOT NULL GROUP BY 1')),
                person_sources=dict(c.execute(
                    'SELECT sources,count(*) FROM entity_person GROUP BY 1')),
                person_sources_entities=dict(c.execute(
                    'SELECT sources,count(distinct entity_id) FROM entity_person GROUP BY 1')),
                page_merge=dict(imdb=link_stats['merged_imdb'],
                                page=link_stats['merged_page']),
                entity_person=dict(c.execute(
                    'SELECT sources||\':\'||role,count(*) FROM entity_person GROUP BY 1')),
                entity_person_entities=dict(c.execute(
                    'SELECT sources,count(distinct entity_id) FROM entity_person GROUP BY 1')),
                person_edges=c.execute('SELECT count(*) FROM entity_person').fetchone()[0],
                entities_with_person=c.execute(
                    'SELECT count(distinct entity_id) FROM entity_person').fetchone()[0],
                page_credit_parse=dict(credit_stats),
                amazon_genre_values=dict(total=len(amazon_used) + len(amazon_missed),
                                         mapped=len(amazon_used),
                                         unmapped=len(amazon_missed)),
                imdb_genre_values=len({raw for v in assertions['genres'].values() for raw in v}),
                edges=len(edges),
                checks={name: ok for name, ok, _d in checks},
                rules='类型：IMDb 优先、Amazon 补空缺、冲突留 source；'
                      '人物：三层身份归并（同名键、去重音标点、页面唯一同名并入 IMDb），'
                      '同名对应多人时不合并；同一人同角色多来源合并为一行。',
                caveat='页面署名按格式判定并只用 IMDb 名字表校验；'
                       'surname_only 为低置信度，不代表已确认身份；'
                       'link_method=unique_name/token_order 是名字唯一性推断，'
                       '不是 IMDb 演职员表直接支撑。')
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

    missed_top = amazon_missed.most_common(30)
    lines = ['# 电影关系库覆盖率', '',
             '生成时间：%s' % summary['generated_at'], '',
             '## 总量', '',
             '| 项目 | 数量 |', '| --- | ---: |',
             '| movie 商品 | %d |' % summary['movie_products'],
             '| 实体 | %d |' % summary['entities'],
             '| 类型边（entity_genre） | %d |' % summary['entity_genre_rows'],
             '| 有类型的实体 | %d |' % summary['entity_genre_entities'],
             '| 人物 | %d |' % len(person),
             '| 人物边（entity_person） | %d |' % summary['person_edges'],
             '| 有人物的实体 | %d |' % summary['entities_with_person'],
             '| 版本边 | %d |' % summary['edges'], '',
             '## 类型来源', '',
             '| 来源 | 行数 | 商品 | 实体 |', '| --- | ---: | ---: | ---: |']
    for source in ('imdb', 'amazon'):
        lines.append('| %s | %d | %d | %d |' % (
            source, summary['product_genre'].get(source, 0),
            summary['product_genre_products'].get(source, 0),
            summary['product_genre_entities'].get(source, 0)))
    lines += ['', 'Amazon 类型值共 %d 个，命中 %d 个，未映射 %d 个。未映射值不参与统计：'
              % (summary['amazon_genre_values']['total'], summary['amazon_genre_values']['mapped'],
                 summary['amazon_genre_values']['unmapped']), '',
              '| 未映射原始值 | 商品行 |', '| --- | ---: |']
    for raw, n in missed_top:
        lines.append('| %s | %d |' % (raw.replace('|', '\\|'), n))
    lines += ['', '## 人物来源', '',
              '| sources | 边 | 实体 |', '| --- | ---: | ---: |']
    for sources in ('imdb', 'page', 'imdb,page'):
        lines.append('| %s | %d | %d |' % (
            sources, summary['person_sources'].get(sources, 0),
            summary['person_sources_entities'].get(sources, 0)))
    lines += ['', '人物节点：IMDb %d 个，仅页面 %d 个。'
              % (summary['persons'].get('imdb', 0), summary['persons'].get('page', 0)), '',
              '## 人物身份归并', '',
              '`link_method` 记该关系的最高证据等级；`page_link_method` 单独记页面侧证据，'
              '同一人同角色只有一行。', '',
              '| link_method | 边 | 实体 | 说明 |', '| --- | ---: | ---: | --- |']
    link_notes = [
        ('imdb_credit', 'IMDb 演职员表直接支撑'),
        ('unique_name', '页面名字与本库 IMDb 人物唯一同名'),
        ('token_order', '页面名字与 IMDb 人物同词不同序且唯一'),
        ('page_only', '本库 IMDb 人物中没有对应，保留 p: 节点'),
    ]
    page_notes = [('assertion', '该商品的 IMDb 断言直接给出 nconst')] + link_notes[1:]
    for method, note in link_notes:
        lines.append('| %s | %d | %d | %s |' % (
            method, summary['person_link'].get(method, 0),
            summary['person_link_entities'].get(method, 0), note))
    lines += ['', '`assertion` 不单独占 `link_method`：带断言的页面边都与同实体同角色的 IMDb 边重合，'
                  '合并后记为 `sources=imdb,page`、`link_method=imdb_credit`。', '',
              '| page_link_method | 边 | 实体 | 说明 |', '| --- | ---: | ---: | --- |']
    for method, note in page_notes:
        lines.append('| %s | %d | %d | %s |' % (
            method, summary['person_page_link'].get(method, 0),
            summary['person_page_link_entities'].get(method, 0), note))
    page_total = (summary['page_merge'].get('imdb', 0) + summary['page_merge'].get('page', 0)
                  + summary['person_sources'].get('page', 0))
    lines += ['', '页面证据条目 %d 条（合并前）：%d 条并入已有 IMDb 行，%d 条是同一关系的页面重复，'
                  '%d 条形成仅有页面支撑的边；合并后涉及页面的行共 %d 条'
                  '（`page` %d、`imdb,page` %d）。'
              % (page_total,
                 summary['page_merge'].get('imdb', 0), summary['page_merge'].get('page', 0),
                 summary['person_sources'].get('page', 0),
                 summary['person_sources'].get('page', 0)
                 + summary['person_sources'].get('imdb,page', 0),
                 summary['person_sources'].get('page', 0),
                 summary['person_sources'].get('imdb,page', 0)), '',
              '页面署名解析：byline 换序 %d 条，未拆分行配对成立 %d 条，'
              '配对失败退回姓氏 %d 条，nconst 歧义 %d 条。'
              % (credit_stats['named_reordered'], credit_stats['reordered_hit'],
                 credit_stats['reordered_miss'], credit_stats['ambiguous_nconst']), '',
              '人物形态：' + '，'.join('%s %d' % (k, v)
                                       for k, v in sorted(summary['person_forms'].items())) + '。', '',
              '## 校验', '', '| 校验 | 结果 |', '| --- | --- |']
    for name, ok, detail in checks:
        lines.append('| %s | %s |' % (name, '通过' if ok else '失败'))
    lines += ['', '## 口径说明', '',
              '- `person_id` 以 `nm` 开头的是 IMDb 人物；以 `p:` 开头的是本库 IMDb 人物中'
              '找不到唯一对应的页面名字节点。',
              '- `name_key` 统一为去重音、去标点的名字键，`nm` 与 `p:` 可直接比较。',
              '- `link_method` 说明人物 ID 的来源：`imdb_credit` 是 IMDb 演职员表直接支撑，'
              '`unique_name`、`token_order` 是名字唯一性推断，`page_only` 是独立节点；'
              '`assertion` 只出现在 `page_link_method`，因为这些页面边都与 IMDb 行重合。',
              '- `entity_person` 每个 (实体, 人物, 角色) 只有一行；`sources` 记来源组合'
              '（`imdb`、`page`、`imdb,page`），`page_link_method` 只在有页面证据时非空。',
              '- `sources=imdb,page` 表示 IMDb 演职员表与商品页面各自都支撑该关系，'
              '合并前是两行、合并后仍可区分两侧证据。',
              '- `name_form=surname_only` 的页面人物只有姓氏，置信度为 `low`，下游可按需过滤。',
              '- `entity_genre` 每行只记 `source`；IMDb 支撑记为 `imdb`，仅 Amazon 支撑记为 `amazon`。']
    (output / 'coverage.md').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    return summary


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--products-v8', type=Path,
                        default=TASK / 'output' / 'product_classification_v8_20261130' / 'products_v8.sqlite')
    parser.add_argument('--entities', type=Path,
                        default=TASK / 'output' / 'movie_entities_v8_20261130' / 'movie_entities.sqlite')
    parser.add_argument('--enrichment', type=Path,
                        default=TASK / 'output' / 'imdb_etl_full' / 'enrichment.sqlite')
    parser.add_argument('--lookup', type=Path,
                        default=TASK / 'imdb_enrichment' / 'data' / '20261031' / 'enrichment_full_lookup.sqlite')
    parser.add_argument('--batches', type=Path,
                        default=TASK / 'output' / 'full_v6' / 'batches')
    parser.add_argument('--genre-dim', type=Path,
                        default=TASK / 'data' / 'genre' / 'genre_dim_27.csv')
    parser.add_argument('--genre-alias', type=Path,
                        default=TASK / 'data' / 'genre' / 'genre_alias_amazon_top100.csv')
    args = parser.parse_args()
    print(json.dumps(main(args), ensure_ascii=False, indent=2))
