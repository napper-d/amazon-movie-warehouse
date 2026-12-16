"""Read-only production preflight and historical failure classification replay."""
import datetime
import json
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scrapy/amazon_pages'))
from amazon_pages.utils.stage2_db import connect
from amazon_pages.utils.state_io import read_json,completed_chunk
from amazon_pages.utils import windows_runtime


def main():
    out=ROOT/'output/stability_review'
    out.mkdir(exist_ok=True)
    r={'checked_at':datetime.datetime.now(datetime.timezone.utc).isoformat(),
       'production_database_writes':0,'website_requests':0}
    try:
        with connect(options='-c default_transaction_read_only=on -c statement_timeout=5000') as c:
            counts=c.execute('SELECT (SELECT count(*) FROM crawl.crawl_queue),'
                '(SELECT count(*) FROM crawl.crawl_attempts),(SELECT count(*) FROM crawl.page_evidence),'
                '(SELECT count(*) FROM crawl.page_fields)').fetchone()
            r['database_counts']=dict(zip(('queue','attempts','evidence','fields'),counts))
            r['queue_states']=dict(c.execute('SELECT crawl_status,count(*) FROM crawl.crawl_queue GROUP BY crawl_status').fetchall())
            r['running_attempts']=c.execute("SELECT count(*) FROM crawl.crawl_attempts WHERE outcome='running'").fetchone()[0]
    except Exception as e:
        r['database_error_type']=type(e).__name__
    try:
        path=ROOT/'deploy/windows/runtime.local.json'
        snapshot=windows_runtime.watch_snapshot(windows_runtime.load_config(path),path)
        r['worker_process_alive']=snapshot.get('latest_worker_process_alive')
        r['worker_state']=snapshot.get('latest_worker',{}).get('state')
        r['status_errors']=snapshot.get('status_errors',[])
    except Exception as e:
        r['runtime_error_type']=type(e).__name__
    r['source_pause']=read_json(ROOT/'output/stage3/source_pause.json')
    r['collector_lock_present']=(ROOT/'output/stage3/small_batch.lock').exists()
    p=ROOT/'output/stage18/parallel_9ff379fd9c66462cb85e6d099a7988e1/worker_07/chunk_00001'
    value,reason,_=completed_chunk(p,0,(p/'asins.txt').read_text('utf-8').splitlines())
    r['historical_replay']={'old_stop_reason':value.get('stop_reason'),
                          'current_classification':reason,'historical_files_changed':False}
    latest=read_json(ROOT/'output/stage18/latest.json')
    report=read_json(latest['report'])
    r['latest_batch']={key:report.get(key) for key in ('batch_id','started_at','finished_at',
        'stop_reason','outcome_counts','acquired_products','pending_recovery','interrupted_attempts_closed')}
    r['latest_batch']['worker_locks_present']=[str(p) for p in Path(latest['report']).parent.glob('worker_*/captures/single_live.lock')]
    (out/'preflight.json').write_text(json.dumps(r,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(r,ensure_ascii=True))


if __name__=='__main__':main()
