"""Count requested title keys against all currently committed source products."""
import json
from collections import Counter
from pathlib import Path
import staging
from test_imdb_pilot import keys

TASK=Path(__file__).resolve().parents[1]
OUT=TASK/'output/imdb_pilot1000_v2'


def main():
    OUT.mkdir(parents=True,exist_ok=True)
    target=OUT/'local_title_counts.json'
    if target.exists():
        print('Reusing frozen local title counts',flush=True);return
    products=json.loads((TASK/'output/imdb_pilot1000/sample.json').read_text(encoding='utf-8'))
    requested=set().union(*(keys(p) for p in products if p['page_status']=='valid_product'))
    rid=products[0]['run_id']; counts=Counter(); n=0
    with staging.connect('postgres',OUT,readonly=True) as c:
        c.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ')
        last=c.execute('SELECT last_batch FROM stage3.etl_run WHERE run_id=%s',(rid,)).fetchone()[0]
        with c.cursor(name='imdb_title_counts') as cur:
            cur.execute('''SELECT normalized_title,raw_title FROM stage3.product
              WHERE run_id=%s AND batch_no<=%s AND page_status='valid_product' ''',(rid,last))
            for title,raw in cur:
                n+=1
                counts.update(keys(dict(normalized_title=title,raw_title=raw,fields={}))&requested)
    obj=dict(upstream_run_id=rid,upstream_last_batch=last,valid_products_counted=n,
             scope='all committed valid product primary titles, one count per product per key',
             counts={key:counts[key] for key in sorted(requested)})
    target.write_text(json.dumps(obj,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({k:v for k,v in obj.items() if k!='counts'}),flush=True)


if __name__=='__main__':main()
