"""Use established parsers, SQLite FTS5 and RapidFuzz for offline source matching."""
import functools
import gzip
import hashlib
import importlib.metadata
import json
import re
import sqlite3
import sys
from collections import defaultdict
from pathlib import Path

from imdb_pilot_v2 import TASK,DATA,OUT as V2,atomic,norm,article_key,scan_selected
sys.path.insert(0,str(TASK/'imdb_enrichment/vendor'))
from guessit import guessit
from nameparser import parse as parse_name
from rapidfuzz import process,fuzz

VERSION='imdb-v3.3-fts-rapidfuzz-nameparser-guessit'
OUT=TASK/'output/imdb_pilot1000_v3'
INDEX=TASK/'imdb_enrichment/data/20261031/title_search.sqlite'
ALLOWED={'movie','tvMovie','short','video'}
PACKAGES={n:importlib.metadata.version(n) for n in ('guessit','nameparser','rapidfuzz')}
retrieval={};unsupported=set();index_statistics={};catalog_titles={}
person_lookup={}


@functools.lru_cache(maxsize=200000)
def person_key(value):
    if not value:return ''
    if value in person_lookup:return person_lookup[value]
    try:
        p=parse_name(value)
        key=norm(p.render('{given} {middle} {family} {suffix}'))
    except (ValueError,TypeError):key=norm(value)
    person_lookup[value]=key
    return key


def credits(p,roles):
    result=set()
    for c in p['credits']:
        s=c['name'].strip()
        if c['role'] not in roles or s.casefold() in ('n/a','unknown','cartoon','none','na'):continue
        # A name parser parses ONE person; never split an ambiguous contributor list.
        if s.count(',')>1 or re.search(r'/| & | and |See more|productions|studios',s,re.I):continue
        k=person_key(s)
        if k:result.add(k)
    return result


@functools.lru_cache(maxsize=3000)
def query_variants(title):
    result={title}
    parsed=dict(guessit(title,{'type':'movie','name_only':True}))
    if '/' in title and 'alternative_title' in parsed:
        return tuple(result),True
    guessed=parsed.get('title')
    # GuessIt's filename year heuristic must not turn 2001: A Space Odyssey into A Space Odyssey.
    numeric_title=bool(re.match(r'^\s*\d{4}\b',title))
    sequel=any(parsed.get(k) for k in ('part','season','episode'))
    subtitle=bool(parsed.get('alternative_title'))
    if isinstance(guessed,str) and guessed and not numeric_title and not sequel and not subtitle:result.add(guessed)
    return tuple(sorted(result)),False


def keys(p):return {'product:'+str(p['seq'])}


