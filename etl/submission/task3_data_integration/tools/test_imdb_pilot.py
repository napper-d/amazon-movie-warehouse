"""Real-data, read-only-source candidate experiment. Never accepts a mapping as fact."""
import csv
import gzip
import hashlib
import json
import re
import time
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

TASK=Path(__file__).resolve().parents[1]
OUT=TASK/'output/imdb_pilot1000'
DATA=TASK/'imdb_enrichment/data/20261031'
VERSION='imdb-pilot-v1-exact-title-director'


def norm(s):
    return ' '.join(re.findall(r'[^\W_]+',unicodedata.normalize('NFKC',str(s)).casefold()))


def keys(p):
    titles=[p['normalized_title'] or p['raw_title'] or '']
    titles += [x['value'] for x in p['fields'].get('original_title',[]) if x['value']]
    result={norm(t) for t in titles}
    for t in titles:
        # Only a bracket containing solely an explicit medium is removed.
        v=re.sub(r'\s*[\[(](?:DVD|Blu[ -]?ray|VHS|HD DVD)[\])]\s*$', '',t,flags=re.I)
        v=re.sub(r'\s*[-–:]\s*(?:DVD|Blu[ -]?ray|VHS)\s*$','',v,flags=re.I)
        result.add(norm(v))
    return result-{''}


def scan(name):
    path=DATA/(name+'.tsv.gz')
    if not path.exists(): raise FileNotFoundError('Official source not yet available: '+str(path))
    with gzip.open(path,'rt',encoding='utf-8',newline='') as f:
        for lineno,row in enumerate(csv.DictReader(f,delimiter='\t',quoting=csv.QUOTE_NONE),2):
            yield lineno,{k:(None if v=='\\N' else v) for k,v in row.items()}


def first(p,name):
    values=p['fields'].get(name,[])
    return values[0]['value'] if values else None


