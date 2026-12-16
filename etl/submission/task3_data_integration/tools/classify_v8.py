"""v8 商品分类后处理：只读 stage3 与既有 IMDb 投影，不改上游库。

与 v6 的差别（规则顺序即优先级）：
  1 page_status 非 valid_product / 2 缺标题 / 3 Prime 类型冲突 /
  4 载体冲突 -> not_applicable
  5 一级类目非 Movies & TV -> non_movie（v6 第 12 条并入此处）
  6 电视证据 -> series（Episode N 仅当 N>=10 才算）
  7 教学或健身 -> non_movie
  8 演唱会 -> concert_or_other
  9 特殊兴趣/体育/健身类目 -> non_movie（v6 为 uncertain）
 10 合集（强包装词，或弱包装词+时长/碟数/年份佐证）-> collection
 11 非电影载体或图书 -> non_movie
 12 明确 movie/primemovie 类型 -> movie
 13 强电影证据 -> movie
 14 Plan B：Movies & TV + 视频载体 -> movie（B1 档，按证据强弱标 high/medium/low）
 15 其余 -> uncertain

Plan B 的置信度（衡量“商品→作品”这条链接的可信度，而非内容类型本身）：
  已获得 IMDb tconst 的商品记为 high，因为作品身份有独立来源支撑
  其余 Plan B 商品：有至少一个内容信号（时长/导演/演员/类型/描述）记 medium，
  只有类目与载体、没有任何内容信号记 low

IMDb 匹配成功的 uncertain 仍按既有投影规则提升为 movie，理由记 imdb_rule_match。
"""
import argparse
import datetime as dt
import json
import os
from pathlib import Path
import re
import sqlite3
import sys

TASK = Path(__file__).resolve().parents[1]
RULE = 'product-classification-v8'
MATCHED = {'matched_supporting_evidence', 'matched_title_unique'}
CLASSES = ('movie', 'uncertain', 'collection', 'series', 'concert_or_other',
           'non_movie', 'not_applicable')
FIELDS = ('category_path', 'media_format', 'product_type_signal', 'run_time',
          'runtime_minutes', 'duration_seconds', 'genres', 'description_excerpt',
          'aplus_excerpt', 'number_of_discs', 'isbn_raw', 'source_title_type',
          'source_entity_type') + tuple(
    'byline_director_%d' % i for i in range(1, 5)) + tuple(
    'byline_actor_%d' % i for i in range(1, 4))

VIDEO = re.compile(r'\b(vhs|dvd|blu-ray|bluray|prime video|digital video)\b')
PRINTED = re.compile(r'\b(paperback|hardcover|audio cd|audio cassette|vinyl|audiobook)\b')
RISK = re.compile(r'special interests|sports|exercise & fitness')
RUNTIME = re.compile(r'(\d+(?:\.\d+)?)\s*(hour|hours|hr|hrs|h|min|mins|minute|minutes)\b', re.I)
PLAIN = re.compile(r'\s*(\d{2,3})\s*')

SERIES_SEASON = re.compile(
    r'\bseason\s+(\d+|one|two|three|four|five|six|seven|eight|nine|ten)\b')
SERIES_MANY = re.compile(r'\b([2-9]|1\d|20)\s+seasons?\b')
SERIES_ORDINAL = re.compile(
    r'\b(first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth)\s+season\b')
SERIES_COMPLETE = re.compile(
    r'\bcomplete\s+(first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth)?\s*seasons?\b')
SERIES_NARRATIVE = re.compile(r'\b(television series|tv series|sitcom|an animated series)\b')
SERIES_SERIAL = re.compile(r'\b(two|three|four|five|six|\d+)[- ]part serial\b')
SERIES_RANGE = re.compile(r'\b(episodes?|eps?\.?)\s*\d+\s*[-\u2013]\s*\d+')
SERIES_EPS = re.compile(r'\beps?\.\s*\d+')
SERIES_EPISODE = re.compile(r'\bepisodes?\s+(\d+)\b')

