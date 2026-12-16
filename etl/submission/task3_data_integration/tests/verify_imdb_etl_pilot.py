"""Verify the completed PDI pilot against the previous independent v5.1 run."""
from collections import Counter
import hashlib
import json
from pathlib import Path
import sqlite3
import sys

TASK = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TASK / 'tools'))
import imdb_etl as etl


def source_key(s):
    return s['file_sha256'], s['native_id'], s['line']


def assertion_key(a):
    return (a['asin'], a['tconst'], a['field_name'], json.dumps(a['normalized_value'], sort_keys=True),
            json.dumps(a['raw_value'], sort_keys=True), a.get('nconst'), a.get('source_role'),
            a.get('source_ordering'), a['field_location'], source_key(a['source']),
            tuple(source_key(s) for s in a['parent_sources']))


def main():
    work = TASK / 'output/imdb_etl_verification'
    with sqlite3.connect(work / 'enrichment.sqlite') as c:
        rows = [json.loads(p) for (p,) in c.execute('SELECT payload FROM result ORDER BY seq')]
        new_assertions = [json.loads(p) for (p,) in c.execute('SELECT payload FROM assertion')]
        counts = {t: c.execute('SELECT count(*) FROM ' + t).fetchone()[0]
                  for t in ['etl_run', 'batch', 'result', 'candidate', 'assertion', 'effective']}
        counts['assertion_id_digest'] = hashlib.sha256('\n'.join(
            r[0] for r in c.execute('SELECT assertion_id FROM assertion ORDER BY assertion_id')).encode()).hexdigest()
        counts['commit_digest'] = hashlib.sha256(json.dumps(c.execute(
            'SELECT batch_no,committed_at FROM batch ORDER BY batch_no').fetchall()).encode()).hexdigest()
        assert c.execute('PRAGMA foreign_key_check').fetchall() == []
        assert c.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
        seconds = c.execute('SELECT sum(match_seconds) FROM batch').fetchone()[0]
    old_rows, old_assertions = [], []
    for i in range(1, 11):
        stem = TASK / 'output/imdb_pilot1000_v5' / f'batch_{i:06d}'
        old_rows += etl.read(str(stem) + '.results.json')
        old_assertions += etl.read(str(stem) + '.assertions.json')
    prior = {r['asin']: r for r in old_rows}
    compare = ['status', 'reason', 'tconst', 'support', 'candidate_count',
               'quality_warnings', 'quality_warning_details', 'amazon_source']
    differences = [r['asin'] for r in rows if any(r[k] != prior[r['asin']][k] for k in compare)]
    assert not differences
    before = Counter(assertion_key(a) for a in old_assertions)
    after = Counter(assertion_key(a) for a in new_assertions)
    assert set(before) == set(after)
    removed = before - after
    assert not (after - before)
    assert sum(removed.values()) == 20 and all(before[k] == 2 and after[k] == 1 for k in removed)
    assert counts == etl.read(work / 'repeat_baseline.json')
    assert counts['result'] == 1000 and counts['batch'] == 10
    assert not (work / 'active.lock').exists()
    report = dict(input_rows=1000, committed_batches=10, statuses=dict(Counter(r['status'] for r in rows)),
                  result_comparison_differences=differences, independent_field_values_and_source_rows_unchanged=True,
                  previous_assertions=len(old_assertions), current_assertions=len(new_assertions),
                  removed_duplicate_actor_assertions=sum(removed.values()),
                  duplicate_actor_products=sorted({k[0] for k in removed}),
                  completed_rerun_counts_ids_and_commit_times_unchanged=True,
                  foreign_keys_and_integrity_ok=True, lock_released=True,
                  measured_match_seconds=round(seconds, 4), database_bytes=(work / 'enrichment.sqlite').stat().st_size,
                  real_full_index_build_tested=False, full_enrichment_started=False,
                  default_user_work_directory_untouched=not (TASK / 'output/imdb_etl_pilot').exists())
    etl.atomic(work / 'verification.json', report)
    print(json.dumps(report, ensure_ascii=False))


if __name__ == '__main__':
    main()
