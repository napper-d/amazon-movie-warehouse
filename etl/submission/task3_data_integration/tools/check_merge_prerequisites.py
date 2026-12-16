"""Read-only completion gate for the enrichment run preceding integration."""
import argparse
import datetime
import json
from pathlib import Path
import sqlite3


DEFAULT_WORK = Path(__file__).resolve().parents[1] / 'output/imdb_etl_full'


def check(work):
    work = Path(work).resolve()
    manifest = json.loads((work / 'manifest.json').read_text(encoding='utf-8'))
    connection = sqlite3.connect((work / 'enrichment.sqlite').as_uri() + '?mode=ro',
                                uri=True, timeout=5)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute('BEGIN')
        runs = connection.execute('SELECT run_id,total,last_batch FROM etl_run').fetchall()
        if len(runs) != 1:
            raise ValueError('Expected exactly one enrichment run')
        run = dict(runs[0])
        batches = [dict(r) for r in connection.execute(
            'SELECT batch_no,input_rows,assertion_count FROM batch WHERE run_id=? ORDER BY batch_no',
            (run['run_id'],))]
        counts = {table: connection.execute(
            f'SELECT count(*) FROM {table} WHERE run_id=?', (run['run_id'],)).fetchone()[0]
            for table in ('result', 'candidate', 'effective', 'assertion')}
        problems = []
        if run['run_id'] != manifest['run_id'] or run['total'] != manifest['total']:
            problems.append('run_or_total_differs_from_frozen_manifest')
        planned = manifest['batches']
        if sum(b['rows'] for b in planned) != run['total']:
            problems.append('frozen_manifest_rows_do_not_equal_total')
        if [b['batch_no'] for b in batches] != list(range(1, run['last_batch'] + 1)):
            problems.append('committed_batches_are_not_a_contiguous_prefix')
        if len(batches) > len(planned) or any(
                b['input_rows'] != p['rows'] or b['batch_no'] != p['batch']
                for b, p in zip(batches, planned)):
            problems.append('committed_batches_differ_from_frozen_manifest')
        processed = sum(b['input_rows'] for b in batches)
        if any(counts[t] != processed for t in ('result', 'candidate', 'effective')):
            problems.append('product_result_candidate_effective_counts_differ')
        if counts['assertion'] != sum(b['assertion_count'] for b in batches):
            problems.append('assertion_count_differs_from_batch_totals')
        complete = run['last_batch'] == len(planned) and processed == run['total']
        state = 'inconsistent' if problems else 'ready' if complete else 'enrichment_incomplete'
        return dict(checked_at=datetime.datetime.now(datetime.timezone.utc).isoformat(),
                    state=state, integration_allowed=state == 'ready',
                    prerequisite='complete_frozen_enrichment_run_before_integration',
                    run_id=run['run_id'], total=run['total'], processed=processed,
                    remaining=run['total'] - processed, last_batch=run['last_batch'],
                    expected_batches=len(planned), committed_counts=counts, problems=problems,
                    note='Completion means all frozen inputs have committed outcomes; unresolved or inapplicable records are not successful enrichment.')
    finally:
        connection.rollback()
        connection.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--work', type=Path, default=DEFAULT_WORK)
    args = parser.parse_args()
    result = check(args.work)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result['integration_allowed'] else 2


if __name__ == '__main__':
    raise SystemExit(main())
