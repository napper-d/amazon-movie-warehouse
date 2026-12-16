#!/usr/bin/env python3
"""导出可共享的精简交付库：商品、评论、电影实体、类型与人物。

只读上游 v8 分类库、v8 关系库和评论清洗库，写出一个独立的 SQLite：
- 去掉批次、质量、审计、映射中间表；
- 评论只保留 1,916,021 条独立评论，展开为评分、日期、摘要、正文等业务字段；
- 不发布构建期的相似度边与别名映射表。
"""
import argparse
import datetime as dt
import hashlib
import json
import os
import sqlite3
import zlib
from pathlib import Path

TASK = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = TASK.parent / '交付数据包_20261202'

PRODUCTS = TASK / 'output' / 'product_classification_v8_20261130' / 'products_v8.sqlite'
GRAPH = TASK / 'output' / 'movie_graph_v8_20261201' / 'movie_graph.sqlite'
REVIEWS = TASK / 'output' / 'review_clean_v2_full' / 'reviews.sqlite'

SCHEMA = '''
CREATE TABLE product(
  asin TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  page_status TEXT NOT NULL,
  v8_class TEXT NOT NULL,
  v8_confidence TEXT,
  category_l1 TEXT,
  category_path TEXT,
  media_format TEXT,
  runtime_minutes REAL,
  tconst TEXT,
  imdb_match_status TEXT NOT NULL,
  director_count INTEGER NOT NULL,
  actor_count INTEGER NOT NULL,
  genre_count INTEGER NOT NULL);

CREATE TABLE review(
  review_id INTEGER PRIMARY KEY,
  asin TEXT NOT NULL,
  reviewer_id TEXT NOT NULL,
  profile_name TEXT,
  rating REAL,
  review_date TEXT,
  summary TEXT NOT NULL,
  body TEXT NOT NULL,
  helpful_yes INTEGER,
  helpful_total INTEGER,
  duplicate_count INTEGER NOT NULL);

CREATE TABLE entity(
  entity_id TEXT PRIMARY KEY,
  tconst TEXT,
  size INTEGER NOT NULL,
  method TEXT NOT NULL,
  confidence TEXT NOT NULL,
  representative_asin TEXT NOT NULL,
  display_title TEXT NOT NULL,
  year INTEGER,
  year_conflict INTEGER NOT NULL,
  runtime_minutes REAL,
  imdb_title_type TEXT,
  genre_count INTEGER NOT NULL,
  person_count INTEGER NOT NULL,
  has_imdb_credit INTEGER NOT NULL);

CREATE TABLE entity_product(
  asin TEXT PRIMARY KEY,
  entity_id TEXT NOT NULL);

CREATE TABLE genre_dim(
  genre_id TEXT PRIMARY KEY,
  code TEXT NOT NULL,
  name_en TEXT NOT NULL,
  name_zh TEXT NOT NULL,
  parent_id TEXT,
  definition TEXT NOT NULL,
  scope_note TEXT NOT NULL,
  status TEXT NOT NULL);

CREATE TABLE product_genre(
  asin TEXT NOT NULL,
  genre_id TEXT NOT NULL,
  source TEXT NOT NULL,
  PRIMARY KEY(asin, genre_id, source));

CREATE TABLE entity_genre(
  entity_id TEXT NOT NULL,
  genre_id TEXT NOT NULL,
  source TEXT NOT NULL,
  PRIMARY KEY(entity_id, genre_id, source));

CREATE TABLE person(
  person_id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  name_key TEXT NOT NULL,
  source TEXT NOT NULL,
  name_form TEXT NOT NULL,
  imdb_name_match INTEGER NOT NULL);

CREATE TABLE person_alias(
  person_id TEXT NOT NULL,
  raw_name TEXT NOT NULL,
  name_key TEXT NOT NULL,
  source TEXT NOT NULL,
  name_form TEXT NOT NULL,
  PRIMARY KEY(person_id, raw_name));

CREATE TABLE entity_person(
  entity_id TEXT NOT NULL,
  person_id TEXT NOT NULL,
  role TEXT NOT NULL,
  sources TEXT NOT NULL,
  confidence TEXT NOT NULL,
  link_method TEXT NOT NULL,
  page_link_method TEXT,
  via_asin TEXT,
  ordering TEXT,
  character TEXT,
  PRIMARY KEY(entity_id, person_id, role));

CREATE TABLE metadata(
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL);

CREATE INDEX review_asin ON review(asin);
CREATE INDEX entity_product_entity ON entity_product(entity_id);
CREATE INDEX product_genre_genre ON product_genre(genre_id);
CREATE INDEX entity_genre_genre ON entity_genre(genre_id);
CREATE INDEX entity_person_person ON entity_person(person_id);
CREATE INDEX person_name_key ON person(name_key);
'''


def read_only(path):
    return sqlite3.connect('file:' + str(path).replace('\\', '/') + '?mode=ro', uri=True)