STRONG_COLLECTION = (
    re.compile(r'\b(double feature|triple feature|trilogy|anthology|megaset)\b'),
    re.compile(r'\b[2-9][- ](?:movie|film)s?\s+(?:set|collection|pack)\b'),
    re.compile(r'\b[2-9][- ]dvd collection\b'),
    re.compile(r'\bbox(?:ed)? set\b'),
    re.compile(r'\bgift ?(set|pack)\b'),
    re.compile(r'\b\d+\s*(?:movie|film)s?\s+(?:pack|collection|set)\b'),
)
STRONG_COLLECTION_NARRATIVE = re.compile(
    r'\b(includes|contains|featuring)\s+\w*\s*(two|three|four|five|six|\d+)\s+(films|movies|features)')
WEAK_COLLECTION = re.compile(r'(?<![-\w])(collection|boxed set|pack|volumes?|vols?\.?)(?![-\w])')

CONCERT_TITLE = re.compile(r'\b(live in concert|concert film|live concert)\b')
CONCERT_NARRATIVE = re.compile(
    r'\b(this concert film|concert dvd|live concert|live performance|concert footage)\b')
CONCERT_GENRE = re.compile(r'music videos?\s*&\s*concerts')

CLEAR_INSTRUCTION = re.compile(
    r'\b(workout|yoga|pilates|aerobics?|fitness|algebra|mathematics|curriculum|instructional|'
    r'lessons?|video study|skills and drills)\b')
SPECIFIC_INSTRUCTION = re.compile(r'\b(pole dancing|softball|golf|guitar|piano|drum)\b')
INSTRUCTOR = re.compile(r'instructors?|coaches?')
TECHNIQUE = re.compile(r'\b(skills|drills|technique|instruction|lessons)\b')
INSTRUCTION_HITS = re.compile(
    r'\b(learners|curriculum|textbook|instructors?|coaches?|instructional|skills|drills|'
    r'techniques|practice|teaching|seminar|lessons)\b')
LEARNER = re.compile(
    r'\b(learners of (english|spanish)|learn (essential|basic|advanced)|learn (how to|to)\s+\w+)')

NARRATIVE_FILM = re.compile(
    r'\b(feature film|motion picture|starring|directed by|the story of|a story of|'
    r'drama|comedy|documentary)\b')
FILM_GENRE = re.compile(
    r'\b(drama|comedy|thriller|horror|romance|western|science fiction|documentary|'
    r'animation|mystery|action|adventure)\b')


def connect():
    sys.path.insert(0, str(TASK.parent / 'task2' / 'scrapy' / 'amazon_pages'))
    from amazon_pages import settings
    from amazon_pages.utils.db import build_dsn
    import psycopg
    from psycopg.rows import dict_row
    conninfo = build_dsn(vars(settings))
    if not conninfo:
        raise SystemExit('未配置 HW1_DB_*，无法连接数据库')
    from psycopg.conninfo import conninfo_to_dict
    address = {}
    if conninfo_to_dict(conninfo).get('host') in ('localhost', '127.0.0.1', '::1'):
        address['hostaddr'] = '127.0.0.1'
    return psycopg.connect(
        conninfo, **address, row_factory=dict_row, connect_timeout=15,
        options='-c default_transaction_read_only=on -c statement_timeout=1800000',
        application_name='classify_v8_readonly')


def resolve_run(conn, run_id=None):
    """Use the run with the most products; refuse ambiguous ties."""
    rows = conn.execute('SELECT run_id,count(*) AS n FROM stage3.product GROUP BY 1 ORDER BY 2 DESC').fetchall()
    if not rows:
        raise SystemExit('stage3.product 为空')
    if run_id:
        chosen = [r for r in rows if r['run_id'] == run_id]
        if not chosen:
            raise SystemExit('指定的 run_id 不存在: ' + run_id)
        return chosen[0]
    if len(rows) > 1 and rows[0]['n'] == rows[1]['n']:
        raise SystemExit('stage3 存在等量运行，请用 --stage3-run 指定')
    return rows[0]