def build_index(metadata):
    INDEX.parent.mkdir(parents=True,exist_ok=True)
    signature=metadata['title.basics']['sha256']+':film-forms-unicode61-v1'
    if INDEX.exists():
        with sqlite3.connect(INDEX) as c:
            row=c.execute("SELECT value FROM meta WHERE key='signature'").fetchone()
            if row and row[0]==signature:return
        raise ValueError('Existing title index has a different source version')
    temp=INDEX.with_suffix('.building.sqlite')
    if temp.exists():
        probe=sqlite3.connect(temp)
        try:
            row=probe.execute("SELECT value FROM meta WHERE key='signature'").fetchone()
        finally:probe.close()
        if row and row[0]==signature:
            temp.replace(INDEX);return
        raise ValueError('Incomplete index exists; inspect before restarting')
    with sqlite3.connect(temp) as c:
        c.execute('PRAGMA journal_mode=OFF');c.execute('PRAGMA synchronous=OFF')
        c.execute('PRAGMA cache_size=-65536')
        c.execute('CREATE TABLE meta(key TEXT PRIMARY KEY,value TEXT)')
        c.execute('''CREATE TABLE title(id INTEGER PRIMARY KEY,tconst TEXT UNIQUE,
          primaryTitle TEXT,originalTitle TEXT,pkey TEXT,okey TEXT,data TEXT)''')
        pending=[];n=0
        with gzip.open(DATA/'title.basics.tsv.gz','rt',encoding='utf-8') as f:
            header=f.readline().rstrip('\r\n').split('\t')
            for line_no,line in enumerate(f,2):
                cells=line.rstrip('\r\n').split('\t')
                if cells[1] not in ALLOWED:continue
                t={k:None if v=='\\N' else v for k,v in zip(header,cells)}
                t['source_line']=line_no
                pending.append((t['tconst'],t['primaryTitle'],t['originalTitle'],article_key(t['primaryTitle']),
                    article_key(t['originalTitle'] or ''),json.dumps(t,ensure_ascii=False,separators=(',',':'))))
                if len(pending)==5000:
                    c.executemany('INSERT INTO title(tconst,primaryTitle,originalTitle,pkey,okey,data) VALUES (?,?,?,?,?,?)',pending)
                    n+=len(pending);pending=[]
                    if n%500000==0:print(json.dumps(dict(event='title_index_import',film_records=n)),flush=True)
            if pending:c.executemany('INSERT INTO title(tconst,primaryTitle,originalTitle,pkey,okey,data) VALUES (?,?,?,?,?,?)',pending)
        c.execute('CREATE INDEX title_primary_key ON title(pkey)')
        c.execute('CREATE INDEX title_original_key ON title(okey)')
        c.execute("CREATE VIRTUAL TABLE title_fts USING fts5(primaryTitle,originalTitle,content='title',content_rowid='id',tokenize='unicode61 remove_diacritics 2')")
        c.execute("INSERT INTO title_fts(title_fts) VALUES ('rebuild')")
        c.execute('INSERT INTO meta VALUES (?,?)',('signature',signature))
    c.close()  # sqlite3's transaction context manager does not close Windows file handles.
    temp.replace(INDEX)


def retrieve_titles(products):
    """Shared v3 title retrieval; callers provide source metadata separately."""
    retrieval.clear();unsupported.clear();catalog_titles.clear()
    titles={};by_key={};index_statistics['packages']=PACKAGES
    with sqlite3.connect(INDEX) as c:
        c.execute('PRAGMA cache_size=-65536')
        c.execute("CREATE VIRTUAL TABLE IF NOT EXISTS title_vocab USING fts5vocab(title_fts,'row')")
        index_statistics['indexed_film_records']=c.execute('SELECT count(*) FROM title').fetchone()[0]
        for product_no,p in enumerate(products,1):
            key='product:'+str(p['seq']);by_key[key]=set()
            if p['page_status']!='valid_product' or not p['normalized_title']:continue
            variants=set()
            for title in [p['normalized_title']]+[x['value'] for x in p['fields'].get('original_title',[]) if x['value']]:
                vv,combined=query_variants(title)
                if combined:unsupported.add(str(p['seq']))
                variants.update(vv)
            if str(p['seq']) in unsupported:continue
            hits={}
            for query in sorted(variants):
                qkey=article_key(query)
                exact=c.execute('SELECT tconst,data,primaryTitle,originalTitle FROM title WHERE pkey=? OR okey=?',(qkey,qkey)).fetchall()
                tokens={w for w in norm(query).split() if len(w)>1}
                # Let SQLite's own document frequencies block on distinctive words.
                frequencies=[]
                for word in tokens:
                    stat=c.execute('SELECT doc FROM title_vocab WHERE term=?',(word,)).fetchone()
                    if stat:frequencies.append((stat[0],word))
                minimum=min((count for count,_ in frequencies),default=0)
                distinctive=[(count,word) for count,word in sorted(frequencies)
                    if count<=max(5000,minimum*10)]
                expression=' OR '.join('"'+w+'"' for _,w in distinctive[:3])
                near=[]
                if expression:
                    near=c.execute('''SELECT t.tconst,t.data,t.primaryTitle,t.originalTitle
                      FROM title_fts JOIN title t ON t.id=title_fts.rowid
                      WHERE title_fts MATCH ? ORDER BY rank LIMIT 100''',(expression,)).fetchall()
                candidates={r[0]:r for r in exact+near}
                exact_ids={r[0] for r in exact}
                for tid,data,primary,original in candidates.values():
                    if tid in exact_ids:score=100.0;kind='exact_variant'
                    else:
                        best=process.extractOne(norm(query),[norm(primary),norm(original or '')],scorer=fuzz.WRatio,score_cutoff=88)
                        if best is None:continue
                        score=best[1];kind='fuzzy_title'
                        # Numeric sequels must not be accepted through substring similarity.
                        if set(re.findall(r'\d+',norm(query)))!=set(re.findall(r'\d+',norm(primary))):continue
                    current=hits.get(tid)
                    if current is None or score>current['score']:
                        hits[tid]=dict(score=score,kind=kind,query=query,title_keys=[qkey])
                    titles[tid]=json.loads(data)
            retrieval[str(p['seq'])]=hits;by_key[key]=set(hits)
            if product_no%50==0:
                print(json.dumps(dict(event='library_retrieval_progress',products=product_no)),flush=True)
    print(json.dumps(dict(event='library_retrieval_complete',products_with_candidates=sum(bool(v) for v in by_key.values()),titles=len(titles))),flush=True)
    return titles,by_key


