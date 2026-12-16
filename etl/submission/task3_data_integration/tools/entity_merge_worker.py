"""One authenticated local Windows pipe worker, owned by the foreground launcher."""
import contextlib
import ctypes
from ctypes import wintypes
import io
import json
from multiprocessing.connection import Listener
import os
from pathlib import Path
import threading
import traceback


def watch_owner():
    kernel=ctypes.WinDLL('kernel32',use_last_error=True)
    kernel.OpenProcess.restype=wintypes.HANDLE
    kernel.OpenProcess.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.DWORD]
    kernel.WaitForSingleObject.argtypes=[wintypes.HANDLE,wintypes.DWORD]
    kernel.GetProcessTimes.argtypes=[wintypes.HANDLE]+[ctypes.POINTER(wintypes.FILETIME)]*4
    handle=kernel.OpenProcess(0x00100000|0x1000,False,int(os.environ['MERGE_OWNER_PID']))
    if not handle:raise OSError(ctypes.get_last_error(),'Cannot verify the foreground launcher')
    times=[wintypes.FILETIME() for _ in range(4)]
    if not kernel.GetProcessTimes(handle,*[ctypes.byref(t) for t in times]):raise OSError('Cannot verify launcher creation time')
    created=(times[0].dwHighDateTime<<32)|times[0].dwLowDateTime
    if str(created)!=os.environ['MERGE_OWNER_CREATED']:raise RuntimeError('Launcher PID was reused')
    def wait():
        # A handle binds the original process identity; no PID-only liveness guesses.
        while True:
            state=kernel.WaitForSingleObject(handle,2000)
            if state==0 or Path(os.environ['MERGE_WORKER_STOP']).exists():os._exit(0)
            if state!=258:os._exit(1)
    threading.Thread(target=wait,daemon=True).start()


def main():
    watch_owner()
    import entity_merge_etl as etl
    address=os.environ['MERGE_PIPE'];secret=bytes.fromhex(os.environ['MERGE_SESSION_TOKEN'])
    with Listener(address=address,family='AF_PIPE',authkey=secret) as listener:
        info=dict(ready=True,pid=os.getpid(),address=address)
        etl.atomic(Path(os.environ['MERGE_WORKER_READY']),info)
        etl.atomic(Path(os.environ['MERGE_WORK_DIR'])/'worker_connection.json',info)
        while True:
            with listener.accept() as connection:
                request=connection.recv()
                if request.get('ping'):connection.send(dict(exit_code=0,output='Merge worker ready.\n'));continue
                if request.get('shutdown'):connection.send(dict(exit_code=0,output=''));break
                output=io.StringIO()
                try:
                    args=etl.parser().parse_args(request['argv'])
                    args.work=args.work.resolve();args.source_work=args.source_work.resolve()
                    if str(args.work)!=os.environ['MERGE_WORK_DIR']:raise ValueError('Worker is bound to another output directory')
                    if args.max_batches<0:raise ValueError('Negative batch limit')
                    with contextlib.redirect_stdout(output),contextlib.redirect_stderr(output):
                        if args.action=='check':raise ValueError('Preflight runs before worker startup')
                        {'init':etl.initialize,'compute':etl.compute,'commit':etl.commit,'finish':etl.finish,'status':etl.status}[args.action](args)
                    response=dict(exit_code=0,output=output.getvalue())
                except BaseException:
                    response=dict(exit_code=1,output=output.getvalue()+traceback.format_exc())
                connection.send(response)


if __name__=='__main__':main()
