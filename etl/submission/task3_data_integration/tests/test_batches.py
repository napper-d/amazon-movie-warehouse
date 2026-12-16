"""Exercise atomic rollback, resume, duplicate prevention and input mutation offline.

These tests supply test classifications; actual PDI rules are tested by Kitchen.
"""
from pathlib import Path
import csv
import json
from types import SimpleNamespace
import sys
import tempfile

TASK = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TASK / 'tools'))
import staging as s


def write_output(work):
    with (work / 'input.csv').open(encoding='utf-8', newline='') as f:
        rows = list(csv.DictReader(f))
    with (work / 'output.csv').open('w', encoding='utf-8', newline='') as f:
        w = csv.DictWriter(f, fieldnames=s.OUTPUT)
        w.writeheader()
        for r in rows:
            r.update(normalized_title=r['raw_title'].strip(), content_class='uncertain',
                     class_reason='test_commit_only', quality_state='needs_review', pdi_rule_version=s.VERSION)
            w.writerow(r)


def counts(work):
    with s.connect('fixture', work) as c:
        return (c.execute('SELECT last_batch FROM etl_run').fetchone()[0],
                c.execute('SELECT count(*) FROM product').fetchone()[0])


def main():
    base = TASK / 'output/tests'
    base.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=base) as directory:
        work = Path(directory).resolve()
        args = SimpleNamespace(work=work, mode='fixture', workers=2, max_batches=0,
                               input_limit=100, fail_before_commit=False)
        s.init(args)
        try:
            s.prepare(args)
            write_output(work)
            args.fail_before_commit = True
            try:
                s.commit(args)
                raise AssertionError('Injected failure not raised')
            except RuntimeError as exc:
                assert 'TEST:' in str(exc)
            assert counts(work) == (0, 0), 'Rollback left results or advanced checkpoint'
            args.fail_before_commit = False
            s.commit(args)
            assert counts(work) == (1, 100)
            try:
                s.commit(args)
                raise AssertionError('Duplicate commit was allowed')
            except RuntimeError as exc:
                assert 'already committed' in str(exc)
            assert counts(work) == (1, 100)
            second = work / 'manifest/000002.json'
            original = second.read_text(encoding='utf-8')
            changed = json.loads(original)
            changed['rows'][0]['asin'] = 'CHANGED'
            s.atomic(second, changed)
            try:
                s.prepare(args)
                raise AssertionError('Changed batch accepted')
            except ValueError as exc:
                assert 'changed' in str(exc)
            second.write_text(original, encoding='utf-8')
            # Remove a completed input. Resume MUST NOT try to open it again.
            (work / 'fixture_sources/T000000001.html.gz').unlink()
            s.prepare(args)
            ctx = json.loads((work / 'current.json').read_text())
            assert ctx['batch'] == 2 and ctx['expected'] == 100
            write_output(work)
            s.commit(args)
            s.prepare(args)
            write_output(work)
            s.commit(args)
            assert counts(work) == (3, 205)
            with s.connect('fixture', work) as c:
                assert c.execute("SELECT count(*) FROM quality_issue WHERE reason='FileNotFoundError'").fetchone()[0] == 1
            s.prepare(args)
            write_output(work)
            s.commit(args)
            assert counts(work) == (3, 205), 'Finished rerun duplicated data'
            report = dict(passed=True, checks=['atomic_rollback', 'resume_next_batch', 'duplicate_commit_rejected',
                          'input_mutation_rejected', 'completed_source_not_reopened', 'tail_batch',
                          'missing_source_recorded', 'finished_rerun_idempotent'])
            s.atomic(base / 'latest.json', report)
            print(json.dumps(report))
        finally:
            (work / 'active.lock').unlink(missing_ok=True)


if __name__ == '__main__':
    main()
