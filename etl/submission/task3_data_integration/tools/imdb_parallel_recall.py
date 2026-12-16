"""Union title retrieval with independent person-to-work retrieval."""
import gzip
import hashlib
import json
import re
import sqlite3
import sys
from collections import defaultdict
import imdb_library_policy as base
import imdb_evidence_policy as evidence
from imdb_pilot_v2 import TASK,DATA,atomic,norm,article_key,scan_selected

VERSION='imdb-v5.1-independent-recall-pack-guard'
CANDIDATE_VERSION='imdb-v5.0-independent-title-person-recall'
OUT=TASK/'output/imdb_pilot1000_v5'
keys=base.keys;credits=base.credits;person_key=base.person_key
candidate_info=base.candidate_info;adjust_candidate=evidence.adjust_candidate


def decide(product,candidates,local_counts,by_key):
    status,reason,chosen=evidence.decide(product,candidates,local_counts,by_key)
    if chosen and chosen['retrieval'].get('recall_route')=='person':
        title=product['raw_title'] or ''
        description=' '.join(str(v['value']) for v in product['fields'].get('description_excerpt',[]) if v['value'])
        explicit_list=bool(re.search(r'\bcollection\b',title,re.I) and '/' in title)
        explicit_compilation=bool(re.search(r'compilation of (?:\d+|two|three|four|five|six|seven|eight|nine|ten)\b.{0,60}\bfilms\b',description,re.I))
        if explicit_list or explicit_compilation:
            return 'unidentified','combined_product_not_supported',None
    return status,reason,chosen


def relations(products,metadata):
    wanted_directors=set().union(*(credits(p,{'director'}) for p in products))
    wanted_actors=set().union(*(credits(p,{'actor','starring'}) for p in products))
    signature=hashlib.sha256(json.dumps([sorted(wanted_directors),sorted(wanted_actors),
        {n:m['sha256'] for n,m in metadata.items()}],sort_keys=True).encode()).hexdigest()
    path=OUT/'person_work_relations.json'
    if path.exists():
        obj=json.loads(path.read_text(encoding='utf-8'))
        if obj['signature']==signature:return obj
    # Compare complete normalized names, retaining distinct IDs for homonyms.
    persons={};names={}
    for line,row in scan_selected_names(wanted_directors|wanted_actors):
        k=norm(row['primaryName']);persons[row['nconst']]=k
        names[row['nconst']]=dict(name=row['primaryName'],source_line=line)
    directors=defaultdict(set);actors=defaultdict(set)
    with gzip.open(DATA/'title.crew.tsv.gz','rt',encoding='utf-8') as f:
        f.readline()
        for line in f:
            tid,ids,*_=line.rstrip('\n').split('\t')
            for nid in ids.split(','):
                k=persons.get(nid)
                if k in wanted_directors:directors[k].add(tid)
    print(json.dumps(dict(event='director_recall_ready',names=len(directors))),flush=True)
    with gzip.open(DATA/'title.principals.tsv.gz','rt',encoding='utf-8') as f:
        f.readline()
        for n,line in enumerate(f,2):
            cells=line.split('\t',4)
            k=persons.get(cells[2])
            if k in wanted_actors and cells[3] in ('actor','actress'):actors[k].add(cells[0])
            if n%20000000==0:print(json.dumps(dict(event='person_relation_scan',rows=n)),flush=True)
    obj=dict(signature=signature,names=names,directors={k:sorted(v) for k,v in directors.items()},actors={k:sorted(v) for k,v in actors.items()})
    atomic(path,obj);return obj


def scan_selected_names(wanted):
    with gzip.open(DATA/'name.basics.tsv.gz','rt',encoding='utf-8') as f:
        header=f.readline().rstrip('\r\n').split('\t')
        for line_no,line in enumerate(f,2):
            cells=line.rstrip('\r\n').split('\t')
            if norm(cells[1]) in wanted:
                yield line_no,dict(zip(header,cells))
            if line_no%5000000==0:print(json.dumps(dict(event='person_name_scan',rows=line_no)),flush=True)