def copy_tables(target, products, graph):
    target.execute("ATTACH DATABASE ? AS src", (str(products),))
    target.execute('''
        INSERT INTO product
        SELECT asin, coalesce(title,''), page_status, v8_class, v8_confidence,
               category_l1, category_path, media_format, runtime_minutes, tconst,
               imdb_match_status, director_count, actor_count, genre_count
          FROM src.product_v8''')
    target.commit()
    target.execute('DETACH DATABASE src')

    target.execute("ATTACH DATABASE ? AS src", (str(graph),))
    for sql in (
        '''INSERT INTO entity
           SELECT entity_id, tconst, size, method, confidence, representative_asin,
                  display_title, year, year_conflict, runtime_minutes, imdb_title_type,
                  genre_count, person_count, has_imdb_credit FROM src.entity''',
        'INSERT INTO entity_product SELECT asin, entity_id FROM src.entity_product',
        'INSERT INTO genre_dim SELECT * FROM src.genre_dim',
        'INSERT INTO product_genre SELECT asin, genre_id, source FROM src.product_genre',
        'INSERT INTO entity_genre SELECT entity_id, genre_id, source FROM src.entity_genre',
        '''INSERT INTO person
           SELECT person_id, name, name_key, source, name_form, imdb_name_match FROM src.person''',
        '''INSERT INTO person_alias
           SELECT person_id, raw_name, name_key, source, name_form FROM src.person_alias''',
        '''INSERT INTO entity_person
           SELECT entity_id, person_id, role, sources, confidence, link_method,
                  page_link_method, via_asin, ordering, character FROM src.entity_person''',
    ):
        target.execute(sql)
    target.commit()
    target.execute('DETACH DATABASE src')


def export_reviews(target, source_path, batch=2000):
    source = read_only(source_path)
    source.execute('CREATE TEMP TABLE rep AS '
                   'SELECT representative_row AS rid, count(*) AS n '
                   'FROM review_mapping GROUP BY 1')
    source.execute('CREATE INDEX rep_rid ON rep(rid)')
    rows = source.execute(
        'SELECT r.source_row_num, r.asin, r.clean_z, r.raw_z, rep.n '
        'FROM review r JOIN temp.rep rep ON rep.rid = r.source_row_num')
    sql = ('INSERT INTO review VALUES (?,?,?,?,?,?,?,?,?,?,?)')
    buffer = []
    done = 0
    missing = {'date': 0, 'rating': 0}
    for row_id, asin, clean_z, raw_z, dup in rows:
        raw = json.loads(zlib.decompress(raw_z))
        if clean_z is None:
            summary = raw.get('review_summary') or ''
            body = raw.get('review_text') or ''
        else:
            clean = json.loads(zlib.decompress(clean_z))
            if isinstance(clean, list) and len(clean) >= 2:
                summary, body = clean[0] or '', clean[1] or ''
            else:
                summary = raw.get('review_summary') or ''
                body = raw.get('review_text') or ''
        epoch = raw.get('review_time_epoch')
        score = raw.get('review_score')
        if epoch in (None, ''):
            missing['date'] += 1
            review_date = None
        else:
            review_date = dt.datetime.fromtimestamp(
                int(epoch), dt.timezone.utc).strftime('%Y-%m-%d')
        if score in (None, ''):
            missing['rating'] += 1
            rating = None
        else:
            rating = float(score)
        buffer.append((
            row_id, asin, raw.get('reviewer_id') or '', raw.get('profile_name') or '',
            rating, review_date, summary, body,
            raw.get('helpfulness_numerator'), raw.get('helpfulness_denominator'),
            dup))
        if len(buffer) >= batch:
            target.executemany(sql, buffer)
            done += len(buffer)
            buffer.clear()
            if done % 200000 == 0:
                print('  评论 %d / 1,916,021' % done, flush=True)
    if buffer:
        target.executemany(sql, buffer)
        done += len(buffer)
    source.close()
    if missing['date'] or missing['rating']:
        print('  缺日期 %d 条、缺评分 %d 条' % (missing['date'], missing['rating']), flush=True)
    return done


def file_sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=True)
    target_path = out / '电影数据交付包.sqlite'
    temporary = out / '电影数据交付包.building.sqlite'
    if temporary.exists():
        raise SystemExit('存在未完成的临时文件，先确认后删除: ' + str(temporary))

    started = dt.datetime.now(dt.timezone.utc)
    print('建表…', flush=True)
    c = sqlite3.connect(temporary)
    try:
        c.execute('PRAGMA page_size=8192')
        c.execute('PRAGMA journal_mode=OFF')
        c.execute('PRAGMA synchronous=OFF')
        c.execute('PRAGMA temp_store=MEMORY')
        c.executescript(SCHEMA)
        print('复制商品、实体、类型、人物…', flush=True)
        copy_tables(c, PRODUCTS, GRAPH)
        print('展开评论…', flush=True)
        reviews = export_reviews(c, REVIEWS)

        counts = {
            table: c.execute('SELECT count(*) FROM "%s"' % table).fetchone()[0]
            for table in ('product', 'review', 'entity', 'entity_product', 'genre_dim',
                          'product_genre', 'entity_genre', 'person', 'person_alias',
                          'entity_person')
        }
        meta = {
            'package': 'movie-data-share',
            'generated_at': started.isoformat(),
            'product_classification': 'product_classification_v8_20261130',
            'movie_graph': 'movie_graph_v8_20261201',
            'review_clean': 'review_clean_v2_full',
            'review_identity': '用户、时间、摘要、正文四元组全局去重后的独立评论',
            'source_rows': 7911684,
            'review_rows': reviews,
            'counts': counts,
        }
        c.executemany('INSERT INTO metadata VALUES (?,?)',
                      [(k, json.dumps(v, ensure_ascii=False) if not isinstance(v, str) else v)
                       for k, v in meta.items()])
        c.commit()
        print('整理文件…', flush=True)
        c.execute('VACUUM')
        if c.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
            raise SystemExit('完整性检查失败')
        c.close()
        c = None
        os.replace(temporary, target_path)
    finally:
        if c is not None:
            c.close()

    size = target_path.stat().st_size
    report = {
        'file': target_path.name,
        'bytes': size,
        'mb': round(size / 1048576, 1),
        'sha256': file_sha256(target_path),
        'generated_at': meta['generated_at'],
        'counts': meta['counts'],
        'source_rows': meta['source_rows'],
        'review_rows': meta['review_rows'],
    }
    (out / '校验信息.json').write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