def load_projection(path):
    """Existing IMDb match decision per ASIN, read-only."""
    c = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)
    try:
        c.execute('PRAGMA query_only=ON')
        rows = c.execute('SELECT asin,match_status,tconst,content_class FROM product_classification')
        return {a: (m, t, u) for a, m, t, u in rows}
    finally:
        c.close()


def load_imdb_runtime(path):
    """IMDb runtime only for the multi-work cross-check, never for the main signal."""
    c = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)
    try:
        c.execute('PRAGMA query_only=ON')
        out = {}
        for asin, payload in c.execute(
                "SELECT asin,payload FROM source_assertion WHERE field_name='runtime_minutes'"):
            try:
                value = float(json.loads(payload).get('normalized_value'))
            except (TypeError, ValueError):
                continue
            if 1 <= value <= 20000:
                out[asin] = value
        return out
    finally:
        c.close()


def minutes(run_time, runtime_minutes, duration_seconds):
    if runtime_minutes:
        try:
            value = float(runtime_minutes)
        except ValueError:
            value = None
        if value and 60 <= value <= 20000:
            return value
    if duration_seconds:
        try:
            value = float(duration_seconds) / 60
        except ValueError:
            value = None
        if value and 60 <= value <= 20000:
            return value
    if not run_time:
        return None
    total = 0.0
    found = False
    for number, unit in RUNTIME.findall(run_time):
        total += float(number) * (60 if unit.lower().startswith('h') else 1)
        found = True
    if not found:
        plain = PLAIN.fullmatch(run_time)
        if plain:
            value = float(plain.group(1))
            return value if 60 <= value <= 20000 else None
        return None
    return total if 60 <= total <= 20000 else None


