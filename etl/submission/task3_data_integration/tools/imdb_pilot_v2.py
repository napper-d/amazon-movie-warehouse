"""Matching/assertion engine: fixed sample default, or explicit ETL batch input.

No source files are moved and no formal database tables are written.
"""
import csv
import datetime as dt
import hashlib
import json
import re
import time
import gzip
from collections import Counter,defaultdict
from pathlib import Path
from test_imdb_pilot import TASK,DATA,norm,keys,first

VERSION='imdb-pilot-v2.1-one-clue-or-unique-title'
OLD=TASK/'output/imdb_pilot1000'
OUT=TASK/'output/imdb_pilot1000_v2'
FILES=['title.basics','title.crew','name.basics','title.principals']


def atomic(path,value):
    temp=path.with_suffix(path.suffix+'.tmp')
    temp.write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf-8')
    temp.replace(path)


def scan_selected(name,ids):
    """Filter by primary identifier before parsing other TSV columns."""
    with gzip.open(DATA/(name+'.tsv.gz'),'rt',encoding='utf-8',newline='') as f:
        header=f.readline().rstrip('\r\n').split('\t')
        for lineno,line in enumerate(f,2):
            if line.partition('\t')[0] in ids:
                row=dict(zip(header,line.rstrip('\r\n').split('\t')))
                yield lineno,{k:None if v=='\\N' else v for k,v in row.items()}
            if lineno%10000000==0:
                print(json.dumps(dict(event='scan_progress',file=name,rows=lineno)),flush=True)


def load_candidates(products,metadata):
    previous=json.loads((OLD/'matching_summary.json').read_text(encoding='utf-8'))
    sample_hash=hashlib.sha256((OLD/'sample.json').read_bytes()).hexdigest()
    if previous['input_sha256']!=sample_hash:
        raise ValueError('Frozen sample changed')
    for name in FILES[:3]:
        if previous['imdb_snapshots'][name]['sha256']!=metadata[name]['sha256']:
            raise ValueError('v1 title scan cannot be reused with changed sources')
    titles={};directors={};names={};loaded_rows=0
    # v1 scanned the complete basics file for these exact same retrieval keys.
    for start in range(0,len(products),100):
        batch=batch_offset+start//100+1
        for row in json.loads((OLD/f'batch_{batch:06d}.candidates.json').read_text(encoding='utf-8')):
            loaded_rows+=1
            tid=row['tconst'];titles[tid]=row['imdb']
            directors[tid]=dict(ids=[d['nconst'] for d in row['directors']],source_line=row['crew_source_line'])
            names.update({d['nconst']:dict(name=d['name'],source_line=d['source_line']) for d in row['directors']})
    if loaded_rows!=previous['candidate_rows']:
        raise ValueError('Unexpected v1 candidate cache; investigate before reusing')
    requested=set().union(*(keys(p) for p in products if p['page_status']=='valid_product'))
    by_key=defaultdict(set)
    for tid,t in titles.items():
        for key in {norm(t.get('primaryTitle') or ''),norm(t.get('originalTitle') or '')}&requested:
            by_key[key].add(tid)
    cache_path=OUT/'candidate_people_cache.json'
    signature=hashlib.sha256(json.dumps(dict(input=sample_hash,sources={n:m['sha256'] for n,m in metadata.items()}),sort_keys=True).encode()).hexdigest()
    if cache_path.exists():
        cache=json.loads(cache_path.read_text(encoding='utf-8'))
        if cache['signature']==signature:
            print('Reusing fixed-snapshot candidate people cache',flush=True)
            return titles,directors,cache['names'],cache['principals'],by_key
    principals=defaultdict(list);needed=set()
    for lineno,row in scan_selected('title.principals',set(titles)):
        row['source_line']=lineno
        principals[row['tconst']].append(row)
        if row['nconst'] not in names:needed.add(row['nconst'])
    print(json.dumps(dict(event='principals_selected',rows=sum(map(len,principals.values())),additional_names=len(needed))),flush=True)
    for lineno,row in scan_selected('name.basics',needed):
        names[row['nconst']]=dict(name=row['primaryName'],source_line=lineno)
    atomic(cache_path,dict(signature=signature,names=names,principals=principals))
    return titles,directors,names,principals,by_key


def credits(p,roles):
    return {norm(c['name']) for c in p['credits'] if c['role'] in roles
        and c['quality']=='source_named_credit' and c['name'].casefold() not in ('n/a','unknown','cartoon')}


def article_key(s):
    return re.sub(r'^(?:the|an|a) ','',norm(s))


