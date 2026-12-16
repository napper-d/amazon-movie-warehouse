"""Windows rename regression using the real publisher and monitor reader."""
import ast
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import subprocess
import time
import uuid
import threading
from unittest.mock import patch

TASK=Path(__file__).resolve().parents[1]


def main():
    if os.name!='nt':raise RuntimeError('Windows file-sharing verification requires Windows')
    work=TASK/'output/entity_merge_verification'/('monitor_sharing_'+uuid.uuid4().hex[:8])
    work.mkdir(parents=True)
    # Execute the actual small publisher without importing matching libraries.
    tree=ast.parse((TASK/'tools/entity_merge_etl.py').read_text(encoding='utf-8'))
    function=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='atomic')
    scope=dict(Path=Path,os=os,uuid=uuid,time=time,dumps=lambda v:json.dumps(v))
    exec(compile(ast.Module(body=[function],type_ignores=[]),'<production atomic>','exec'),scope)
    publish=scope['atomic'];target=work/'latest.json';publish(target,dict(seq=0))
    kernel=ctypes.WinDLL('kernel32',use_last_error=True)
    kernel.CreateFileW.argtypes=[wintypes.LPCWSTR,wintypes.DWORD,wintypes.DWORD,wintypes.LPVOID,wintypes.DWORD,wintypes.DWORD,wintypes.HANDLE]
    kernel.CreateFileW.restype=wintypes.HANDLE
    kernel.CloseHandle.argtypes=[wintypes.HANDLE]
    def open_reader(share):
        handle=kernel.CreateFileW(str(target),0x80000000,share,None,3,0,None)
        if handle==wintypes.HANDLE(-1).value:raise ctypes.WinError(ctypes.get_last_error())
        return handle
    blocked=False;handle=open_reader(3) # FILE_SHARE_READ | FILE_SHARE_WRITE
    try:
        # Force retries to exhaust without spending the real retry interval.
        with patch.object(time,'sleep',return_value=None):
            try:publish(target,dict(seq=1))
            except PermissionError:blocked=True
    finally:kernel.CloseHandle(handle)
    assert blocked and json.loads(target.read_text())['seq']==0
    handle=open_reader(7) # Windows may still transiently deny replacement.
    released=threading.Timer(.15,lambda:kernel.CloseHandle(handle));released.start()
    publish(target,dict(seq=1));released.join()
    assert json.loads(target.read_text())['seq']==1
    script=work/'read_stress.ps1'
    script.write_text('''param([string]$Monitor,[string]$Work)
$ErrorActionPreference='Stop'
$tokens=$null;$errors=$null
$tree=[Management.Automation.Language.Parser]::ParseFile($Monitor,[ref]$tokens,[ref]$errors)
if($errors.Count){throw 'Monitor syntax failed'}
$fn=$tree.Find({param($node) $node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Read-MergeProgress'},$true)
. ([scriptblock]::Create($fn.Extent.Text))
[IO.File]::WriteAllText((Join-Path $Work 'reader.ready'),'ready')
for($i=0;$i -lt 2000;$i++){
    $s=Read-MergeProgress (Join-Path $Work 'latest.json')
    if($null -eq $s.seq){throw 'Incomplete JSON'}
}
''',encoding='utf-8-sig')
    child=subprocess.Popen(['powershell.exe','-NoProfile','-ExecutionPolicy','Bypass','-File',str(script),
                            '-Monitor',str(TASK/'watch-merge-progress.ps1'),'-Work',str(work)],
                           stdout=subprocess.PIPE,stderr=subprocess.PIPE)
    try:
        deadline=time.monotonic()+30
        while not (work/'reader.ready').exists():
            if child.poll() is not None or time.monotonic()>deadline:raise RuntimeError('Reader failed to start')
            time.sleep(.02)
        for seq in range(2,502):publish(target,dict(seq=seq));time.sleep(.001)
        out,err=child.communicate(timeout=30)
        assert child.returncode==0,(out,err)
    finally:
        if child.poll() is None:child.kill();child.communicate()
    result=dict(work=str(work),old_share_mode_reproduces_permission_error=True,
                replacement_after_transient_reader_lock=True,production_monitor_reads=2000,
                concurrent_atomic_replacements=500,complete_json_reads=True)
    (work/'result.json').write_text(json.dumps(result,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(result,indent=2))


if __name__=='__main__':main()
