"""Publish product classification from completed enrichment without editing ETL stores.

Later sources replace earlier evidence by ASIN. Successful IMDb matches receive
the project's movie label; upstream classifications and matching decisions remain
available for provenance. This projection is not an input to entity/review ETL.
"""
import argparse
import csv
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import sqlite3

TASK = Path(__file__).resolve().parents[1]
RULE = 'product-classification-imdb-success-v1'
MATCHED = {'matched_supporting_evidence', 'matched_title_unique'}
CLASSES = {'movie', 'uncertain', 'non_movie', 'series', 'collection',
           'concert_or_other', 'not_applicable'}


def read_source(path):
    """Yield one completed, read-only database snapshot and its provenance."""
    c = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)
    try:
        c.execute('PRAGMA query_only=ON')
        c.execute('BEGIN')
        runs = c.execute('SELECT run_id,total,last_batch FROM etl_run').fetchall()
        if len(runs) != 1:
            raise ValueError('Expected exactly one enrichment run: ' + str(path))
        run_id, total, last = runs[0]
        batches, inputs, matches = c.execute(
            'SELECT count(*),sum(input_rows),sum(matched) FROM batch WHERE run_id=?',
            (run_id,)).fetchone()
        rows = c.execute('SELECT count(*) FROM result WHERE run_id=?', (run_id,)).fetchone()[0]
        if total != rows or inputs != total or last != batches:
            raise ValueError('Source enrichment is incomplete: ' + str(path))
        metadata = dict(database=path.parent.name + '/' + path.name,
                        run_id=run_id, total=total, last_batch=last,
                        matched=matches, replaced_rows=0)
        digest = hashlib.sha256()

        def records():
            for seq, asin, status, tconst, payload in c.execute(
                    'SELECT seq,asin,status,tconst,payload FROM result WHERE run_id=? ORDER BY seq',
                    (run_id,)):
                digest.update(json.dumps([seq, asin, status, tconst, payload],
                                         ensure_ascii=False, separators=(',', ':')).encode('utf-8'))
                digest.update(b'\n')
                p = json.loads(payload)
                if (p['seq'], p['asin'], p['status'], p['tconst'], p['run_id']) != (
                        seq, asin, status, tconst, run_id):
                    raise ValueError('Result columns and payload disagree')
                if (status in MATCHED) != bool(tconst) or p['upstream_class'] not in CLASSES:
                    raise ValueError('Invalid match identity or content class')
                # The existing scope accepts only movie/uncertain. Fail rather
                # than silently erasing a new special-form classification.
                if status in MATCHED and p['upstream_class'] not in {'movie', 'uncertain'}:
                    raise ValueError('Matched special form requires explicit policy review')
                yield p
            metadata['result_sha256'] = digest.hexdigest()

        yield metadata, records()
    finally:
        c.close()


def build(sources, output):
    output.mkdir(parents=True, exist_ok=True)
    target = output / 'products.sqlite'
    temporary = output / 'products.building.sqlite'
    if temporary.exists():
        raise ValueError('Unfinished output exists; inspect before rebuilding: ' + str(temporary))
    c = sqlite3.connect(temporary)
    metadata = []
    try:
        c.executescript('''
          CREATE TABLE product_classification(
            asin TEXT PRIMARY KEY, seq INTEGER NOT NULL UNIQUE,
            original_full_content_class TEXT NOT NULL,
            upstream_content_class TEXT NOT NULL, content_class TEXT NOT NULL,
            classification_reason TEXT NOT NULL, match_status TEXT NOT NULL,
            match_reason TEXT NOT NULL, tconst TEXT, page_status TEXT NOT NULL,
            evidence_id INTEGER, source_sha256 TEXT, source_database TEXT NOT NULL,
            source_run_id TEXT NOT NULL, classification_rule TEXT NOT NULL);
          CREATE TABLE metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL);
        ''')
        with c:
            for source_no, path in enumerate(sources):
                for info, records in read_source(path):
                    for p in records:
                        old = c.execute('SELECT seq,original_full_content_class FROM product_classification WHERE asin=?',
                                        (p['asin'],)).fetchone() if source_no else None
                        if source_no and (old is None or old[0] != p['seq']):
                            raise ValueError('Incremental ASIN/seq is not in the full source')
                        original = old[1] if old else p['upstream_class']
                        matched = p['status'] in MATCHED
                        row = (p['asin'], p['seq'], original, p['upstream_class'],
                               'movie' if matched else p['upstream_class'],
                               'imdb_rule_match' if matched else 'upstream_class_preserved',
                               p['status'], p['reason'], p['tconst'], p['page_status'],
                               p['amazon_source'].get('evidence_id'), p['amazon_source'].get('sha256'),
                               info['database'], p['run_id'], RULE)
                        if old:
                            c.execute('DELETE FROM product_classification WHERE asin=?', (p['asin'],))
                            info['replaced_rows'] += 1
                        c.execute('INSERT INTO product_classification VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)', row)
                    metadata.append(info)
            total = c.execute('SELECT count(*) FROM product_classification').fetchone()[0]
            if total != metadata[0]['total']:
                raise ValueError('Product count does not conserve')
            def counts(field):
                return dict(c.execute(f'SELECT {field},count(*) FROM product_classification GROUP BY {field}'))
            valid = c.execute("SELECT count(*) FROM product_classification WHERE page_status='valid_product'").fetchone()[0]
            promoted = c.execute("SELECT count(*) FROM product_classification WHERE upstream_content_class='uncertain' AND content_class='movie'").fetchone()[0]
            matched = c.execute("SELECT count(*) FROM product_classification WHERE classification_reason='imdb_rule_match'").fetchone()[0]
            invalid = c.execute("""SELECT count(*) FROM product_classification
                WHERE (content_class<>upstream_content_class AND NOT
                  (upstream_content_class='uncertain' AND content_class='movie' AND tconst IS NOT NULL
                   AND match_status IN ('matched_supporting_evidence','matched_title_unique')))
                OR (match_status IN ('matched_supporting_evidence','matched_title_unique') AND content_class<>'movie')""").fetchone()[0]
            if invalid:
                raise ValueError('Unexpected classification changes')
            summary = dict(rule=RULE, generated_at=dt.datetime.now(dt.timezone.utc).isoformat(),
                           total=total, valid_products=valid, promoted_uncertain=promoted,
                           matched_products=matched, before=counts('upstream_content_class'),
                           after=counts('content_class'), sources=metadata,
                           downstream_input_changed=False, source_databases_modified=False)
            c.execute('INSERT INTO metadata VALUES (?,?)', ('summary', json.dumps(summary, ensure_ascii=False)))
        if c.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
            raise ValueError('Output integrity check failed')
        with (output / 'products.csv.tmp').open('w', encoding='utf-8-sig', newline='') as f:
            rows = c.execute('SELECT * FROM product_classification ORDER BY seq')
            writer = csv.writer(f)
            writer.writerow([col[0] for col in rows.description])
            writer.writerows(rows)
    finally:
        c.close()
    os.replace(temporary, target)
    os.replace(output / 'products.csv.tmp', output / 'products.csv')
    (output / 'summary.json.tmp').write_text(json.dumps(summary, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    os.replace(output / 'summary.json.tmp', output / 'summary.json')
    return summary


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, action='append', required=True,
                        help='Full database first, then incremental replacements in precedence order')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if any(args.output.resolve() == p.resolve().parent for p in args.source):
        parser.error('Output must be separate from source databases')
    print(json.dumps(build(args.source, args.output), ensure_ascii=False, indent=2))
