"""Ensure progress never scans review history; storage preflight creates no output."""
from contextlib import contextmanager,redirect_stdout
import io
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import uuid
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
import review_clean_etl as e

root=e.TASK/'output'
latest=max((root/'review_etl_verification').glob('*/verification.json'),key=lambda p:p.stat().st_mtime)
work=latest.parent/'real1000'
a=SimpleNamespace(work=work,pilot_input=e.rules.OUT,min_free_gb=8)
sql=[];original=e.database
@contextmanager
def traced(*args,**kw):
    with original(*args,**kw) as c:
        c.set_trace_callback(sql.append)
        yield c
e.database=traced
out=io.StringIO()
with redirect_stdout(out):s=e.status(a,emit='compact')
assert len(out.getvalue())<160
assert not any('COUNT(' in q.upper() or 'GROUP BY' in q.upper() or 'FROM REVIEW ' in q.upper() for q in sql)
log=work/'batch_events.jsonl'
log.write_bytes(b' '* (2*1024**2))
with redirect_stdout(io.StringIO()):e.status(a,emit='compact')
assert (work/'batch_events.1.jsonl').exists() and log.stat().st_size<512
assert json.loads(log.read_text())['processed']==1000
with redirect_stdout(out:=io.StringIO()):e.status(a)
assert json.loads(out.getvalue())['logical_count']==s['logical_count']
probe=root/('space_check_'+uuid.uuid4().hex)/'nested'
a.work=probe
disk=e.shutil.disk_usage
try:
    e.shutil.disk_usage=lambda _:SimpleNamespace(free=34*1024**3)
    p=e.storage_plan(a,dict(source=dict(total=7911684)))
    assert not p['ready'] and p['shortfall_bytes']>0
    try:e.require_storage(a,dict(source=dict(total=7911684)))
    except RuntimeError as err:assert 'BEFORE Kitchen' in str(err) and 'GiB' in str(err)
    else:raise AssertionError('Disk rejection missing')
    assert not probe.parent.exists()
    e.shutil.disk_usage=lambda _:SimpleNamespace(free=150*1024**3)
    assert e.require_storage(a,dict(source=dict(total=7911684)))['ready']
finally:e.shutil.disk_usage=disk
result=dict(progress_sql=sql,history_scan=False,compact_output=True,json_cli_preserved=True,
    bounded_audit_rotation=True,space_rejection_before_output=True,ample_space_accepted=True)
e.atomic(root/'review_logging_unit_20261103.json',result)
print(e.dumps(result))
