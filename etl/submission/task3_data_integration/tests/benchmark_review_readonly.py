"""Read-only candidate benchmark; does not alter production code or checkpoints."""
import hashlib,inspect,json,sys,time
from pathlib import Path
from types import SimpleNamespace
TASK=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(TASK/'tools'));sys.path.insert(0,str(TASK.parent/'task2_page_collection/scrapy/amazon_pages'))
import review_clean_etl as e
from amazon_pages import settings
from amazon_pages.utils.db import build_dsn
import psycopg
from psycopg.rows import dict_row
m=e.read(TASK/'output/review_clean_full/manifest.json')
connect_times=[]
def connect():
    st=time.perf_counter()
    c=psycopg.connect(build_dsn(vars(settings)),hostaddr='127.0.0.1',connect_timeout=15,row_factory=dict_row,
        options='-c default_transaction_read_only=on -c statement_timeout=60000',application_name='review_readonly_benchmark')
    connect_times.append(round(time.perf_counter()-st,3));return c
source=inspect.getsource(e.source_rows)
reports=[]
for fetch,limit in [(1,5000),(64,5000),(64,10000)]:
    env=dict(vars(e),pg=connect)
    exec(source.replace('cur.itersize=1','cur.itersize='+str(fetch)),env)
    h=hashlib.sha256();n=0;size=0;st=time.perf_counter()
    for r in env['source_rows'](SimpleNamespace(mode='full',batch_rows=limit),m,dict(stage='clean',last_source=195000)):
        data=e.dumps(r).encode();h.update(data);n+=1;size+=len(data)
    reports.append(dict(fetch_rows=fetch,row_limit=limit,rows=n,bytes=size,seconds=round(time.perf_counter()-st,3),sha256=h.hexdigest()))
    print(e.dumps(reports[-1]),flush=True)
assert reports[0]['sha256']==reports[1]['sha256']
e.atomic(TASK/'output/review_readonly_benchmark_20261103.json',dict(readonly=True,connect_seconds=connect_times,runs=reports))