def load_candidates(products,metadata):
    OUT.mkdir(parents=True,exist_ok=True)
    retrieval.clear();unsupported.clear();catalog_titles.clear()
    build_index(metadata)
    cache=OUT/'library_candidates_cache.json'
    sig=hashlib.sha256(json.dumps(dict(rule=VERSION,packages=PACKAGES,
        sample=hashlib.sha256((TASK/'output/imdb_pilot1000/sample.json').read_bytes()).hexdigest(),
        sources={n:m['sha256'] for n,m in metadata.items()}),sort_keys=True).encode()).hexdigest()
    previous_state=None
    if cache.exists():
        state=json.loads(cache.read_text(encoding='utf-8'))
        if state['signature']==sig:
            retrieval.update(state['retrieval']);unsupported.update(state['unsupported'])
            catalog_titles.update(state['titles'])
            return state['titles'],state['directors'],state['names'],state['principals'],{k:set(v) for k,v in state['by_key'].items()}
        summary_path=OUT/'matching_summary.json'
        if summary_path.exists():
            prior=json.loads(summary_path.read_text(encoding='utf-8'))
            if (prior['input_sha256']==hashlib.sha256((TASK/'output/imdb_pilot1000/sample.json').read_bytes()).hexdigest()
                and all(prior['imdb_snapshots'][n]['sha256']==m['sha256'] for n,m in metadata.items())):
                previous_state=state
    titles,by_key=retrieve_titles(products)
    # Reuse existing sources, and scan only for newly retrieved title/person IDs.
    from imdb_pilot_v2 import load_candidates as old_load
    if previous_state:
        old_titles=previous_state['titles'];directors=previous_state['directors']
        names=previous_state['names'];principals=previous_state['principals']
    else:old_titles,directors,names,principals,_=old_load(products,metadata)
    fresh=set(titles)-set(old_titles)
    needed=set()
    if fresh:
        for line,r in scan_selected('title.crew',fresh):
            ids=(r['directors'] or '').split(',') if r['directors'] else []
            directors[r['tconst']]=dict(ids=ids,source_line=line);needed.update(ids)
        for line,r in scan_selected('title.principals',fresh):
            r['source_line']=line;principals.setdefault(r['tconst'],[]).append(r);needed.add(r['nconst'])
        needed-=set(names)
        for line,r in scan_selected('name.basics',needed):names[r['nconst']]=dict(name=r['primaryName'],source_line=line)
    for tid in titles:directors.setdefault(tid,dict(ids=[],source_line=None))
    atomic(cache,dict(signature=sig,titles=titles,directors=directors,names=names,principals=principals,
        by_key={k:sorted(v) for k,v in by_key.items()},retrieval=retrieval,unsupported=sorted(unsupported)))
    catalog_titles.update(titles)
    return titles,directors,names,principals,by_key