def classify(p, imdb_runtime):
    """Return (class, reason, confidence). Order is the rule order."""
    title = (p['title'] or '').lower()
    types = p['types'].lower()
    cat = (p['category'] or '').lower()
    carrier = (p['media_format'] or '').lower()
    narrative = ((p['description'] or '') + ' ' + (p['aplus'] or '')).lower()
    actors = ' '.join(p['actors']).lower()
    genres = (p['genres'] or '').lower()
    video = bool(VIDEO.search(carrier))
    title_video = bool(re.search(r'\b(vhs|dvd|blu-ray|bluray)\b', title))
    printed = bool(PRINTED.search(carrier))
    movie_cat = 'movies & tv' in cat
    risk = bool(RISK.search(cat))
    runtime = p['runtime']
    has_runtime = runtime is not None
    has_people = bool(p['directors'] or p['actors'])
    has_signal = bool(has_runtime or p['directors'] or p['actors'] or p['genres'] or p['description'])
    strong = (1 if p['directors'] else 0) + (1 if p['actors'] else 0) + \
             (1 if has_runtime else 0) + (1 if p['genres'] else 0)

    episode_high = any(int(m.group(1)) >= 10 for m in SERIES_EPISODE.finditer(title))
    series = bool(
        re.search(r'\|(tvseries|tvseason|tvepisode)\|', types)
        or re.search(r'\bcomplete series\b', title)
        or SERIES_SEASON.search(title)
        or SERIES_MANY.search(title)
        or SERIES_ORDINAL.search(title)
        or SERIES_COMPLETE.search(title)
        or re.search(r'\bset\s+\d+\b', title)
        or SERIES_NARRATIVE.search(narrative)
        or (SERIES_SERIAL.search(narrative) and 'season' in narrative)
        or SERIES_RANGE.search(title)
        or SERIES_EPS.search(title)
        or episode_high)

    years = re.findall(r'\b(?:19|20)\d{2}\b', title)
    strong_collection = (
        any(rx.search(title) for rx in STRONG_COLLECTION)
        or (len(years) >= 2 and '/' in title and 'set' in title)
        or ('collection' in title and STRONG_COLLECTION_NARRATIVE.search(narrative)))
    weak_collection = bool(WEAK_COLLECTION.search(title)) and (
        (runtime is not None and runtime >= 600)
        or (runtime is not None and imdb_runtime.get(p['asin'])
            and runtime >= 2 * imdb_runtime[p['asin']])
        or (p['discs'] is not None and p['discs'] >= 2 and runtime is not None and runtime >= 240)
        or len(years) >= 2)
    collection = strong_collection or weak_collection

    concert = video and (
        'music videos & concerts' in cat
        or CONCERT_TITLE.search(title)
        or ('cds & vinyl' in cat and 'live' in title)
        or (CONCERT_GENRE.search(genres) and CONCERT_NARRATIVE.search(narrative)))

    hits = len(INSTRUCTION_HITS.findall(narrative))
    learner = bool(LEARNER.search(narrative))
    instruction = video and (
        bool(CLEAR_INSTRUCTION.search(title))
        or (bool(SPECIFIC_INSTRUCTION.search(title))
            and (bool(INSTRUCTOR.search(actors + ' ' + narrative))
                 or bool(TECHNIQUE.search(title + ' ' + narrative))))
        or (hits >= 2 and (risk or learner))
        or (risk and learner and hits >= 1))

    carrier_conflict = printed and (title_video or (movie_cat and has_runtime))
    category_conflict = video and ('video games' in cat or ('books' in cat and not instruction))
    narrative_film = bool(NARRATIVE_FILM.search(narrative))
    film_genre = bool(FILM_GENRE.search(genres))

    if p['page_status'] != 'valid_product':
        return 'not_applicable', 'page_not_valid_product', None
    if not title:
        return 'not_applicable', 'missing_title', None
    if '|primetypeconflict|' in types:
        return 'not_applicable', 'conflict:prime_type', None
    if carrier_conflict:
        return 'not_applicable', 'conflict:carrier', None
    if cat and not movie_cat:
        return 'non_movie', 'non_movie_category', None
    if series:
        return 'series', 'tv_series_evidence', None
    if instruction:
        return 'non_movie', 'instructional_or_fitness', None
    if concert:
        return 'concert_or_other', 'music_video', None
    if risk:
        return 'non_movie', 'special_interest_or_sports', None
    if collection:
        return 'collection', 'multi_work_packaging', None
    if category_conflict:
        return 'not_applicable', 'conflict:video_vs_category', None
    if (printed or re.search(r'\|(book|videogame|softwareapplication)\|', types)
            or ('books' in cat and p['isbn'] and not video)):
        return 'non_movie', 'non_film_carrier_or_book', None
    if (re.search(r'\|(movie|primemovie)\|', types)
            and not re.search(r'\|(tvseries|tvseason|tvepisode)\|', types)):
        return 'movie', 'explicit_movie_type', 'high'
    if movie_cat and video and strong >= 2 and has_people and (
            has_runtime or narrative_film or film_genre):
        return 'movie', 'strong_movie_evidence', 'high'
    if movie_cat and video:
        if has_signal:
            return 'movie', 'movie_candidate:category_carrier_and_signal', 'medium'
        return 'movie', 'movie_candidate:category_carrier', 'low'
    return 'uncertain', 'insufficient_evidence', None