def merge_person_recall(products,titles,by_key,rel):
    """Shared v5 person recall and unchanged title/number gates."""
    new_records={};added=0
    with sqlite3.connect(base.INDEX) as c:
        for p in products:
            if p['page_status']!='valid_product' or str(p['seq']) in base.unsupported:continue
            ids=set()
            for k in credits(p,{'director'}):ids.update(rel['directors'].get(k,[]))
            for k in credits(p,{'actor','starring'}):ids.update(rel['actors'].get(k,[]))
            if not ids:continue
            queries=set()
            for value in [p['normalized_title']]+[v['value'] for v in p['fields'].get('original_title',[]) if v['value']]:
                queries.update(base.query_variants(value)[0])
            hits=[];ordered=sorted(ids)
            for i in range(0,len(ordered),400):
                chunk=ordered[i:i+400]
                for (data,) in c.execute('SELECT data FROM title WHERE tconst IN ('+','.join('?' for _ in chunk)+')',chunk):
                    t=json.loads(data);best=None
                    for q in queries:
                        exact=article_key(q) in {article_key(t['primaryTitle']),article_key(t['originalTitle'] or '')}
                        score=100.0 if exact else max(base.fuzz.WRatio(norm(q),norm(t['primaryTitle'])),base.fuzz.WRatio(norm(q),norm(t['originalTitle'] or '')))
                        if score<88:continue
                        if not exact:
                            import re
                            if set(re.findall(r'\d+',norm(q)))!=set(re.findall(r'\d+',norm(t['primaryTitle']))):continue
                        info=dict(score=score,kind='exact_variant' if exact else 'fuzzy_title',query=q,
                                  title_keys=[article_key(q)],recall_route='person')
                        if best is None or score>best['score']:best=info
                    if best:hits.append((best['score'],t,best))
            # Score complete titles first; retain the best 20 with ties, not 20 arbitrary filmography rows.
            hits.sort(key=lambda x:(-x[0],x[1]['tconst']))
            cutoff=hits[min(19,len(hits)-1)][0] if hits else 101
            for score,t,info in hits:
                if score<cutoff:continue
                tid=t['tconst'];key='product:'+str(p['seq']);old=base.retrieval.setdefault(str(p['seq']),{}).get(tid)
                if old is None:
                    added+=1;base.retrieval[str(p['seq'])][tid]=info
                else:
                    merged=dict(old,recall_route='title_and_person')
                    if score>old['score']:merged.update(info,recall_route='title_and_person')
                    base.retrieval[str(p['seq'])][tid]=merged
                by_key.setdefault(key,set()).add(tid);new_records[tid]=t
    return new_records,added


def load_candidates(products,metadata):
    OUT.mkdir(parents=True,exist_ok=True)
    titles,directors,names,principals,by_key=base.load_candidates(products,metadata)
    sig=hashlib.sha256(json.dumps([CANDIDATE_VERSION,{n:m['sha256'] for n,m in metadata.items()},
        hashlib.sha256((TASK/'output/imdb_pilot1000/sample.json').read_bytes()).hexdigest()],sort_keys=True).encode()).hexdigest()
    cache=OUT/'merged_candidates_cache.json'
    if cache.exists():
        obj=json.loads(cache.read_text(encoding='utf-8'))
        if obj['signature']==sig:
            base.retrieval.update(obj['retrieval']);base.catalog_titles.update(obj['titles'])
            return obj['titles'],obj['directors'],obj['names'],obj['principals'],{k:set(v) for k,v in obj['by_key'].items()}
    rel=relations(products,metadata)
    previous_ids=set(titles)
    new_records,added=merge_person_recall(products,titles,by_key,rel)
    fresh=set(new_records)-previous_ids;titles.update(new_records);names.update(rel['names'])
    needed=set()
    print(json.dumps(dict(event='person_candidates_merged',added_product_work_pairs=added,new_titles=len(fresh))),flush=True)
    if fresh:
        for line,r in scan_selected('title.crew',fresh):
            ids=(r['directors'] or '').split(',') if r['directors'] else []
            directors[r['tconst']]=dict(ids=ids,source_line=line);needed.update(ids)
        for line,r in scan_selected('title.principals',fresh):
            r['source_line']=line;principals.setdefault(r['tconst'],[]).append(r);needed.add(r['nconst'])
        for line,r in scan_selected('name.basics',needed-set(names)):names[r['nconst']]=dict(name=r['primaryName'],source_line=line)
    for tid in titles:directors.setdefault(tid,dict(ids=[],source_line=None))
    base.catalog_titles.update(titles)
    atomic(cache,dict(signature=sig,titles=titles,directors=directors,names=names,principals=principals,
        by_key={k:sorted(v) for k,v in by_key.items()},retrieval=base.retrieval))
    return titles,directors,names,principals,by_key


def summary_info():
    info=evidence.summary_info();info.update(retrieval_changed=True,
        recall_policy='union existing title candidates with full-name director/actor filmographies; full title score>=88; best20 with ties per product; existing verification unchanged')
    return info


def run():
    import imdb_pilot_v2 as engine
    name_cache=base.OUT/'normalized_person_keys.json'
    if name_cache.exists():base.person_lookup.update(json.loads(name_cache.read_text(encoding='utf-8'))['keys'])
    engine.main(output_dir=OUT,rule_version=VERSION,adapter=sys.modules[__name__])


if __name__=='__main__':run()