def candidate_info(p,tid):
    info=dict(retrieval[str(p['seq'])][tid])
    # '&' and 'and' are the same title conjunction, not two different identities.
    def conjunction_key(s):return article_key(s.replace('&',' and '))
    title=catalog_titles[tid]
    if conjunction_key(info['query']) in {conjunction_key(title.get(k) or '') for k in ('primaryTitle','originalTitle')}:
        info.update(kind='exact_variant',score=100.0)
    return dict(matched_title_keys=info['title_keys'],retrieval=info,article_collision=False)


def decide(p,candidates,local_counts,by_key):
    from imdb_duplicate_policy import decide as fallback
    if p['page_status']!='valid_product' or not p['normalized_title'] or p['content_class'] in ('non_movie','collection','series','concert_or_other'):
        return fallback(p,candidates,local_counts,by_key)
    if str(p['seq']) in unsupported:return 'unidentified','combined_product_not_supported',None
    if not candidates:return 'unidentified','no_title_candidate_in_loaded_index',None
    viable=[c for c in candidates if not c['hard_conflicts']]
    exact_supported=[c for c in viable if c['support'] and c['retrieval']['kind']=='exact_variant']
    if len(exact_supported)==1:return 'matched_supporting_evidence','parsed_or_exact_title_plus_clue',exact_supported[0]
    if len(exact_supported)>1:return 'unidentified','multiple_candidates_satisfy_clues',None
    fuzzy=[c for c in viable if c['retrieval']['kind']=='fuzzy_title' and (c['director_hits'] or c['actor_hits'])]
    fuzzy.sort(key=lambda c:c['retrieval']['score'],reverse=True)
    if fuzzy:
        if len(fuzzy)==1 or fuzzy[0]['retrieval']['score']-fuzzy[1]['retrieval']['score']>=3:
            return 'matched_supporting_evidence','rapidfuzz_title_plus_person',fuzzy[0]
        return 'unidentified','multiple_candidates_satisfy_clues',None
    exact=[c for c in candidates if c['retrieval']['kind']=='exact_variant']
    if len(exact)==1 and not exact[0]['hard_conflicts'] and exact[0]['imdb']['startYear']:
        return 'matched_title_unique','unique_imdb_work_not_product_count',exact[0]
    if not viable:return 'unidentified','conflicting_identity_evidence',None
    return 'unidentified','ambiguous_title_or_insufficient_clues',None


def summary_info():
    return dict(libraries=PACKAGES,index_scope='movie,tvMovie,short,video; no aliases',
        product_title_duplicates_used_as_veto=False,
        imdb_uniqueness_scope='distinct exact-title tconsts in declared film forms, including articles and &/and; title-only matches require a known source year',
        limitations=['no_akas','principals_not_complete_cast','no_independent_accuracy_evaluation'],
        library_policy='GuessIt variants; nameparser full-name normalization; SQLite FTS5 candidate blocking; RapidFuzz WRatio>=88 with person evidence for fuzzy acceptance')


def run():
    import imdb_pilot_v2 as engine
    name_cache=OUT/'normalized_person_keys.json'
    signature='nameparser:'+PACKAGES['nameparser']+':given-middle-family-suffix-v1'
    if name_cache.exists():
        previous=json.loads(name_cache.read_text(encoding='utf-8'))
        if previous['signature']==signature:person_lookup.update(previous['keys'])
    engine.main(output_dir=OUT,rule_version=VERSION,adapter=sys.modules[__name__])
    atomic(name_cache,dict(signature=signature,keys=person_lookup))


if __name__=='__main__':run()