def iter_products(conn, run_id):
    """Stream stage3 products joined to their parsed fields, ordered by seq.

    Products whose capture produced no parsed field rows are still emitted, so the
    classification covers the whole stage3 run instead of only parsed pages.
    """
    products = {}
    for row in conn.execute(
            'SELECT seq,asin,normalized_title,content_class,class_reason,page_status '
            'FROM stage3.product WHERE run_id=%s', (run_id,)):
        products[row['seq']] = row
    if not products:
        raise SystemExit('stage3.product 无记录: ' + run_id)
    names = list(FIELDS)
    cursor = conn.execute(
        'SELECT seq,field_name,member_no,coalesce(normalized_value #>> \'{}\',\'\') AS value '
        'FROM stage3.field_value WHERE run_id=%s AND field_name = ANY(%s) '
        'ORDER BY seq,field_name,member_no', (run_id, names))
    pending = next(cursor, None)

    def record(seq, bucket):
        row = products[seq]
        return dict(
            seq=seq, asin=row['asin'], title=row['normalized_title'] or '',
            upstream_class=row['content_class'], upstream_reason=row['class_reason'] or '',
            page_status=row['page_status'] or '',
            category=' > '.join(bucket.get('category_path', [])),
            media_format=', '.join(bucket.get('media_format', [])),
            types='|'.join(bucket.get('product_type_signal', [])
                           + [x for x in (_first(bucket, 'source_title_type'),
                                          _first(bucket, 'source_entity_type')) if x]
                           + (['primemovie'] if _first(bucket, 'source_title_type').lower() == 'movie' else [])),
            genres='|'.join(bucket.get('genres', [])),
            directors=bucket.get('byline_director_1', []),
            actors=bucket.get('byline_actor_1', []),
            description=_first(bucket, 'description_excerpt'),
            aplus=_first(bucket, 'aplus_excerpt'),
            isbn=_first(bucket, 'isbn_raw'),
            discs=_int(_first(bucket, 'number_of_discs')),
            runtime=minutes(_first(bucket, 'run_time'), _first(bucket, 'runtime_minutes'),
                            _first(bucket, 'duration_seconds')))

    for seq in sorted(products):
        bucket = {}
        while pending is not None and pending['seq'] == seq:
            bucket.setdefault(pending['field_name'], []).append(pending['value'])
            pending = next(cursor, None)
        if pending is not None and pending['seq'] < seq:
            raise SystemExit('field_value 排序异常或出现未知 seq: %d' % pending['seq'])
        yield record(seq, bucket)
    if pending is not None:
        raise SystemExit('field_value 存在未知 seq: %d' % pending['seq'])


def _int(value):
    try:
        return int(float(value)) if value not in (None, '') else None
    except (TypeError, ValueError):
        return None


def _first(bucket, name):
    values = bucket.get(name)
    return values[0] if values else ''


