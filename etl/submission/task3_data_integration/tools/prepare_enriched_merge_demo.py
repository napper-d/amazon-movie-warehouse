"""Freeze 1000 actually enriched, committed products for an explicitly scoped demo."""
import collections
import csv
import datetime
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import unicodedata

TASK = Path(__file__).resolve().parents[1]
WORK = TASK / 'output/imdb_etl_full'
OUT = TASK / 'output/recordlinkage_enriched1000_20261101'
SEED = 'enriched-recordlinkage-demo-20261101-v2'


def norm(value):
    return unicodedata.normalize('NFKC', str(value or '')).casefold().strip()


def people_names(values):
    result = []
    for value in values:
        value = str(value or '').strip()
        if not value or norm(value) in {'n/a', 'none', 'unknown', 'various', 'various artists', 'cartoon'}:
            continue
        if value.count(',') > 1 or re.search(r' / | & | and |see more', value, re.I):
            continue
        if value not in result:
            result.append(value)
    return result


def raw_names(p, fields):
    named = [v['name'] for field in fields for v in p.get(field) or []
             if isinstance(v, dict) and v.get('quality') == 'source_named_credit']
    if named:
        return people_names(named)
    return people_names([v['name'] for field in fields for v in p.get(field) or []
                         if isinstance(v, dict) and v.get('name')])


def identity_flags(title, original_class, imdb_type):
    flags = []
    if original_class in {'series', 'collection', 'concert_or_other'}:
        flags.append('upstream_special_form:' + original_class)
    if imdb_type in {'tvSeries', 'tvMiniSeries', 'tvEpisode'}:
        flags.append('external_episodic_form:' + imdb_type)
    for code, pattern in [
        ('episode_marker', r'\b(?:episodes?|eps?)\.?\s*(?:\d+|[ivx]+)\b|\bpilot episode\b'),
        ('season_marker', r'\bseason\s*(?:\d+|one|two|three|four)\b'),
        ('volume_marker', r'\bvol(?:ume)?\.?\s*\d+'),
        ('packaging_marker', r'\b(?:box set|double feature|triple feature|\d+[- ]film collection)\b')]:
        if re.search(pattern, title, re.I):
            flags.append(code)
    return flags


