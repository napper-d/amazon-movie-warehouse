"""Freeze a new stratified 100-pair review sample from completed v2 output."""
import collections,hashlib,json,random,sqlite3,sys
from pathlib import Path
TASK=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(TASK/'tools'))
from person_identity_rules import identity
OUT=TASK/'output/person_annotation_final_20261104'
SEED='person-annotation-final-20261104-v1'

def main():
 OUT.mkdir(exist_ok=True)
 if (OUT/'samples.jsonl').exists():raise RuntimeError('Sample frozen; do not resample')
 source=TASK/'output/entity_merge_full/integration.sqlite';target=TASK/'output/entity_merge_person_v2_full/integration.sqlite'
 b=sqlite3.connect(source.resolve().as_uri()+'?mode=ro',uri=True);b.row_factory=sqlite3.Row
 c=sqlite3.connect(target.resolve().as_uri()+'?mode=ro',uri=True);c.row_factory=sqlite3.Row
 state=c.execute('SELECT * FROM update_run').fetchone();assert state['complete']
 assert json.loads((target.parent/'summary.json').read_text(encoding='utf-8'))['quality_ok']
 previous=[json.loads(x) for x in (TASK/'output/annotation_20261103/samples.jsonl').open(encoding='utf-8') if x.strip()]
 previous += [json.loads(x) for x in (TASK/'output/person_annotation_v2_20261104/samples.jsonl').open(encoding='utf-8') if x.strip()]
 replay=[json.loads(x) for x in (TASK/'output/person_rule_replay1000_20261103/sample.jsonl').open(encoding='utf-8') if x.strip()]
 blocked_pairs={tuple(sorted((r.get('left_id') or r['decision']['left_id'],r.get('right_id') or r['decision']['right_id']))) for r in previous+replay if r.get('kind','person')=='person'}
 blocked_asins={r[s]['asin'] for r in previous if r.get('kind','person')=='person' for s in ['left','right']}
 rng=random.Random(SEED);metrics={(r[0],r[1]):r[2] for r in b.execute('SELECT * FROM progress_metric')}
 movie_n=sum(v for (s,k),v in metrics.items() if s=='decision:movie');hi=b.execute('SELECT max(rowid) FROM decision').fetchone()[0]
 ids=rng.sample(range(movie_n+1,hi+1),40000);pool=[]
 for i in range(0,len(ids),250):
  chunk=ids[i:i+250];pool.extend(dict(r) for r in b.execute('SELECT rowid rid,* FROM decision WHERE rowid IN ('+','.join('?'*len(chunk))+')',chunk))
 rng.shuffle(pool)
 credits={};products={};groups={}
 def credit(cid):
  if cid not in credits:credits[cid]=json.loads(b.execute('SELECT payload FROM credit WHERE cid=?',(cid,)).fetchone()[0])
  return credits[cid]
 def group(cid):
  if cid not in groups:
   r=c.execute('SELECT person_id FROM person_group WHERE cid=?',(cid,)).fetchone();groups[cid]=r[0] or cid
  return groups[cid]
 def product(asin):
  if asin not in products:products[asin]=json.loads(b.execute('SELECT payload FROM product WHERE asin=?',(asin,)).fetchone()[0])
  return products[asin]
 chosen=[];used=set(blocked_pairs);use=collections.Counter()
 def add(r,stratum,tag,new=None):
  a,z=r['left_id'],r['right_id'];pair=tuple(sorted((a,z)))
  if pair in used or {credit(a)['asin'],credit(z)['asin']}&blocked_asins:return False
  gs={group(a),group(z)}
  if any(use[g]>=2 for g in gs):return False
  used.add(pair);use.update(gs)
  chosen.append(dict(case_id='N'+f'{len(chosen)+1:03d}',stratum=stratum,case_type=tag,decision=r,revision=new))
  return True
 def take(n,predicate,stratum,tag):
  got=0
  for r in pool:
   if not predicate(r):continue
   rev=c.execute('SELECT * FROM decision_revision WHERE source_rowid=?',(r['rid'],)).fetchone()
   if stratum=='auto_new' and (not rev or rev['effective_decision']!='suggest_merge'):continue
   if stratum=='auto_relaxed' and (not rev or rev['rule_version']!='person-cross-work-unique-nconst-v2-no-component-veto' or rev['effective_decision']!='suggest_merge'):continue
   if stratum in {'review','negative','low'} and group(r['left_id'])==group(r['right_id']):continue
   if stratum=='review' and rev:continue
   if add(r,stratum,tag,dict(rev) if rev else None):got+=1
   if got==n:return
  raise RuntimeError((stratum,got,n))
 take(8,lambda r:r['decision']=='review','auto_relaxed','取消整簇否决后合并')
 take(12,lambda r:r['decision']=='review','auto_new','跨作品身份依据合并')
 take(20,lambda r:r['decision']=='suggest_merge' and not r['cluster_decision'],'auto_old','原规则已合并')
 take(25,lambda r:r['decision']=='review' and json.loads(r['features']).get('name_jaro',0)>=.9,'review','近似署名或身份依据不足')
 take(15,lambda r:r['decision']=='do_not_merge' and json.loads(r['features']).get('name_jaro',0)>=.85,'negative','近似姓名不合并')
 take(10,lambda r:r['decision']=='not_displayed' and json.loads(r['features']).get('name_jaro',0)>=.65,'low','低相似度未展示')
 got=0
 for x in list(chosen):
  asin=credit(x['decision']['left_id'])['asin']
  cs=[credit(r[0]) for r in b.execute('SELECT cid FROM credit WHERE cid>=? AND cid<?',(asin+'|',asin+'}'))]
  rng.shuffle(cs)
  for i,a in enumerate(cs):
   for z in cs[i+1:]:
    left,right=sorted((a['cid'],z['cid']),reverse=True)
    if group(left)==group(right):continue
    if b.execute("SELECT 1 FROM decision WHERE kind='person' AND left_id=? AND right_id=?",(left,right)).fetchone():continue
    r=dict(rid=None,kind='person',left_id=left,right_id=right,decision='not_candidate',cluster_decision=None,reason='同商品未进入旧候选的独立配对',features='{}',batch_no=None)
    if add(r,'outside','未入候选的同作品不同署名'):got+=1;break
   if got>=10:break
  if got>=10:break
 assert got==10 and len(chosen)==100
 for x in chosen:
  for label,field in [('left','left_id'),('right','right_id')]:
   cr=credit(x['decision'][field]);p=product(cr['asin']);assertions=[json.loads(r[0]) for r in b.execute('SELECT payload FROM source_assertion WHERE asin=?',(cr['asin'],))]
   ident=identity(cr,p,assertions)
   x[label]=dict(asin=cr['asin'],credit=cr,product=p,identity=ident,assertions=assertions,person_group=group(cr['cid']))
  x['decision']['features']=json.loads(x['decision']['features'])
  x['pair_decision']=(x['revision']['effective_decision'] if x['revision'] else x['decision']['cluster_decision'] or x['decision']['decision'])
  x['effective_decision']='suggest_merge' if x['left']['person_group']==x['right']['person_group'] else x['pair_decision']
 raw=''.join(json.dumps(x,ensure_ascii=False)+'\n' for x in chosen).encode('utf-8');(OUT/'samples.jsonl').write_bytes(raw)
 manifest=dict(seed=SEED,sample_sha256=hashlib.sha256(raw).hexdigest(),rule=json.loads(state['signature'])['rule'],source_signature=json.loads(state['signature']),counts=dict(collections.Counter(x['stratum'] for x in chosen)),max_pairs_per_observed_person=2,previous_exact_pairs_excluded=len(blocked_pairs),previous_review_products_excluded=len(blocked_asins),limitation='Feature-stratified challenge sample, not a population accuracy estimate; real identities may overlap other development samples.')
 (OUT/'manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2),encoding='utf-8')
 for x in chosen:
  a,z=x['left'],x['right'];print(x['case_id'],x['stratum'],a['credit']['name'],'/',z['credit']['name'],'|',a['product']['title'],'/',z['product']['title'],'|',a['identity']['name_ids'],z['identity']['name_ids'])
 b.close();c.close()

if __name__=='__main__':main()