def build(args):
    started = dt.datetime.now(dt.timezone.utc)
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    target = output / 'products_v8.sqlite'
    temporary = output / 'products_v8.building.sqlite'
    if temporary.exists():
        raise SystemExit('存在未完成的输出，先检查: ' + str(temporary))
    projection = load_projection(args.products)
    imdb_runtime = load_imdb_runtime(args.integration)
    conn = connect()
    try:
        run = resolve_run(conn, args.stage3_run)
        counts = {c: 0 for c in CLASSES}
        confidences = {c: 0 for c in ('high', 'medium', 'low')}
        reasons = {}
        transitions = {}
        seen = set()
        c = sqlite3.connect(temporary)
        try:
            c.executescript('''
              CREATE TABLE product_v8(
                asin TEXT PRIMARY KEY, seq INTEGER NOT NULL UNIQUE, title TEXT NOT NULL,
                page_status TEXT NOT NULL, upstream_class TEXT NOT NULL,
                upstream_reason TEXT NOT NULL, v8_class TEXT NOT NULL, v8_reason TEXT NOT NULL,
                v8_confidence TEXT, imdb_match_status TEXT, tconst TEXT,
                has_signal INTEGER NOT NULL, category_l1 TEXT NOT NULL,
                category_path TEXT NOT NULL, media_format TEXT NOT NULL,
                runtime_minutes REAL, director_count INTEGER NOT NULL,
                actor_count INTEGER NOT NULL, genre_count INTEGER NOT NULL,
                classification_rule TEXT NOT NULL);
              CREATE INDEX product_v8_class ON product_v8(v8_class);
              CREATE TABLE metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL);
            ''')
            with c:
                n = 0
                for p in iter_products(conn, run['run_id']):
                    seen.add(p['seq'])
                    cls, reason, confidence = classify(p, imdb_runtime)
                    match_status, tconst, _ = projection.get(p['asin'], ('', None, ''))
                    if cls == 'uncertain' and match_status in MATCHED:
                        cls, reason, confidence = 'movie', 'imdb_rule_match', 'high'
                    elif cls == 'movie' and tconst and confidence != 'high':
                        confidence = 'high'
                    counts[cls] += 1
                    if confidence:
                        confidences[confidence] += 1
                    reasons[reason] = reasons.get(reason, 0) + 1
                    key = (p['upstream_class'], cls)
                    transitions[key] = transitions.get(key, 0) + 1
                    has_signal = int(bool(
                        p['runtime'] is not None or p['directors'] or p['actors']
                        or p['genres'] or p['description']))
                    c.execute(
                        'INSERT INTO product_v8 VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                        (p['asin'], p['seq'], p['title'], p['page_status'], p['upstream_class'],
                         p['upstream_reason'], cls, reason, confidence, match_status, tconst,
                         has_signal, (p['category'].split(' > ')[0] if p['category'] else ''),
                         p['category'], p['media_format'], p['runtime'],
                         len(p['directors']), len(p['actors']),
                         len([x for x in p['genres'].split('|') if x]), RULE))
                    n += 1
                    if n % 20000 == 0:
                        print('  已分类 %d / %d' % (n, run['n']), flush=True)
                total = c.execute('SELECT count(*) FROM product_v8').fetchone()[0]
                if total != run['n'] or len(seen) != total:
                    raise SystemExit('商品数不守恒: %d / %d' % (total, run['n']))
                if sum(counts.values()) != total:
                    raise SystemExit('分类计数不守恒')
                bad = c.execute("""SELECT count(*) FROM product_v8
                    WHERE v8_class='movie' AND v8_confidence IS NULL""").fetchone()[0]
                if bad:
                    raise SystemExit('movie 缺少置信度: %d' % bad)
                summary = dict(
                    rule=RULE, generated_at=dt.datetime.now(dt.timezone.utc).isoformat(),
                    seconds=round((dt.datetime.now(dt.timezone.utc) - started).total_seconds(), 1),
                    stage3_run=run['run_id'], stage3_total=run['n'],
                    total=total, classes=counts, confidence=confidences,
                    reasons=dict(sorted(reasons.items(), key=lambda kv: -kv[1])),
                    transitions={'%s->%s' % k: v for k, v in sorted(
                        transitions.items(), key=lambda kv: -kv[1])},
                    imdb_matched=int(sum(1 for a in projection if projection[a][0] in MATCHED)),
                    imdb_runtime_available=len(imdb_runtime),
                    downstream_input_changed=False, source_databases_modified=False)
                c.execute('INSERT INTO metadata VALUES (?,?)',
                          ('summary', json.dumps(summary, ensure_ascii=False)))
            if c.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
                raise SystemExit('输出完整性检查失败')
        finally:
            c.close()
    finally:
        conn.close()
    os.replace(temporary, target)
    (output / 'summary.json.tmp').write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    os.replace(output / 'summary.json.tmp', output / 'summary.json')
    return summary


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True, help='输出目录')
    parser.add_argument('--stage3-run', help='stage3 run_id，缺省取商品数最多的一次')
    parser.add_argument('--products', type=Path,
                        default=TASK / 'output' / 'product_classification_final_20261105' / 'products.sqlite')
    parser.add_argument('--integration', type=Path,
                        default=TASK / 'output' / 'merge_extract_20261201' / 'merge_extract.sqlite',
                        help='合并库导出包（只含 IMDb 片长断言）')
    args = parser.parse_args()
    print(json.dumps(build(args), ensure_ascii=False, indent=2))
