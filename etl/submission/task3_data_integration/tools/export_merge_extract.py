"""Export the still-useful parts of the merge database into a compact extract.

The v8 classification and entity build supersede the merge database's movie
grouping.  What is not reproducible cheaply is the person identity resolution,
the split credit rows and the per-product attributes.  This script copies those
into a small standalone SQLite file and keeps the old grouping only as legacy
tables for traceability.

The exported `product` and `source_assertion` tables keep the same column shape
the two v8 scripts read, so only their default path has to change.
"""
import argparse
import json
import os
import sqlite3
import time
from pathlib import Path

TASK = Path(__file__).resolve().parents[1]

PRODUCT_KEYS = ('asin', 'raw_title', 'title', 'original_title', 'year', 'runtime',
                'directors', 'actors', 'imdb_title_type', 'content_class',
                'page_status', 'enrichment_status', 'identity_flags',
                'evidence_id', 'source_sha256')

SCHEMA = """
CREATE TABLE product(asin TEXT PRIMARY KEY, payload TEXT NOT NULL);
CREATE TABLE source_assertion(asin TEXT NOT NULL, field_name TEXT NOT NULL,
                              payload TEXT NOT NULL);
CREATE TABLE person(person_id TEXT PRIMARY KEY, representative_credit TEXT,
                    human_verified INTEGER NOT NULL DEFAULT 0);
CREATE TABLE person_alias(credit_id TEXT NOT NULL, person_id TEXT NOT NULL,
                          raw_name TEXT NOT NULL);
CREATE TABLE person_group(cid TEXT PRIMARY KEY, person_id TEXT,
                          status TEXT);
CREATE TABLE credit(order_no INTEGER, cid TEXT PRIMARY KEY, asin TEXT NOT NULL,
                    name TEXT, name_key TEXT, given TEXT, family TEXT,
                    role TEXT, ordinal INTEGER, proposed_work TEXT);
CREATE TABLE movie_legacy(movie_id TEXT PRIMARY KEY, representative_asin TEXT,
                          display_title TEXT, identity_status TEXT);
CREATE TABLE product_movie_legacy(asin TEXT, movie_id TEXT, relation_type TEXT,
                                  member_no INTEGER, status TEXT);
CREATE TABLE movie_person_legacy(movie_id TEXT, person_id TEXT, role TEXT);
CREATE TABLE metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def connect(path, readonly=True):
    uri = path.resolve().as_uri()
    if readonly:
        uri += '?mode=ro'
    conn = sqlite3.connect(uri, uri=True, timeout=900)
    if readonly:
        conn.execute('PRAGMA query_only=ON')
    return conn


def rows(conn, sql, batch=20000):
    cur = conn.execute(sql)
    while True:
        chunk = cur.fetchmany(batch)
        if not chunk:
            return
        yield from chunk


def copy_simple(src, dst, name, sql, columns, progress=None):
    total = 0
    dst.execute('DELETE FROM ' + name)
    dst.execute('BEGIN')
    mark = ','.join('?' * len(columns))
    for row in rows(src, sql):
        dst.execute('INSERT INTO ' + name + ' VALUES (' + mark + ')', row)
        total += 1
        if progress and total % progress == 0:
            print('  %-18s %d' % (name, total), flush=True)
    dst.execute('COMMIT')
    return total


def export(source, output):
    started = time.time()
    output.mkdir(parents=True, exist_ok=True)
    target = output / 'merge_extract.sqlite'
    temporary = output / 'merge_extract.building.sqlite'
    if temporary.exists():
        temporary.unlink()

    src = connect(source)
    dst = sqlite3.connect(str(temporary), isolation_level=None)
    try:
        dst.executescript(SCHEMA)
        counts = {}

        # Product attributes: keep only the fields the v8 scripts read.
        total = 0
        dst.execute('BEGIN')
        for asin, payload in rows(src, 'SELECT asin,payload FROM product'):
            data = json.loads(payload)
            slim = {k: data.get(k) for k in PRODUCT_KEYS}
            slim['asin'] = asin
            dst.execute('INSERT INTO product VALUES (?,?)',
                        (asin, json.dumps(slim, ensure_ascii=False, separators=(',', ':'))))
            total += 1
            if total % 50000 == 0:
                print('  product            %d' % total, flush=True)
        dst.execute('COMMIT')
        counts['product'] = total

        # IMDb runtime assertions, reduced to the one value the classifier uses.
        dst.execute('BEGIN')
        total = 0
        for asin, payload in rows(src, "SELECT asin,payload FROM source_assertion "
                                       "WHERE field_name='runtime_minutes'"):
            try:
                value = json.loads(payload).get('normalized_value')
            except (TypeError, ValueError):
                continue
            if value is None:
                continue
            dst.execute('INSERT INTO source_assertion VALUES (?,?,?)',
                        (asin, 'runtime_minutes',
                         json.dumps({'normalized_value': value}, ensure_ascii=False)))
            total += 1
        dst.execute('COMMIT')
        counts['source_assertion'] = total

        counts['person'] = copy_simple(
            src, dst, 'person',
            'SELECT person_id,representative_credit,human_verified FROM person',
            ('person_id', 'representative_credit', 'human_verified'))
        counts['person_alias'] = copy_simple(
            src, dst, 'person_alias',
            'SELECT credit_id,person_id,raw_name FROM person_alias',
            ('credit_id', 'person_id', 'raw_name'))
        counts['person_group'] = copy_simple(
            src, dst, 'person_group',
            'SELECT cid,person_id,status FROM person_group',
            ('cid', 'person_id', 'status'))
        counts['movie_legacy'] = copy_simple(
            src, dst, 'movie_legacy',
            'SELECT movie_id,representative_asin,display_title,identity_status FROM movie',
            ('movie_id', 'representative_asin', 'display_title', 'identity_status'))
        counts['product_movie_legacy'] = copy_simple(
            src, dst, 'product_movie_legacy',
            'SELECT asin,movie_id,relation_type,member_no,status FROM product_movie',
            ('asin', 'movie_id', 'relation_type', 'member_no', 'status'))
        counts['movie_person_legacy'] = copy_simple(
            src, dst, 'movie_person_legacy',
            'SELECT movie_id,person_id,role FROM movie_person',
            ('movie_id', 'person_id', 'role'))

        # Credits: split payload into columns instead of copying the JSON.
        dst.execute('BEGIN')
        total = 0
        for order_no, cid, asin, name_key, family, payload in rows(
                src, 'SELECT order_no,cid,asin,name_key,family,payload FROM credit'):
            try:
                data = json.loads(payload)
            except (TypeError, ValueError):
                data = {}
            dst.execute('INSERT INTO credit VALUES (?,?,?,?,?,?,?,?,?,?)',
                        (order_no, cid, asin, data.get('name'), name_key,
                         data.get('given'), family, data.get('role'),
                         data.get('ordinal'), data.get('proposed_work')))
            total += 1
            if total % 50000 == 0:
                print('  credit             %d' % total, flush=True)
        dst.execute('COMMIT')
        counts['credit'] = total

        # Structural checks before the rename.
        checks = {
            'person_without_group': dst.execute(
                'SELECT count(*) FROM person WHERE person_id NOT IN '
                '(SELECT person_id FROM person_group)').fetchone()[0],
            'group_without_person': dst.execute(
                'SELECT count(*) FROM person_group WHERE person_id IS NOT NULL AND person_id NOT IN '
                '(SELECT person_id FROM person)').fetchone()[0],
            'credit_without_group': dst.execute(
                'SELECT count(*) FROM credit WHERE cid NOT IN '
                '(SELECT cid FROM person_group)').fetchone()[0],
        }
        for key, value in checks.items():
            if value:
                raise SystemExit('引用检查失败 %s=%d' % (key, value))

        meta = {
            'rule': 'merge-extract-v1',
            'created_at': time.strftime('%Y-%m-%dT%H:%M:%S%z'),
            'source': str(source),
            'source_bytes': source.stat().st_size,
            'source_mtime': time.strftime('%Y-%m-%dT%H:%M:%S',
                                          time.localtime(source.stat().st_mtime)),
            'seconds': round(time.time() - started, 1),
            'counts': counts,
            'checks': checks,
            'note': 'movie_legacy/product_movie_legacy/movie_person_legacy 仅作追溯，'
                    '当前口径以 v8 实体为准',
        }
        dst.execute('BEGIN')
        for key, value in meta.items():
            dst.execute('INSERT INTO metadata VALUES (?,?)',
                        (key, json.dumps(value, ensure_ascii=False)))
        dst.execute('COMMIT')
        dst.execute('ANALYZE')
        dst.commit()
        dst.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        dst.execute('VACUUM')
        dst.execute('PRAGMA journal_mode=DELETE')
        dst.commit()
        dst.execute('PRAGMA integrity_check').fetchone()
        if dst.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            raise SystemExit('integrity_check 失败')
    finally:
        dst.close()
        src.close()

    os.replace(temporary, target)
    print('导出完成: %s' % target)
    print('体积 %.1f MB，耗时 %.1f 秒' % (target.stat().st_size / 1e6, time.time() - started))
    for key, value in counts.items():
        print('  %-22s %d' % (key, value))
    return target


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--integration', type=Path,
                        default=TASK / 'output' / 'entity_merge_incremental_20261105' / 'integration.sqlite')
    parser.add_argument('--output', type=Path,
                        default=TASK / 'output' / 'merge_extract_20261201')
    args = parser.parse_args()
    if not args.integration.exists():
        raise SystemExit('找不到合并库: %s' % args.integration)
    export(args.integration, args.output)


if __name__ == '__main__':
    main()
