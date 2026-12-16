"""Bounded connection recovery for the review ETL's connection-opening step.

open_connection(timeout_seconds) must ONLY establish a connection. Never wrap
SQL, reads, writes, or COMMIT in this helper. Events must not include credentials.
"""
import math
import random
import time


class ConnectionRecoveryCancelled(RuntimeError):
    pass


class ConnectionRecoveryExhausted(RuntimeError):
    pass


def connect_with_backoff(open_connection, retryable, *, quick_delays=(2,5),
                         cooldowns=(30,60), timeout=15, budget=300,
                         cancelled=lambda:False, event=lambda value:None,
                         clock=time.monotonic, sleep=time.sleep,
                         jitter=lambda:random.uniform(0,3)):
    """At most 9 connection attempts; success returns the original connection.

    Each round has 3 attempts (2s/5s quick waits); rounds have 30s/60s cooldowns.
    Cooldowns add up to 3s of jitter to avoid synchronizing multiple clients.
    Waiting checks cancellation at least once per second. The opener must honor
    its timeout argument; no Python wrapper can interrupt arbitrary blocking code.
    """
    if timeout<1 or budget<1 or any(x<0 for x in (*quick_delays,*cooldowns)):
        raise ValueError('Invalid connection recovery limits')
    start=clock();attempt=0;last=None

    def check():
        if cancelled():
            event(dict(state='cancelled',attempt=attempt))
            raise ConnectionRecoveryCancelled('Connection recovery cancelled; checkpoint unchanged')

    def wait(seconds,state,round_no):
        end=clock()+seconds
        event(dict(state=state,attempt=attempt,round=round_no,wait_seconds=round(seconds,3)))
        while clock()<end:
            check()
            remaining=budget-(clock()-start)
            if remaining<=0:return False
            sleep(min(1,end-clock(),remaining))
        return True

    for round_index in range(len(cooldowns)+1):
        for local in range(len(quick_delays)+1):
            check()
            remaining=budget-(clock()-start)
            if remaining<1:break
            attempt+=1
            limit=max(1,min(timeout,math.floor(remaining)))
            event(dict(state='connecting',attempt=attempt,round=round_index+1,timeout_seconds=limit))
            try:
                connection=open_connection(limit)
            except Exception as error:
                if not retryable(error):raise
                last=error
                event(dict(state='transient_failure',attempt=attempt,round=round_index+1,error_type=type(error).__name__))
            else:
                event(dict(state='connected',attempt=attempt,round=round_index+1,elapsed_seconds=round(clock()-start,3)))
                return connection
            if local<len(quick_delays) and not wait(quick_delays[local],'quick_wait',round_index+1):break
        if round_index<len(cooldowns):
            if not wait(cooldowns[round_index]+max(0,min(3,jitter())),'cooldown',round_index+1):break
    event(dict(state='exhausted',attempt=attempt,elapsed_seconds=round(clock()-start,3)))
    raise ConnectionRecoveryExhausted('Connection recovery exhausted; committed checkpoint unchanged') from last
