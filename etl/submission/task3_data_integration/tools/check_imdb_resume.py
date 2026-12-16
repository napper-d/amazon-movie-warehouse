"""Read-only preflight for a user-launched enrichment resume."""
import argparse
import json
import sqlite3
from types import SimpleNamespace

import imdb_etl as etl
import imdb_lookup as lookup
from pathlib import Path


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--work', type=Path, required=True)
    p.add_argument('--source-work', type=Path, default=etl.TASK / 'output/full_v6')
    args = p.parse_args()
    work = args.work.resolve()
    if (work / 'stop_after_batch.flag').exists():
        raise RuntimeError('A boundary-stop request exists. Do not resume until it is reviewed.')
    lock = work / 'active.lock'
    if lock.exists():
        owner = etl.read(lock)
        if etl.alive(owner):
            raise RuntimeError('An existing live process owns this work directory; refusing a second run.')
    source = args.source_work
    m = etl.validate_manifest(SimpleNamespace(work=work, mode='full', input_limit=0,
                                             index=None, source_work=source))
    with lookup.open_readonly(m['index']) as c:
        if lookup.get_meta(c, 'signature') != m['index_signature'] or not lookup.get_meta(c, 'ready'):
            raise RuntimeError('IMDb lookup index is not ready or differs from frozen input.')
    if not (work / 'enrichment.sqlite').exists():
        # A prepared input can be launched by the same entry as a resumed run.
        for item in m['batches']:
            if etl.file_hash(item['path']) != item['sha256']:
                raise RuntimeError('Prepared input changed: ' + item['path'])
        print(json.dumps(dict(check='passed', state='prepared', total=m['total'],
                              committed_rows=0, next_batch=1, run_id=m['run_id'])))
        return
    with lookup.open_readonly(work / 'enrichment.sqlite') as c:
        c.execute('BEGIN')
        runs = c.execute('SELECT run_id,total,last_batch FROM etl_run').fetchall()
        if len(runs) != 1:
            raise RuntimeError('Expected one frozen run.')
        rid, total, last = runs[0]
        if rid != m['run_id'] or total != m['total'] or not 0 <= last <= len(m['batches']):
            raise RuntimeError('Database run differs from manifest.')
        batches = c.execute('SELECT batch_no,input_rows,assertion_count FROM batch ORDER BY batch_no').fetchall()
        if [b[0] for b in batches] != list(range(1, last+1)):
            raise RuntimeError('Non-contiguous committed batches.')
        expected = sum(b['rows'] for b in m['batches'][:last])
        counts = {t: c.execute('SELECT count(*) FROM ' + t).fetchone()[0]
                  for t in ('result', 'candidate', 'effective', 'assertion')}
        if (sum(b[1] for b in batches) != expected
                or any(counts[t] != expected for t in ('result', 'candidate', 'effective'))
                or counts['assertion'] != sum(b[2] for b in batches)):
            raise RuntimeError('Committed row/assertion counts do not conserve.')
    print(json.dumps(dict(check='passed', last_batch=last, committed_rows=expected,
          remaining=total-expected, next_batch=last+1 if expected < total else None,
          total=total, run_id=rid), ensure_ascii=False))


if __name__ == '__main__':
    main()
