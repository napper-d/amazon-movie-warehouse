"""Exercise production pg() with fake connection failures and a virtual clock."""
import json,os,sys,uuid
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
import review_clean_etl as e
import review_connection_backoff as b
import psycopg
folder=e.TASK/'output'/('backoff_integration_'+uuid.uuid4().hex);folder.mkdir()
old=os.environ.get('REVIEW_CONNECTION_WORK');os.environ['REVIEW_CONNECTION_WORK']=str(folder)
original_connect=psycopg.connect;original_backoff=b.connect_with_backoff
clock=[0.0];calls=[];result=object()
def wait(s):clock[0]+=s
def recovering(*args,**kwargs):
    calls.append(kwargs)
    if len(calls)<=3:raise psycopg.errors.ConnectionTimeout('synthetic timeout')
    return result
def virtual(*args,**kwargs):
    return original_backoff(*args,**kwargs,clock=lambda:clock[0],sleep=wait,jitter=lambda:0)
try:
    psycopg.connect=recovering;b.connect_with_backoff=virtual
    assert e.pg() is result
    assert len(calls)==4 and clock[0]==37
    assert all('default_transaction_read_only=on' in c['options'] and c['connect_timeout']<=15 for c in calls)
    state=e.read(folder/'connection_state.json');assert state['state']=='connected' and state['attempt']==4
    denied=[]
    def password(*args,**kwargs):denied.append(1);raise psycopg.errors.InvalidPassword('synthetic auth failure')
    psycopg.connect=password
    try:e.pg()
    except psycopg.errors.InvalidPassword:pass
    else:raise AssertionError('Authentication failure must escape')
    assert len(denied)==1
    (folder/'stop_after_batch.flag').touch()
    calls.clear();psycopg.connect=recovering
    try:e.pg()
    except b.ConnectionRecoveryCancelled:pass
    else:raise AssertionError('Stop flag must cancel recovery')
    assert not calls
finally:
    psycopg.connect=original_connect;b.connect_with_backoff=original_backoff
    if old is None:os.environ.pop('REVIEW_CONNECTION_WORK',None)
    else:os.environ['REVIEW_CONNECTION_WORK']=old
report=dict(after_cooldown_recovered=True,connection_only=True,readonly_preserved=True,
    auth_failure_not_retried=True,stop_flag_cancels_before_connect=True,real_db_requests=0)
e.atomic(folder/'verification.json',report)
print(json.dumps(report))