def main():
    started=time.perf_counter()
    products=json.loads((OUT/'sample.json').read_text(encoding='utf-8'))
    readiness=json.loads((OUT/'readiness.json').read_text(encoding='utf-8'))
    source_hash=hashlib.sha256((OUT/'sample.json').read_bytes()).hexdigest()
    assert source_hash==readiness['sample_sha256']
    assert len(products)==1000 and len({p['asin'] for p in products})==1000
    metadata={n:json.loads((DATA/(n+'.tsv.gz.json')).read_text()) for n in ['title.basics','title.crew','name.basics']}
    requested=set().union(*(keys(p) for p in products if p['page_status']=='valid_product'))
    by_key=defaultdict(list); titles={}
    # Keep all title types and same-title candidates; no release-year shortcut.
    for lineno,row in scan('title.basics'):
        hits={norm(row.get('primaryTitle') or ''),norm(row.get('originalTitle') or '')}&requested
        if hits:
            row['source_line']=lineno; titles[row['tconst']]=row
            for key in hits: by_key[key].append(row['tconst'])
    print(json.dumps(dict(event='titles_scanned',candidates=len(titles))),flush=True)
    crew={}; names_needed=set()
    for lineno,row in scan('title.crew'):
        if row['tconst'] in titles:
            ids=(row['directors'] or '').split(',') if row['directors'] else []
            crew[row['tconst']]=dict(directors=ids,source_line=lineno)
            names_needed.update(ids)
    names={}
    for lineno,row in scan('name.basics'):
        if row['nconst'] in names_needed:
            names[row['nconst']]=dict(name=row['primaryName'],source_line=lineno)
    print(json.dumps(dict(event='people_scanned',needed=len(names_needed),found=len(names))),flush=True)
    all_rows=[]; all_candidates=[]
    for batch in range(1,11):
        batch_rows=[]; batch_candidates=[]
        for p in products[(batch-1)*100:batch*100]:
            base=dict(pilot_seq=p['pilot_seq'],seq=p['seq'],asin=p['asin'],
                      evidence_id=p['evidence_id'],upstream_class=p['content_class'])
            ids=sorted({tid for k in keys(p) for tid in by_key.get(k,[])}) if p['page_status']=='valid_product' else []
            amazon_directors={norm(c['name']) for c in p['credits'] if c['role']=='director'
                and c['quality']=='source_named_credit'
                and c['name'].casefold() not in ('n/a','unknown','cartoon')}
            source_year=first(p,'source_release_year')
            runtime=first(p,'runtime_minutes')
            eligible=[]
            for tid in ids:
                t=titles[tid]; d=crew.get(tid,{})
                people=[dict(nconst=n,**names[n]) for n in d.get('directors',[]) if n in names]
                director_hit=bool(amazon_directors & {norm(x['name']) for x in people})
                director_conflict=bool(amazon_directors and people and not director_hit)
                year_agrees=bool(source_year and t['startYear'] and str(source_year)==t['startYear'])
                year_conflict=bool(source_year and t['startYear'] and str(source_year)!=t['startYear'])
                try: delta=abs(float(runtime)-float(t['runtimeMinutes']))
                except (ValueError,TypeError): delta=None
                runtime_agrees=delta is not None and delta<=max(5,float(runtime)*.05)
                runtime_conflict=delta is not None and delta>max(5,float(runtime)*.05)
                # First experiment only single feature films, retaining every other type for review.
                ok=(p['content_class'] in ('movie','uncertain') and t['titleType']=='movie'
                    and director_hit and (year_agrees or runtime_agrees)
                    and not (year_conflict or runtime_conflict or director_conflict))
                if ok: eligible.append(tid)
                candidate=dict(**base,tconst=tid,imdb=t,directors=people,crew_source_line=d.get('source_line'),
                    evidence=dict(exact_title_variant=True,director_hit=director_hit,director_conflict=director_conflict,
                                  year_agrees=year_agrees,year_conflict=year_conflict,
                                  runtime_delta=delta,runtime_agrees=runtime_agrees,runtime_conflict=runtime_conflict),
                    auto_eligible_before_unique_check=ok)
                batch_candidates.append(candidate)
            if p['page_status']!='valid_product' or not p['normalized_title']: status='not_ready'
            elif p['content_class']=='non_movie': status='non_movie_review_or_skip'
            elif p['content_class']=='collection': status='collection_needs_component_mapping'
            elif p['content_class'] in ('series','concert_or_other'): status='other_work_type_review'
            elif not ids: status='no_candidate_in_primary_original_titles'
            elif len(eligible)==1: status='auto_eligible_pending_manual_gate'
            else: status='needs_review'
            chosen=eligible[0] if status=='auto_eligible_pending_manual_gate' else None
            batch_rows.append(dict(**base,status=status,candidate_count=len(ids),proposed_tconst=chosen,
                confirmed_mapping=False,imdb_assertions_written=0))
        (OUT/f'batch_{batch:06d}.results.json').write_text(json.dumps(batch_rows,ensure_ascii=False,indent=2),encoding='utf-8')
        (OUT/f'batch_{batch:06d}.candidates.json').write_text(json.dumps(batch_candidates,ensure_ascii=False,indent=2),encoding='utf-8')
        all_rows+=batch_rows; all_candidates+=batch_candidates
        assert len(batch_rows)==100
    with (OUT/'results.csv').open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(all_rows[0]));w.writeheader();w.writerows(all_rows)
    summary=dict(rule_version=VERSION,input_sha256=source_hash,input_rows=len(all_rows),batches=10,
        statuses=dict(Counter(r['status'] for r in all_rows)),
        with_candidates=sum(r['candidate_count']>0 for r in all_rows),candidate_rows=len(all_candidates),
        imdb_snapshots=metadata,seconds=round(time.perf_counter()-started,2),
        imdb_matching_executed=True,manual_gate_complete=False,confirmed_mappings=0,
        formal_database_writes=0,known_limitations=['no_akas','no_principals','no_fuzzy_recall','no_independent_accuracy_evaluation'])
    (OUT/'matching_summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(summary,ensure_ascii=False),flush=True)


if __name__=='__main__':
    # Keep v1/v2 outputs intact; current test uses the researched library-based policy.
    from imdb_parallel_recall import run
    run()