def title_uniqueness_audit(products,metadata):
    path=OUT/'title_uniqueness_audit.json'
    requested={article_key(k) for p in products for k in keys(p) if p['page_status']=='valid_product'}
    signature=hashlib.sha256(json.dumps([metadata['title.basics']['sha256'],sorted(requested),'english-leading-article-v1']).encode()).hexdigest()
    if path.exists():
        cached=json.loads(path.read_text(encoding='utf-8'))
        if cached['signature']==signature:return cached['counts']
    hits=defaultdict(set)
    with gzip.open(DATA/'title.basics.tsv.gz','rt',encoding='utf-8') as f:
        f.readline()
        for lineno,line in enumerate(f,2):
            cells=line.split('\t',5)
            first_key=article_key(cells[2])
            title_keys={first_key} if cells[2]==cells[3] else {first_key,article_key(cells[3])}
            for k in title_keys & requested:hits[k].add(cells[0])
            if lineno%3000000==0:
                print(json.dumps(dict(event='title_uniqueness_scan',rows=lineno)),flush=True)
    result={k:len(hits[k]) for k in requested}
    atomic(path,dict(signature=signature,counts=result))
    return result


def decide(p,candidates,local_counts,by_key):
    if p['page_status']!='valid_product' or not p['normalized_title']:
        return 'not_ready','page_or_title_unavailable',None
    if p['content_class']=='non_movie':return 'not_applicable','upstream_non_movie',None
    if p['content_class']=='collection':return 'not_applicable','collection_requires_component_mapping',None
    if p['content_class'] in ('series','concert_or_other'):
        return 'not_applicable','other_work_form_separate_scope',None
    if not candidates:return 'unidentified','no_title_candidate_in_loaded_index',None
    supported=[c for c in candidates if c['support'] and not c['hard_conflicts']]
    if len(supported)==1:return 'matched_supporting_evidence','title_plus_one_or_more_clues',supported[0]
    if len(supported)>1:return 'unidentified','multiple_candidates_satisfy_clues',None
    if len(candidates)==1 and not candidates[0]['hard_conflicts'] and not candidates[0].get('article_collision',False):
        c=candidates[0]
        unique_keys=[k for k in c['matched_title_keys'] if local_counts.get(k)==1 and len(by_key[k])==1]
        if unique_keys:return 'matched_title_unique','unique_title_in_both_loaded_scopes',c
    if all(c['hard_conflicts'] for c in candidates):return 'unidentified','conflicting_identity_evidence',None
    return 'unidentified','ambiguous_title_or_insufficient_clues',None


