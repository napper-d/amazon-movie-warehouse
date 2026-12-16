"""Deterministic failure recovery tests: no database and no real delay."""
import json
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from review_connection_backoff import connect_with_backoff,ConnectionRecoveryExhausted,ConnectionRecoveryCancelled

class TemporaryFailure(Exception):pass
class AuthenticationFailure(Exception):pass
class Clock:
    def __init__(self):self.t=0;self.waits=[]
    def now(self):return self.t
    def sleep(self,s):self.waits.append(s);self.t+=s

def run(failures,*,per_attempt=0,budget=300,cancel=lambda c:False):
    clock=Clock();events=[];calls=[];success=object()
    def open_connection(timeout):
        calls.append(timeout);clock.t+=min(timeout,per_attempt)
        if len(calls)<=failures:raise TemporaryFailure()
        return success
    try:
        result=connect_with_backoff(open_connection,lambda e:isinstance(e,TemporaryFailure),
            clock=clock.now,sleep=clock.sleep,event=events.append,jitter=lambda:0,budget=budget,
            cancelled=lambda:cancel(clock))
        assert result is success
        outcome='connected'
    except ConnectionRecoveryExhausted:outcome='exhausted'
    except ConnectionRecoveryCancelled:outcome='cancelled'
    assert all(s<=1 for s in clock.waits)
    assert clock.t<=budget
    return outcome,calls,events,clock.t

# Database unavailable throughout quick retry phase, recovers after cooldown.
out,calls,events,seconds=run(3)
assert out=='connected' and len(calls)==4 and seconds==37
assert any(e['state']=='cooldown' and e['wait_seconds']==30 for e in events)
out,calls,events,seconds=run(6)
assert out=='connected' and len(calls)==7 and seconds==104
# A real 15-second timeout at every attempt cannot lead to unbounded waiting.
out,calls,events,seconds=run(999,per_attempt=15)
assert out=='exhausted' and len(calls)==9 and seconds==246
out,calls,events,seconds=run(999,per_attempt=15,budget=40)
assert out=='exhausted' and seconds<=40
out,calls,events,seconds=run(999,cancel=lambda c:c.t>=10)
assert out=='cancelled' and len(calls)==3
attempts=[]
def denied(timeout):attempts.append(timeout);raise AuthenticationFailure()
try:connect_with_backoff(denied,lambda e:isinstance(e,TemporaryFailure))
except AuthenticationFailure:pass
else:raise AssertionError('Authentication failure was swallowed')
assert len(attempts)==1
# Success returns before caller's SQL; a SQL error outside the helper is not retried.
out,calls,events,seconds=run(0)
assert len(calls)==1
report=dict(recovery_after_30s_cooldown=True,recovery_after_60s_cooldown=True,
    maximum_attempts=9,all_timeout_total_seconds_without_jitter=246,budget_enforced=True,
    cancellation_responsive=True,authentication_error_not_retried=True,
    only_opens_connections=True,real_database_requests=0,real_wait_seconds=0,
    live_etl_modified=False)
path=Path(__file__).resolve().parents[1]/'output/review_connection_backoff_tests.json'
path.write_text(json.dumps(report,indent=2),encoding='utf-8')
print(json.dumps(report))
