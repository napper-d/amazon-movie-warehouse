"""Continue the isolated kill test, verify idempotence/parity, then time 100k rows."""
from pathlib import Path
import argparse
import json
import subprocess
import sys
import time

TASK=Path(__file__).resolve().parents[1]
ROOT=TASK.parent
sys.path.insert(0,str(TASK/'tools'))
from run_resumable_extract import build_dsn,settings,psycopg,sql,checkpoint

parser=argparse.ArgumentParser()
parser.add_argument('--suffix',default=time.strftime('%Y%m%d_%H%M%S'))
options=parser.parse_args()
schema='task1_resume_verify_'+options.suffix
bench='task1_resume_benchmark_'+options.suffix
work=TASK/'output'/schema

def execute(target,limit,directory,extra=(),success=True):
    args=[sys.executable,str(TASK/'tools/run_resumable_extract.py'),'--schema',target,'--limit',str(limit),'--work',str(directory)]
    result=subprocess.run(args+list(extra),check=success,capture_output=True,text=True,encoding='utf-8')
    data=json.loads(result.stdout.strip().splitlines()[-1]);print(json.dumps(data),flush=True);return data

interrupted=execute(schema,20000,work,('--fail-after','7500','--kill-at','5000'),False)
assert interrupted['test_process_killed'] and interrupted['after']==5000
resume=execute(schema,20000,work)
assert resume['before']==5000 and resume['after']==20000 and resume['added']==15000
repeat=execute(schema,20000,work)
assert repeat['before']==repeat['after']==20000 and repeat['added']==0
columns=['product_id','reviewer_id','profile_name','helpfulness_raw','helpfulness_numerator',
         'helpfulness_denominator','review_score','review_time_epoch','review_summary','review_text','record_status','error_message','source_file']
with psycopg.connect(build_dsn(vars(settings)),connect_timeout=5,options='-c default_transaction_read_only=on -c statement_timeout=45000') as c:
    differing=c.execute(sql.SQL('SELECT count(*) FROM {}.review_raw a JOIN staging.review_raw b USING(source_row_num) WHERE ROW({}) IS DISTINCT FROM ROW({})').format(sql.Identifier(schema),sql.SQL(',').join(sql.Identifier('a',x) for x in columns),sql.SQL(',').join(sql.Identifier('b',x) for x in columns))).fetchone()[0]
    assert differing==0
    assert c.execute(sql.SQL('SELECT count(distinct source_review_id) FROM {}.review_source_identity').format(sql.Identifier(schema))).fetchone()[0]==20000
benchmark=execute(bench,100000,TASK/'output'/bench)
assert benchmark['before']==0 and benchmark['after']==100000
report=dict(forced_kill_checkpoint=5000,resume=resume,idempotence=repeat,
            compared_columns=columns,compared_records=20000,source_value_differences=differing,
            stable_source_ids=20000,benchmark=benchmark,
            full_estimate_seconds=7911684/benchmark['rows_per_second'],
            benchmark_scope='first 100000 actual records; native PDI+PostgreSQL, 5000-row commits, separate schema; process wall time includes JVM startup, source hash timed separately')
(work/'verification.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
print(json.dumps({'verified':True,'rows_per_second':benchmark['rows_per_second'],'full_estimate_seconds':report['full_estimate_seconds']}),flush=True)
