"""Transaction, lock and index checks using isolated local output directories."""
import csv
import gzip
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import sys
from types import SimpleNamespace
import uuid
from unittest.mock import patch

TASK = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TASK / 'tools'))
import imdb_etl as etl
import imdb_lookup as lookup
import imdb_library_policy as base


def main():
    source = TASK / 'output/imdb_etl_verification'
    root = TASK / 'output' / ('imdb_etl_checks_' + uuid.uuid4().hex[:8])
    root.mkdir(parents=True)
    results = {}
    m = etl.read(source / 'manifest.json')
    args = SimpleNamespace(work=root / 'recovery', mode='pilot', max_batches=1,
                           input_limit=0, source_work=TASK / 'output/full_v6', index=None,
                           fail_before_commit=False, fail_after_commit=False)
    args.work.mkdir()
    etl.atomic(args.work / 'manifest.json', m)
    (args.work / 'pending').mkdir()
    # Read the first committed batch, never the mutable in-flight work files.
    with etl.database(source) as c:
        count = c.execute('SELECT input_rows,assertion_count,match_seconds FROM batch WHERE batch_no=1').fetchone()
        assert count and count[0] == 100
        for table, name in [('result', 'batch_000001.results.json'), ('candidate', 'batch_000001.candidates.json'),
                            ('assertion', 'batch_000001.assertions.json'), ('effective', 'enriched_view.json')]:
            order = 't.seq,t.field_name,t.member_no' if table == 'assertion' else 't.seq'
            values = c.execute(f'''SELECT t.payload FROM {table} t JOIN result r
                ON r.run_id=t.run_id AND r.seq=t.seq WHERE r.batch_no=1 ORDER BY {order}''')
            etl.atomic(args.work / 'pending' / name, [json.loads(v[0]) for v in values])
    ctx = dict(previous=0,batch=1,input_sha256=m['batches'][0]['sha256'],run_id=m['run_id'],
               match_seconds=count[2], outputs={f.name: etl.file_hash(f) for f in (args.work / 'pending').iterdir()})
    etl.atomic(args.work / 'current.json',ctx)
    with (args.work / 'quality_checked.csv').open('w',newline='') as f:
        writer=csv.writer(f)
        writer.writerow(['input_rows','result_rows','candidate_rows','view_rows','assertions','quality_ok'])
        writer.writerow([100,100,100,100,count[1],'Y'])
    with etl.database(args.work) as c:
        etl.schema(c)
        c.execute('INSERT INTO etl_run VALUES (?,?,?,0,?)', (m['run_id'], lookup.dumps(m), m['total'], etl.now()))
        c.commit()
    etl.acquire(args.work / 'active.lock')
    try:
        try:
            etl.acquire(args.work / 'active.lock')
            raise AssertionError('A second live coordinator acquired the lock')
        except RuntimeError:
            results['concurrent_job_rejected'] = True
        quality = args.work / 'quality_checked.csv'
        correct = quality.read_text()
        quality.write_text(correct.replace(',Y', ',N'))
        try:
            etl.commit(args)
            raise AssertionError('Failed quality gate was ignored')
        except ValueError:
            results['failed_pdi_quality_permit_rejected'] = True
        quality.write_text(correct)
        output = args.work / 'pending/batch_000001.results.json'
        original = output.read_bytes()
        output.write_bytes(original + b' ')
        try:
            etl.commit(args)
            raise AssertionError('Modified computed output was accepted')
        except ValueError:
            results['modified_pending_output_rejected'] = True
        output.write_bytes(original)
        # A normal commit must retain the authoritative rows and exports while
        # discarding only its temporary transport files.
        success = SimpleNamespace(**vars(args))
        success.work = root / 'successful_cleanup'
        shutil.copytree(args.work, success.work, ignore=shutil.ignore_patterns('active.lock'))
        etl.acquire(success.work / 'active.lock')
        try:
            etl.commit(success)
            assert not (success.work / 'pending/batch_000001.results.json').exists()
            assert not (success.work / 'pending/batch_000001.candidates.json').exists()
            assert not (success.work / 'pending/batch_000001.assertions.json').exists()
            assert not (success.work / 'pending/enriched_view.json').exists()
            assert etl.status(success)['committed_rows'] == 100
            assert (success.work / 'batches/000001.results.json').exists()
            results['successful_commit_cleans_pending_and_retains_rebuildable_results'] = True
        finally:
            etl.release(success.work / 'active.lock')
        args.fail_before_commit = True
        try:
            etl.commit(args)
            raise AssertionError('Pre-commit injection did not fail')
        except RuntimeError as e:
            assert 'before atomic commit' in str(e)
        assert output.exists(), 'Uncommitted pending data must be retained'
        report = etl.status(args)
        assert report['last_batch'] == report['committed_rows'] == report['assertions'] == 0
        results['pre_commit_failure_rolls_back_all_rows_and_checkpoint'] = True
        args.fail_before_commit = False
        args.fail_after_commit = True
        try:
            etl.commit(args)
            raise AssertionError('Post-commit injection did not fail')
        except RuntimeError as e:
            assert 'after atomic commit' in str(e)
        report = etl.status(args)
        assert report['last_batch'] == 1 and report['committed_rows'] == 100 and report['assertions'] == 694
        assert (args.work / 'batches/000001.results.json').exists()
        results['post_commit_failure_recovers_from_database_without_replay'] = True
        args.fail_after_commit = False
        try:
            etl.commit(args)
            raise AssertionError('Stale batch was committed twice')
        except ValueError:
            results['duplicate_commit_rejected'] = True
    finally:
        etl.release(args.work / 'active.lock')
    etl.init(args)
    try:
        with (args.work / 'batch_plan.csv').open() as f:
            assert list(csv.DictReader(f)) == [{'batch_no': '2'}]
        results['resume_plans_only_next_pending_batch'] = True
    finally:
        etl.release(args.work / 'active.lock')
    args.input_limit = 1000
    try:
        etl.validate_manifest(args)
        raise AssertionError('Changed frozen configuration was silently accepted')
    except ValueError:
        results['changed_input_configuration_rejected'] = True
    args.input_limit = 0
    # A full-mode tiny source exercises the production importer, SQL person
    # joins, profile loading and resume without downloading/scanning real tables.
    data = root / 'tiny_imdb'
    data.mkdir()
    contents = {
        'title.basics': 'tconst\ttitleType\tprimaryTitle\toriginalTitle\tisAdult\tstartYear\tendYear\truntimeMinutes\tgenres\n'
                        'tt9000001\tmovie\tRecovery Film\tRecovery Film\t0\t2000\t\\N\t90\tDrama\n',
        'name.basics': 'nconst\tprimaryName\tbirthYear\tdeathYear\tprimaryProfession\tknownForTitles\n'
                       'nm9000001\tJane Director\t\\N\t\\N\tdirector\ttt9000001\n'
                       'nm9000002\tJohn Actor\t\\N\t\\N\tactor\ttt9000001\n',
        'title.crew': 'tconst\tdirectors\twriters\ntt9000001\tnm9000001\t\\N\n',
        'title.principals': 'tconst\tordering\tnconst\tcategory\tjob\tcharacters\n'
                            'tt9000001\t1\tnm9000002\tactor\t\\N\t["Lead"]\n',
    }
    metadata = {}
    for name, text in contents.items():
        path = data / (name + '.tsv.gz')
        with gzip.open(path, 'wt', encoding='utf-8') as f:
            f.write(text)
        metadata[name] = dict(sha256=etl.file_hash(path), bytes=path.stat().st_size)
    index = data / 'lookup.sqlite'
    with patch.object(lookup, 'DATA', data), patch.object(base, 'DATA', data), patch.object(base, 'INDEX', data / 'title.sqlite'):
        lookup.prepare(index, metadata, dict(kind='full'))
        size = index.stat().st_size
        lookup.prepare(index, metadata, dict(kind='full'))
        assert index.stat().st_size == size
        products = [dict(seq=1, asin='TEST', normalized_title='Recovery Film', fields={},
                         page_status='valid_product', credits=[dict(name='Jane Director', role='director', quality='source_named_credit')])]
        adapter = lookup.Adapter(index, lookup.signature(metadata, dict(kind='full')))
        titles, directors, names, principals, by_key = adapter.load_candidates(products, metadata)
        assert set(titles) == {'tt9000001'} and by_key['product:1'] == {'tt9000001'}
        assert directors['tt9000001']['ids'] == ['nm9000001']
        assert names['nm9000002']['name'] == 'John Actor'
        assert principals['tt9000001'][0]['source_line'] == 2
        results['full_importer_and_indexed_person_recall'] = True
        # Simulate interruption before the final completion marker. The source
        # line checkpoint already includes both names and must remain unique.
        with sqlite3.connect(index) as c:
            c.execute("DELETE FROM meta WHERE key IN ('ready','complete:name.basics')")
        lookup.prepare(index, metadata, dict(kind='full'))
        with lookup.open_readonly(index) as c:
            assert c.execute('SELECT count(*) FROM names').fetchone()[0] == 2
        results['source_index_checkpoint_resume_is_idempotent'] = True
        try:
            lookup.prepare(index, metadata, dict(kind='pilot'))
            raise AssertionError('Scoped index accepted incompatible input')
        except ValueError:
            results['sample_index_cannot_be_used_as_full_index'] = True
    etl.atomic(root / 'checks.json', results)
    print(json.dumps(dict(checks=results, output=str(root)), ensure_ascii=False))


if __name__ == '__main__':
    main()
