"""Freeze a stratified review sample; this script does not assign truth labels."""
import collections
import difflib
import hashlib
import json
from pathlib import Path
import random
import re
import sqlite3
import unicodedata

TASK=Path(__file__).resolve().parents[1]
OUT=TASK/'output/annotation_20261103'
SEED='entity-evaluation-20261103-v1'


def key(x):return re.sub(r'\s+',' ',unicodedata.normalize('NFKC',str(x or '')).casefold()).strip()
def letters(x):return re.sub(r'[^\w]','',key(re.sub(r'\s*\([ivx]+\)\s*$','',x,flags=re.I)))
def read(p):return json.loads(Path(p).read_text(encoding='utf-8'))
def save(p,x):Path(p).write_text(json.dumps(x,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')


def main():
    OUT.mkdir(exist_ok=True)
    if (OUT/'samples.jsonl').exists():raise RuntimeError('Frozen sample exists; reuse it rather than resampling')
    work=TASK/'output/entity_merge_full';manifest=read(work/'manifest.json')
    c=sqlite3.connect((work/'integration.sqlite').as_uri()+'?mode=ro',uri=True);c.row_factory=sqlite3.Row
    assert all(r['finalized'] for r in c.execute('SELECT * FROM phase'))
    rng=random.Random(SEED);products={};credits={};groups={};person_groups={}
    def product(asin):
        if asin not in products:products[asin]=json.loads(c.execute('SELECT payload FROM product WHERE asin=?',(asin,)).fetchone()[0])
        return products[asin]
    def credit(cid):
        if cid not in credits:
            r=c.execute('SELECT payload,name_rank FROM credit WHERE cid=?',(cid,)).fetchone()
            credits[cid]=json.loads(r['payload']);credits[cid]['name_rank']=r['name_rank']
        return credits[cid]
    def group(asin):
        if asin not in groups:
            r=c.execute('SELECT movie_id,work_key FROM movie_group WHERE asin=?',(asin,)).fetchone()
            groups[asin]=(r['movie_id'] or 'work:'+r['work_key']) if r else 'product:'+asin
        return groups[asin]
    def person_group(cid):
        if cid not in person_groups:
            r=c.execute('SELECT person_id FROM person_group WHERE cid=?',(cid,)).fetchone()
            person_groups[cid]=r[0] if r and r[0] else 'credit:'+cid
        return person_groups[cid]
    dev=read(TASK/'samples/movie_merge/products.json');dev_asins={p['asin'] for p in dev}
    blocked_movies={group(a) for a in dev_asins};blocked_people=set()
    dev_cids=[p['asin']+'|'+role+'|'+key(name) for p in dev for role,field in [('actor','actors'),('director','directors')] for name in p[field]]
    for start in range(0,len(dev_cids),300):
        ids=dev_cids[start:start+300]
        blocked_people.update(r[0] for r in c.execute('SELECT person_id FROM person_group WHERE cid IN ('+','.join('?'*len(ids))+') AND person_id IS NOT NULL',ids))
    collection_asins={r[0] for r in c.execute('SELECT asin FROM collection_product')}
    metrics={(r['scope'],r['key']):r['n'] for r in c.execute('SELECT * FROM progress_metric')}
    movie_n=sum(n for (s,k),n in metrics.items() if s=='decision:movie')
    total_n=sum(n for (s,k),n in metrics.items() if s.startswith('decision:'))
    assert c.execute('SELECT max(rowid) FROM decision').fetchone()[0]==total_n
    assert c.execute('SELECT kind FROM decision WHERE rowid=?',(movie_n,)).fetchone()[0]=='movie'
    assert c.execute('SELECT kind FROM decision WHERE rowid=?',(movie_n+1,)).fetchone()[0]=='person'
    pools={}
    for kind,lo,hi,size in [('movie',1,movie_n,4500),('person',movie_n+1,total_n,18000)]:
        ids=rng.sample(range(lo,hi+1),size);rows={}
        for start in range(0,len(ids),300):
            part=ids[start:start+300]
            rows.update({r['rid']:dict(r) for r in c.execute('SELECT rowid rid,* FROM decision WHERE rowid IN ('+','.join('?'*len(part))+')',part)})
        pools[kind]=[]
        for rid in ids:
            r=rows[rid];r['effective_decision']=r['cluster_decision'] or r['decision'];r['features']=json.loads(r['features'])
            pools[kind].append(r)
    chosen=[];used_pairs=set();entity_use=collections.Counter()
    def eligible(kind,a,b):
        ca,cb=(credit(a),credit(b)) if kind=='person' else (None,None)
        aa,bb=(ca['asin'],cb['asin']) if ca else (a,b)
        if aa in dev_asins or bb in dev_asins:return False
        if group(aa) in blocked_movies or group(bb) in blocked_movies:return False
        entities={person_group(a),person_group(b)} if ca else {group(a),group(b)}
        if ca and entities&blocked_people:return False
        return all(entity_use[(kind,x)]<2 for x in entities)
    def add(kind,a,b,state,tag,record=None,component=None):
        pair=(kind,*sorted((a,b)))
        if pair in used_pairs or not eligible(kind,a,b):return False
        entities={person_group(a),person_group(b)} if kind=='person' else {group(a),group(b)}
        for x in entities:entity_use[(kind,x)]+=1
        used_pairs.add(pair)
        aa,bb=(credit(a)['asin'],credit(b)['asin']) if kind=='person' else (a,b)
        chosen.append(dict(kind=kind,left_id=a,right_id=b,left_asin=aa,right_asin=bb,stratum=state,case_type=tag,
                           decision=record,component=component))
        return True
    def take(kind,state,n,tag,predicate=lambda r:True):
        got=0
        for r in pools[kind]:
            if r['effective_decision']==state and predicate(r) and add(kind,r['left_id'],r['right_id'],state,tag,r):
                got+=1
                if got==n:return got
        return got
    take('movie','suggest_merge',40,'跨商品版本')
    def special(r):return r['left_id'] in collection_asins or r['right_id'] in collection_asins
    def year_conflict(r):
        a,b=product(r['left_id']),product(r['right_id'])
        return a['year'] and b['year'] and abs(a['year']-b['year'])>1 and r['features']['title_jaro']>=.8
    def runtime_conflict(r):
        a,b=product(r['left_id']),product(r['right_id'])
        return a['runtime'] and b['runtime'] and abs(a['runtime']-b['runtime'])>15 and r['features']['title_jaro']>=.8
    take('movie','review',5,'合集形态',special)
    take('movie','review',7,'年份冲突或同名作品',year_conflict)
    take('movie','review',5,'片长或版本冲突',runtime_conflict)
    take('movie','review',5,'分集或卷号',lambda r:any(product(x)['identity_flags'] for x in (r['left_id'],r['right_id'])))
    already=sum(x['kind']=='movie' and x['stratum']=='review' for x in chosen)
    take('movie','review',30-already,'其他待复核',lambda r:r['features']['title_jaro']>=.8)
    already=sum(x['kind']=='movie' and x['stratum']=='review' for x in chosen)
    if already<30:take('movie','review',30-already,'其他待复核')
    take('movie','do_not_merge',10,'续集数字或相似标题',lambda r:r['features']['title_jaro']>=.8)
    already=sum(x['kind']=='movie' and x['stratum']=='do_not_merge' for x in chosen)
    take('movie','do_not_merge',20-already,'其他不合并')
    take('person','suggest_merge',8,'同商品不同职业',lambda r:credit(r['left_id'])['asin']==credit(r['right_id'])['asin'])
    take('person','suggest_merge',8,'姓名写法差异',lambda r:credit(r['left_id'])['name']!=credit(r['right_id'])['name'])
    already=sum(x['kind']=='person' and x['stratum']=='suggest_merge' for x in chosen)
    take('person','suggest_merge',40-already,'跨商品人物对应')
    take('person','review',8,'同名不同作品',lambda r:r['features']['name_jaro']>=.999)
    take('person','review',9,'缩写或近似姓名',lambda r:.9<=r['features']['name_jaro']<.999)
    already=sum(x['kind']=='person' and x['stratum']=='review' for x in chosen)
    take('person','review',25-already,'其他人物待复核')
    take('person','do_not_merge',15,'近似姓名不合并')
    take('person','not_displayed',10,'低相似度未展示')
    # Non-candidate probes are chosen by observable title/name similarity,
    # before labels. No all-pairs join and no label-based replacement.
    lite=[dict(r) for r in c.execute('SELECT asin,title_key,title_rank,director_block FROM product WHERE eligible=1 ORDER BY title_key,asin')]
    starts=list(range(len(lite)-10));rng.shuffle(starts);outside=0
    for i in starts:
        a=lite[i]
        for b in lite[i+3:i+11]:
            if abs(a['title_rank']-b['title_rank'])<=2:continue
            if a['director_block'] and a['director_block']==b['director_block']:continue
            if len(a['title_key'])<8 or difflib.SequenceMatcher(None,a['title_key'],b['title_key']).ratio()<.82:continue
            aa,bb=max(a['asin'],b['asin']),min(a['asin'],b['asin'])
            if c.execute("SELECT 1 FROM decision WHERE kind='movie' AND left_id=? AND right_id=?",(aa,bb)).fetchone():continue
            if add('movie',aa,bb,'not_candidate','未入候选的相近标题'):outside+=1;break
        if outside==10:break
    outside=0
    probe_asins=list(dict.fromkeys(x['left_asin'] for x in chosen if x['kind']=='person'));rng.shuffle(probe_asins)
    for asin in probe_asins:
        cs=[credit(r[0]) for r in c.execute('SELECT cid FROM credit WHERE cid>=? AND cid<?',(asin+'|',asin+'}'))]
        pairs=[(a,b) for i,a in enumerate(cs) for b in cs[i+1:]];rng.shuffle(pairs)
        for a,b in pairs:
            if a['family'] and a['family']==b['family']:continue
            if abs(a['name_rank']-b['name_rank'])<=1:continue
            if difflib.SequenceMatcher(None,a['name_key'],b['name_key']).ratio()<.4:continue
            aa,bb=max(a['cid'],b['cid']),min(a['cid'],b['cid'])
            if c.execute("SELECT 1 FROM decision WHERE kind='person' AND left_id=? AND right_id=?",(aa,bb)).fetchone():continue
            if add('person',aa,bb,'not_candidate','未入候选的同作品近似姓名'):outside+=1;break
        if outside==10:break
    counts=collections.Counter((x['kind'],x['stratum']) for x in chosen)
    expected={('movie','suggest_merge'):40,('movie','review'):30,('movie','do_not_merge'):20,('movie','not_candidate'):10,
              ('person','suggest_merge'):40,('person','review'):25,('person','do_not_merge'):15,('person','not_displayed'):10,('person','not_candidate'):10}
    assert dict(counts)==expected,(counts,expected)
    # Recover immutable original product rows and complete local assertions.
    asins={x[k] for x in chosen for k in ('left_asin','right_asin')};originals={}
    wanted_seqs={product(a)['seq'] for a in asins}
    source_batches=[]
    for b in manifest['source']['batches']:
        if wanted_seqs.intersection(b['seqs']):
            raw=Path(b['path']).read_bytes();assert hashlib.sha256(raw).hexdigest()==b['sha256']
            source_batches.append({k:b[k] for k in ['batch','path','sha256']})
            for p in json.loads(raw):
                if p['asin'] in asins:originals[p['asin']]=p
    assertions={a:[json.loads(r[0]) for r in c.execute('SELECT payload FROM source_assertion WHERE asin=?',(a,))] for a in asins}
    assert set(originals)==asins
    def side(asin,cid=None):
        p=product(asin);cr=credit(cid) if cid else None;ns=[]
        if cr:
            for a in assertions[asin]:
                if a['field_name']==('directors' if cr['role']=='director' else 'actors') and letters(str(a.get('normalized_value','')))==letters(cr['name']):
                    if a.get('nconst'):ns.append(a['nconst'])
        return dict(asin=asin,product=p,original=originals[asin],assertions=assertions[asin],credit=cr,
                    movie_group=group(asin),person_group=person_group(cid) if cid else None,
                    derived_name_ids=sorted(set(ns)),evidence_id=p['evidence_id'],snapshot_path=originals[asin]['snapshot_path'],
                    amazon_url='https://www.amazon.com/dp/'+asin)
    cases=[];number=collections.Counter()
    for x in chosen:
        number[x['kind']]+=1;cid=('M' if x['kind']=='movie' else 'P')+f'{number[x["kind"]]:03d}'
        x['case_id']=cid
        x['left']=side(x['left_asin'],x['left_id'] if x['kind']=='person' else None)
        x['right']=side(x['right_asin'],x['right_id'] if x['kind']=='person' else None)
        cases.append(x)
    frozen=''.join(json.dumps(x,ensure_ascii=False,separators=(',',':'))+'\n' for x in cases)
    (OUT/'samples.jsonl').write_text(frozen,encoding='utf-8')
    save(OUT/'sampling_manifest.json',dict(seed=SEED,run_id=manifest['run_id'],rule=manifest['rule'],
        source_manifest_sha256=hashlib.sha256((work/'manifest.json').read_bytes()).hexdigest(),
        sample_sha256=hashlib.sha256((OUT/'samples.jsonl').read_bytes()).hexdigest(),
        method='seeded rowid draw within validated contiguous phase ranges; feature-based hard-case quotas; noncandidate challenge probes',
        pools=dict(movie=4500,person=18000),counts={k+':'+s:n for (k,s),n in counts.items()},
        excluded_development_products=len(dev_asins),excluded_movie_groups=len(blocked_movies),excluded_person_groups=len(blocked_people),
        max_pairs_per_observed_entity=2,source_batches=source_batches,
        limitation='Feature-based stratified/challenge sample, not a population accuracy estimate. Observed-cluster exclusion cannot identify all unrecognized real-entity overlaps.'))
    # Compact evidence for actual assistant review. No library-generated labels.
    compact=[]
    for x in cases:
        row={k:x[k] for k in ['case_id','kind','stratum','case_type']}
        for label in ['left','right']:
            s=x[label];p=s['product'];o=s['original'];cr=s['credit']
            row[label]=dict(asin=s['asin'],title=p['raw_title'],year=p['year'],runtime=p['runtime'],directors=p['directors'],actors=p['actors'][:8],
                           source_year=o.get('source_release_year'),raw_directors=o.get('directors'),raw_actors=o.get('actors'),
                           fields={k:v['selected_source'] for k,v in p['field_lineage'].items()},class_=p['content_class'],flags=p['identity_flags'],
                           name=cr['name'] if cr else None,role=cr['role'] if cr else None,nconst=s['derived_name_ids'],
                           match=p['enrichment_status'])
        compact.append(row)
    save(OUT/'review_evidence.json',compact)
    print(json.dumps({'output':str(OUT),'counts':{k+':'+s:n for (k,s),n in counts.items()},'source_products':len(asins)},ensure_ascii=False,indent=2),flush=True)
    c.close()


if __name__=='__main__':main()