def main():
    if OUT.exists():
        raise SystemExit('Frozen enriched sample already exists; reuse it instead of resampling.')
    manifest_bytes = (WORK/'manifest.json').read_bytes()
    upstream = json.loads(manifest_bytes)
    connection = sqlite3.connect((WORK/'enrichment.sqlite').as_uri()+'?mode=ro', uri=True, timeout=5)
    connection.row_factory = sqlite3.Row
    connection.execute('BEGIN')
    try:
        run = dict(connection.execute('SELECT run_id,total,last_batch FROM etl_run').fetchone())
        assert run['run_id'] == upstream['run_id']
        population = [dict(r) for r in connection.execute('''
            SELECT r.seq,r.asin,r.batch_no,r.status,r.tconst
            FROM result r JOIN effective e ON e.run_id=r.run_id AND e.seq=r.seq
            WHERE r.run_id=? AND r.batch_no<=?
              AND r.status IN ('matched_supporting_evidence','matched_title_unique')
              AND json_array_length(e.payload,'$.newly_filled_fields')>0
            ORDER BY r.seq''', (run['run_id'], run['last_batch']))]
        assert len(population) >= 1000
        selected = sorted(population, key=lambda r: hashlib.sha256((SEED+'|'+r['asin']).encode()).hexdigest())[:1000]
        selected.sort(key=lambda r:r['seq'])
        frozen = {}
        for r in selected:
            seq = r['seq']
            result = json.loads(connection.execute('SELECT payload FROM result WHERE run_id=? AND seq=?', (run['run_id'],seq)).fetchone()[0])
            effective = json.loads(connection.execute('SELECT payload FROM effective WHERE run_id=? AND seq=?', (run['run_id'],seq)).fetchone()[0])
            assertions = [json.loads(a[0]) for a in connection.execute('SELECT payload FROM assertion WHERE run_id=? AND seq=? ORDER BY field_name,member_no',(run['run_id'],seq))]
            assert effective['newly_filled_fields'] and result['tconst']
            frozen[seq] = dict(result=result, effective=effective, assertions=assertions)
    finally:
        connection.rollback()
        connection.close()
    # Release the DB snapshot before reading the immutable upstream files.
    selected_by_seq = {r['seq']:r for r in selected}
    needed = {r['batch_no'] for r in selected}
    products = []
    source_batches = []
    for batch in upstream['batches']:
        if batch['batch'] not in needed:
            continue
        data = Path(batch['path']).read_bytes()
        assert hashlib.sha256(data).hexdigest() == batch['sha256']
        source_batches.append({k:batch[k] for k in ('batch','path','sha256','rows')})
        for p in json.loads(data):
            if p['seq'] not in selected_by_seq:
                continue
            item = frozen[p['seq']]
            result, effective = item['result'], item['effective']
            assert p['asin'] == result['asin'] and p['run_id'] == upstream['upstream_run_id']
            original = dict(work_title=[p.get('normalized_title') or p.get('raw_title')],
                            directors=raw_names(p,['directors']), actors=raw_names(p,['actors','starring']),
                            runtime_minutes=[p['runtime_minutes']] if p.get('runtime_minutes') is not None else [],
                            work_release_year=[p['source_release_year']] if p.get('source_release_year') is not None else [])
            fields, lineage = {}, {}
            for field in ('work_title','directors','actors','runtime_minutes','work_release_year','original_title','imdb_title_type'):
                value = effective['effective_fields'].get(field,{})
                values = value.get('values',[])
                selected_source = value.get('selected_source')
                if selected_source != 'imdb_rule_match' and original.get(field):
                    values, selected_source = original[field], 'amazon_existing'
                elif not values:
                    values, selected_source = original.get(field,[]), 'amazon_existing' if original.get(field) else 'missing'
                if field in ('directors','actors'):
                    values = people_names(values)
                fields[field] = values
                lineage[field] = dict(selected_source=selected_source,
                                      selected_assertion_ids=value.get('selected_assertion_ids',[]),
                                      imdb_alternative_assertions=value.get('imdb_alternative_assertions',[]),
                                      match_method=result['status'] if selected_source=='imdb_rule_match' else None,
                                      evidence_id=p['evidence_id'] if selected_source=='amazon_existing' else None)
            def first(field):
                return fields[field][0] if fields[field] else None
            raw_title = p.get('raw_title') or p.get('normalized_title') or first('work_title') or ''
            imdb_type = first('imdb_title_type')
            products.append(dict(seq=p['seq'], asin=p['asin'], raw_title=raw_title,
                                 title=first('work_title') or raw_title,
                                 directors=fields['directors'], actors=fields['actors'],
                                 runtime=float(first('runtime_minutes')) if first('runtime_minutes') is not None else None,
                                 year=int(first('work_release_year')) if first('work_release_year') is not None else None,
                                 page_status=p['page_status'], content_class=p['content_class'],
                                 imdb_title_type=imdb_type, original_title=first('original_title'),
                                 evidence_id=p['evidence_id'], source_sha256=p['source_sha256'],
                                 enrichment_status=result['status'], enrichment_support=result['support'],
                                 enrichment_warnings=result['quality_warnings'],
                                 newly_filled_fields=effective['newly_filled_fields'], field_lineage=lineage,
                                 identity_flags=identity_flags(raw_title,p['content_class'],imdb_type),
                                 cohort='primary'))
    products.sort(key=lambda p:p['seq'])
    assert len(products) == len({p['asin'] for p in products}) == 1000
    assert all(p['newly_filled_fields'] for p in products)
    coverage = {k:sum(bool(p[k]) for p in products) for k in ('directors','actors','runtime','year')}
    source_counts = {f:dict(collections.Counter(p['field_lineage'][f]['selected_source'] for p in products))
                     for f in ('directors','actors','runtime_minutes','work_release_year')}
    manifest = dict(frozen_at=datetime.datetime.now(datetime.timezone.utc).isoformat(),
                    authorization='User explicitly requested a local demo from already enriched records before full-run completion; production completion gate remains unchanged.',
                    seed=SEED, selection='First 1000 by SHA256(seed|ASIN), sorted back by original seq; no companion cases added.',
                    eligible_population=len(population), sample_count=1000, source_run=run,
                    source_manifest_sha256=hashlib.sha256(manifest_bytes).hexdigest(),
                    upstream_run_id=upstream['upstream_run_id'], enrichment_rule=upstream['rule'],
                    imdb_sources=upstream['sources'], source_batches=source_batches,
                    status_counts=dict(collections.Counter(p['enrichment_status'] for p in products)),
                    coverage=coverage, field_source_counts=source_counts,
                    repeated_retrieval_ids=sum(n>1 for n in collections.Counter(r['tconst'] for r in selected).values()),
                    identifiers_are_lineage_only_not_match_features=True)
    OUT.mkdir()
    raw = (json.dumps(products,ensure_ascii=False,indent=2)+'\n').encode('utf-8')
    (OUT/'products.json').write_bytes(raw)
    manifest['products_sha256'] = hashlib.sha256(raw).hexdigest()
    (OUT/'manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    with (OUT/'sample.csv').open('w',encoding='utf-8-sig',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=['seq','asin','batch_no','status','tconst'])
        writer.writeheader();writer.writerows(selected)
    with (OUT/'enrichment_snapshot.jsonl').open('w',encoding='utf-8') as f:
        for seq in sorted(frozen):
            f.write(json.dumps(frozen[seq],ensure_ascii=False,separators=(',',':'))+'\n')
    print(json.dumps({k:manifest[k] for k in ('eligible_population','sample_count','status_counts','coverage','field_source_counts','repeated_retrieval_ids')},ensure_ascii=False,indent=2))


if __name__ == '__main__':
    main()