def main(*,output_dir=None,rule_version=None,adapter=None,input_products=None,
         source_metadata=None,local_scope=None,input_sha256=None,run_id_override=None,batch_offset=0):
    started=time.perf_counter();destination=Path(output_dir) if output_dir else OUT
    destination.mkdir(parents=True,exist_ok=True)
    version=rule_version or VERSION
    key_fn=getattr(adapter,'keys',keys)
    credit_fn=getattr(adapter,'credits',credits)
    person_key=getattr(adapter,'person_key',norm)
    extracted_at=dt.datetime.now(dt.timezone.utc).isoformat()
    products=input_products if input_products is not None else json.loads((OLD/'sample.json').read_text(encoding='utf-8'))
    sample_hash=input_sha256 or hashlib.sha256((OLD/'sample.json').read_bytes()).hexdigest()
    if not products or len({p['asin'] for p in products})!=len(products):raise ValueError('Empty or duplicate product input')
    if input_products is None:assert len(products)==1000
    metadata=source_metadata or {n:json.loads((DATA/(n+'.tsv.gz.json')).read_text()) for n in FILES}
    for n,m in metadata.items():
        if (DATA/(n+'.tsv.gz')).stat().st_size!=m['bytes']:raise ValueError('Source file size changed: '+n)
    local=local_scope if local_scope is not None else json.loads((OUT/'local_title_counts.json').read_text(encoding='utf-8'))
    assert local['upstream_run_id']==products[0]['run_id']
    run_key=hashlib.sha256(json.dumps(dict(rule=version,input=sample_hash,
        sources={n:m['sha256'] for n,m in metadata.items()},local_scope=local),sort_keys=True).encode()).hexdigest()
    titles,directors,names,principals,by_key=getattr(adapter,'load_candidates',load_candidates)(products,metadata)
    article_counts=getattr(adapter,'title_uniqueness_audit',title_uniqueness_audit)(products,metadata)
    run_key=hashlib.sha256((run_key+json.dumps(article_counts,sort_keys=True)).encode()).hexdigest()
    if run_id_override:run_key=run_id_override
    all_rows=[];all_assertions=[];reasons=Counter();supports=Counter()

    def ref(table,native,line,**extra):
        return dict(source_record_id='imdb:'+metadata[table]['sha256']+':'+str(native),
            source_system='imdb',file=table+'.tsv.gz',file_sha256=metadata[table]['sha256'],
            file_path=str(DATA/(table+'.tsv.gz')),native_id=native,line=line,
            acquired_at=metadata[table]['obtained_at'],**extra)

    for start in range(0,len(products),100):
        batch=batch_offset+start//100+1
        rows=[];details=[];assertions=[]
        for p in products[start:start+100]:
            ids=sorted(set().union(*(by_key.get(k,set()) for k in key_fn(p)))) if p['page_status']=='valid_product' else []
            am_directors=credit_fn(p,{'director'});am_actors=credit_fn(p,{'actor','starring'})
            year=first(p,'source_release_year');runtime=first(p,'runtime_minutes')
            candidates=[]
            for tid in ids:
                t=titles[tid];d=directors.get(tid,dict(ids=[],source_line=None))
                dr=[dict(nconst=n,**names[n]) for n in d['ids'] if n in names]
                actors=[dict(nconst=r['nconst'],**names[r['nconst']],principal=r) for r in principals.get(tid,[])
                        if r['category'] in ('actor','actress') and r['nconst'] in names]
                director_hit=sorted(am_directors & {person_key(x['name']) for x in dr})
                actor_hit=sorted(am_actors & {person_key(x['name']) for x in actors})
                support=[];conflicts=[];notes=[]
                if director_hit:support.append('director')
                if actor_hit:support.append('actor')
                if am_directors and dr and not director_hit:conflicts.append('director_disagrees')
                if year and t['startYear']:
                    if str(year)==t['startYear']:support.append('work_year')
                    else:conflicts.append('work_year_disagrees')
                edition_date=first(p,'product_release_date')
                if edition_date and t['startYear']:
                    try:
                        if int(t['startYear'])>int(str(edition_date)[:4])+1:
                            conflicts.append('work_year_after_product_release_year')
                    except (TypeError,ValueError):pass
                try:delta=abs(float(runtime)-float(t['runtimeMinutes']))
                except (ValueError,TypeError):delta=None
                if delta is not None:
                    if delta<=max(5,float(runtime)*.05):support.append('runtime')
                    else:notes.append('runtime_differs_possible_edition')
                # A large runtime discrepancy alone must not override an exact director/actor.
                if notes and not (director_hit or actor_hit):conflicts.append('runtime_disagrees_without_person_support')
                if t['titleType'] not in ('movie','tvMovie','short','video'):
                    conflicts.append('not_single_film_or_video_form')
                candidate=dict(tconst=tid,imdb=t,matched_title_keys=sorted(key_fn(p)&{norm(t.get('primaryTitle') or ''),norm(t.get('originalTitle') or '')}),
                    support=support,hard_conflicts=conflicts,notes=notes,runtime_delta=delta,
                    director_names=dr,actors=actors,director_hits=director_hit,actor_hits=actor_hit,
                    source=ref('title.basics',tid,t['source_line']),crew_source_line=d['source_line'])
                candidate['article_collision']=any(article_counts.get(article_key(k),0)>1 for k in candidate['matched_title_keys'])
                if hasattr(adapter,'candidate_info'):candidate.update(adapter.candidate_info(p,tid))
                if hasattr(adapter,'adjust_candidate'):adapter.adjust_candidate(p,candidate)
                candidates.append(candidate)
            status,reason,chosen=getattr(adapter,'decide',decide)(p,candidates,local['counts'],by_key)
            row=dict(pilot_seq=p['pilot_seq'],seq=p['seq'],asin=p['asin'],batch=batch,
                upstream_class=p['content_class'],page_status=p['page_status'],status=status,reason=reason,
                tconst=chosen['tconst'] if chosen else None,candidate_count=len(candidates),
                support=chosen['support'] if chosen else [],match_method=status if chosen else None,
                human_verified=False,amazon_source=dict(source_record_id='amazon:evidence:'+str(p['evidence_id']),**p['source']),
                quality_warnings=chosen.get('quality_warnings',[]) if chosen else [],
                quality_warning_details=chosen.get('quality_warning_details',{}) if chosen else {},
                rule_version=version,run_id=run_key)
            rows.append(row);reasons[reason]+=1
            details.append(dict(seq=p['seq'],asin=p['asin'],candidates=candidates))
            if not chosen:continue
            supports.update(chosen['support']);t=chosen['imdb'];tid=chosen['tconst']
            def add(field,member,value,source,column,parents=None,raw=None,**extra):
                if value is None or value=='':return
                assertions.append(dict(assertion_id=hashlib.sha256(f'{run_key}:{p["seq"]}:{field}:{member}'.encode()).hexdigest(),
                    seq=p['seq'],asin=p['asin'],tconst=tid,field_name=field,member_no=member,
                    raw_value=value if raw is None else raw,normalized_value=value,source=source,field_location=column,
                    parent_sources=parents or [],input_source_record_id=row['amazon_source']['source_record_id'],
                    rule_version=version,run_id=run_key,extracted_at=extracted_at,
                    match_quality_warnings=chosen.get('quality_warnings',[]),
                    match_quality_warning_details=chosen.get('quality_warning_details',{}),
                    quality_state=status,human_verified=False,**extra))
            src=chosen['source']
            for field,col in [('work_title','primaryTitle'),('original_title','originalTitle'),
                              ('imdb_title_type','titleType'),('runtime_minutes','runtimeMinutes')]:
                value=t[col]
                if col=='runtimeMinutes' and value is not None:value=int(value)
                add(field,1,value,src,col,raw=t[col])
            add('work_release_year',1,int(t['startYear']) if t['startYear'] else None,src,'startYear',
                raw=t['startYear'],precision='year',date_semantics='imdb_startYear',region=None)
            for n,g in enumerate((t['genres'] or '').split(',') if t['genres'] else [],1):add('genres',n,g,src,'genres',raw=t['genres'])
            crew_ref=ref('title.crew',tid,chosen['crew_source_line'])
            for n,d in enumerate(chosen['director_names'],1):
                add('directors',n,d['name'],ref('name.basics',d['nconst'],d['source_line']),'primaryName',
                    parents=[crew_ref],nconst=d['nconst'],source_role='director')
            for n,a in enumerate(chosen['actors'],1):
                r=a['principal'];principal_ref=ref('title.principals',tid+':'+r['ordering'],r['source_line'])
                add('actors',n,a['name'],ref('name.basics',a['nconst'],a['source_line']),'primaryName',
                    parents=[principal_ref],nconst=a['nconst'],source_role=r['category'],
                    source_ordering=int(r['ordering']),characters_raw=r['characters'])
        assert len(rows)==len(products[start:start+100])
        atomic(destination/f'batch_{batch:06d}.results.json',rows)
        atomic(destination/f'batch_{batch:06d}.candidates.json',details)
        atomic(destination/f'batch_{batch:06d}.assertions.json',assertions)
        all_rows+=rows;all_assertions+=assertions
    export=[{k:v for k,v in r.items() if k!='amazon_source'} for r in all_rows]
    with (destination/'results.csv').open('w',encoding='utf-8-sig',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=list(export[0]));writer.writeheader();writer.writerows(export)
    assertions_by_seq=defaultdict(lambda:defaultdict(list))
    for a in all_assertions:assertions_by_seq[a['seq']][a['field_name']].append(a)
    views=[];filled=Counter()
    for p,row in zip(products,all_rows):
        original={k:[v['value'] for v in values if v['value'] is not None] for k,values in p['fields'].items()}
        original['work_title']=[p['normalized_title']] if p['normalized_title'] else []
        original['work_release_year']=original.get('source_release_year',[])
        for target,roles in [('directors',{'director'}),('actors',{'actor','starring'})]:
            original[target]=[c['name'] for c in p['credits'] if c['role'] in roles]
        effective={};new_fields=[]
        for field,values in assertions_by_seq[p['seq']].items():
            previous=original.get(field,[])
            if previous:
                effective[field]=dict(values=previous,selected_source='amazon_existing',imdb_alternative_assertions=[a['assertion_id'] for a in values])
            else:
                new_fields.append(field);filled[field]+=1
                effective[field]=dict(values=[a['normalized_value'] for a in values],selected_source='imdb_rule_match',
                    selected_assertion_ids=[a['assertion_id'] for a in values],match_method=row['match_method'])
        views.append(dict(seq=p['seq'],asin=p['asin'],status=row['status'],tconst=row['tconst'],
            effective_fields=effective,newly_filled_fields=new_fields))
    atomic(destination/'enriched_view.json',views)
    summary=dict(rule_version=version,run_id=run_key,input_sha256=sample_hash,input_rows=len(all_rows),batches=(len(products)+99)//100,
        statuses=dict(Counter(r['status'] for r in all_rows)),reasons=dict(reasons),support_counts=dict(supports),
        rule_matched=sum(r['tconst'] is not None for r in all_rows),human_verified=0,
        assertion_count=len(all_assertions),fields=dict(Counter(a['field_name'] for a in all_assertions)),
        newly_filled_product_counts=dict(filled),
        local_title_scope={k:v for k,v in local.items() if k!='counts'},
        imdb_uniqueness_scope='complete fixed basics primaryTitle and originalTitle, all title types; aliases not loaded',
        imdb_snapshots=metadata,extracted_at=extracted_at,seconds=round(time.perf_counter()-started,2),formal_database_writes=0,
        limitations=['no_akas','no_fuzzy_recall','principals_not_complete_cast','no_independent_accuracy_evaluation'])
    if hasattr(adapter,'summary_info'):summary.update(adapter.summary_info())
    atomic(destination/'matching_summary.json',summary)
    print(json.dumps(summary,ensure_ascii=False),flush=True)


if __name__=='__main__':main()
