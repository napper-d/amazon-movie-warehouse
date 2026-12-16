"""Interactive, bounded restart of stopped assignments; never stops running collectors."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import uuid
import server_status as status_tool

ROOT = Path(__file__).resolve().parents[1]
JOBS = {'A': ('47.111.159.50','aliyun01','server70000_20261027_a'),
        'B': ('47.111.159.50','aliyun01','server70000_20261027_b'),
        'C': ('47.110.161.141','aliyun02','server70000_20261027_c')}
DRIVER = r'''
import datetime,fcntl,json,os,subprocess,sys,time
from pathlib import Path
root=Path(sys.argv[1]); operation=sys.argv[2]
control=root/'.restart-control'; report=control/'latest.json'
def now(): return datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).isoformat()
result={'operation':operation,'assignment':root.name,'started_at':now(),'state':'preparing'}
def save(state,**values):
 result.update(state=state,updated_at=now(),**values)
 tmp=control/(operation+'.tmp'); tmp.write_text(json.dumps(result,ensure_ascii=False,indent=2)); os.replace(tmp,report)
def inspect():
 return json.loads(subprocess.check_output(['docker','inspect',root.name+'-collector-1'],text=True,timeout=20))[0]
with (control/'operation.lock').open('a+') as lock:
 try: fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
 except BlockingIOError:
  print('Another restart is already active.'); sys.exit(2)
 try:
  c=inspect(); state=c['State']
  if state['Running'] or state['Status'] not in ('exited','created'):
   save('skipped',reason='container_not_stopped'); sys.exit(0)
  data=root/'data'
  if (data/'STOP').exists():
   save('blocked',reason='operator_STOP_present'); sys.exit(0)
  old=json.loads((data/'status.json').read_text()); baseline=old['completed_attempts']
  if old.get('state')=='finished' or old.get('remaining')==0:
   save('skipped',reason='assignment_completed'); sys.exit(0)
  cfg=json.loads((root/'config/collector.json').read_text())
  import shutil
  if shutil.disk_usage(data).free<cfg['min_free_gb']*1024**3:
   save('blocked',reason='insufficient_disk_space'); sys.exit(0)
  compose=['docker','compose','-p',root.name]
  resolved=json.loads(subprocess.check_output(compose+['config','--format','json'],cwd=root,text=True,timeout=30))
  image=resolved['services']['collector']['image']
  image_id=subprocess.check_output(['docker','image','inspect',image,'--format','{{.Id}}'],text=True,timeout=20).strip()
  if image_id!=c['Image']:
   save('blocked',reason='configured_image_differs_deploy_separately'); sys.exit(0)
  incomplete=[p.name for p in (data/'captures').iterdir() if p.is_dir() and not (p/'COMPLETE.json').exists()]
  save('checking',baseline=baseline,incomplete_count=len(incomplete),incomplete_captures=incomplete)
  actions=['recover','resume'] if incomplete else ['resume']
  for action in actions:
   if (data/'STOP').exists(): save('blocked',reason='operator_STOP_present'); sys.exit(0)
   if inspect()['State']['Running']: save('skipped',reason='container_started_elsewhere'); sys.exit(0)
   save(action)
   # Existing CLI preserves evidence; recover marks uncertain attempts interrupted.
   if action=='resume':
    # Check STOP again after the slow Store load; do not blindly clear a newly
    # placed manual stop via the general-purpose operator resume CLI.
    code="from pathlib import Path\nimport json\nfrom collector.cli import config\nfrom collector.storage import Store,read_asins,single_writer\nc=config('/app/config/collector.json',{})\nr=Path(c['data'])\nwith single_writer(r):\n s=Store(r,read_asins(c['input']),c['node_id'],c['assignment_id'],c['base_url'])\n if (r/'STOP').exists(): raise ValueError('operator STOP present')\n print(json.dumps(s.resume()))\n"
    command=compose+['run','--rm','--no-deps','-T','--entrypoint','python','collector','-c',code]
   else:
    command=compose+['run','--rm','--no-deps','-T','collector',action,'--config','/app/config/collector.json']
   p=subprocess.run(command,cwd=root,timeout=1800)
   if p.returncode: raise RuntimeError(action+' failed, exit '+str(p.returncode))
  if (data/'STOP').exists(): save('blocked',reason='operator_STOP_present'); sys.exit(0)
  if inspect()['State']['Running']: save('skipped',reason='container_started_elsewhere'); sys.exit(0)
  baseline=json.loads((data/'status.json').read_text())['completed_attempts']
  subprocess.run(['docker','start',root.name+'-collector-1'],check=True,timeout=30)
  save('loading',baseline_after_recovery=baseline)
  deadline=time.monotonic()+1800
  while time.monotonic()<deadline:
   state=inspect()['State']; current=json.loads((data/'status.json').read_text())
   save('loading',container_state=state['Status'],task=current)
   if not state['Running']:
    save('failed',reason='container_exited_after_start',runtime=state); break
   if current['completed_attempts']>baseline:
    save('verified',reason='new_capture_observed'); break
   if current.get('state')=='finished': save('verified',reason='assignment_completed'); break
   time.sleep(8)
  else: save('started_unverified',reason='no_new_capture_within_30_minutes')
 except Exception as exc:
  save('failed',reason=str(exc))
'''


def remote(host, program):
    ssh = Path(os.environ.get('WINDIR','C:/Windows'))/'System32/OpenSSH/ssh.exe'
    executable = str(ssh) if ssh.is_file() else shutil.which('ssh')
    if not executable: raise RuntimeError('未找到 OpenSSH 客户端')
    command=[executable,'-o','BatchMode=yes','-o','ConnectTimeout=10','-o','ServerAliveInterval=5',
             '-o','ServerAliveCountMax=1','-i',str(Path.home()/'.ssh/id_ed25519'),'root@'+host,'python3 -']
    p=subprocess.run(command,input=program,text=True,capture_output=True,encoding='utf-8',errors='replace',timeout=45,
                     creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    if p.returncode: raise RuntimeError(p.stderr.strip()[-1200:])
    return json.loads(p.stdout)


def eligible(job):
    s=job.get('state',{}); task=job.get('status',{})
    return not job.get('error') and s.get('Status') in ('exited','created') and not s.get('Running') and task.get('state')!='finished' and task.get('remaining')!=0


def launch(label):
    host,node,name=JOBS[label]
    request=dict(root='/srv/collector/'+node+'/'+name,operation=uuid.uuid4().hex,driver=DRIVER)
    program='request='+repr(request)+'\n'+r'''
import json,subprocess,sys
from pathlib import Path
root=Path(request['root']); control=root/'.restart-control'; control.mkdir(exist_ok=True)
operation=request['operation']; script=control/(operation+'.py'); script.write_text(request['driver'])
with (control/(operation+'.log')).open('ab') as stream:
 p=subprocess.Popen([sys.executable,str(script),str(root),operation],stdout=stream,stderr=subprocess.STDOUT,start_new_session=True)
print(json.dumps({'operation':operation,'pid':p.pid,'report':str(control/'latest.json'),'log':str(control/(operation+'.log'))}))
'''
    result=remote(host,program)
    directory=ROOT/'reviews/server-restart'; directory.mkdir(parents=True,exist_ok=True)
    (directory/(label+'-'+request['operation']+'.json')).write_text(json.dumps(result,indent=2)+'\n',encoding='utf-8')
    return result


def progress(label):
    host,node,name=JOBS[label]
    program='root='+repr('/srv/collector/'+node+'/'+name)+'\n'+r'''
import fcntl,json
from pathlib import Path
control=Path(root)/'.restart-control'; path=control/'latest.json'
report=json.loads(path.read_text()) if path.exists() else {'state':'not_requested'}
active=False
if (control/'operation.lock').exists():
 with (control/'operation.lock').open('r') as lock:
  try: fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
  except BlockingIOError: active=True
report['active']=active
if report.get('operation'):
 log=control/(report['operation']+'.log')
 if log.exists():
  with log.open('rb') as stream:
   stream.seek(max(0,log.stat().st_size-2500)); report['log_tail']=stream.read().decode(errors='replace')
print(json.dumps(report))
'''
    return remote(host,program)


def main():
    sys.stdout.reconfigure(encoding='utf-8',errors='replace')
    while True:
        print('\n停止容器恢复菜单：1 查询并选择重启；2 查看恢复进度；0 退出')
        print('恢复会保留文件，将未完成记录标为 interrupted；不立即重抓该商品。')
        print('正在运行、已完成任务会跳过；存在人工 STOP 标记时拒绝启动。')
        choice=input('请选择：').strip()
        if choice=='0': return 0
        if choice=='2':
            for label in JOBS:
                try:
                    p=progress(label)
                    names={'not_requested':'尚无恢复记录','preparing':'准备中','checking':'检查中','recover':'恢复中断记录',
                           'resume':'续跑校验中','loading':'容器已启动，等待新增记录','verified':'已验证新增结果或任务完成',
                           'failed':'失败','blocked':'已阻止启动','skipped':'已跳过','started_unverified':'已启动，尚未验证新增结果'}
                    print(f"[{label}] {names.get(p.get('state'),p.get('state'))}；后台活动：{p.get('active')}；原因：{p.get('reason','')}；更新：{p.get('updated_at','')}")
                    if not p.get('active') and p.get('state') in ('recover','resume','loading','preparing','checking'):
                        print('  后台进程已不活动，请重新查询容器状态；不要将旧进度视为成功。')
                    if p.get('log_tail'): print(p['log_tail'])
                except Exception as exc: print(f'[{label}] 查询失败：{exc}')
            continue
        if choice!='1': continue
        print('正在查询，请稍候……')
        snapshots={}
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures={host:pool.submit(status_tool.query,host,Path.home()/'.ssh/id_ed25519',45) for host in dict.fromkeys(job[0] for job in JOBS.values())}
            for host,future in futures.items(): snapshots[host]=future.result()
        candidates=[]
        for label,(host,node,name) in JOBS.items():
            server=snapshots[host]
            job=next((j for j in server.get('jobs',[]) if j['assignment']==name),None)
            if server.get('error') or not job:
                print(f'[{label}] 状态未知：{server.get("error","未找到任务")}'); continue
            print(f'[{label}] {status_tool.describe(job)}；已处理 {job.get("status",{}).get("completed_attempts","?")}')
            if eligible(job): candidates.append(label)
        if not candidates: print('没有可尝试恢复的已停止任务。'); continue
        print('可选择：'+','.join(candidates)+'；ALL 表示这些已停止任务；回车取消。')
        selected=input('输入要恢复的任务：').strip().upper()
        labels=candidates if selected=='ALL' else [x.strip() for x in selected.split(',') if x.strip()]
        if not labels: continue
        if any(x not in candidates for x in labels): print('选择无效，未执行。'); continue
        for label in dict.fromkeys(labels):
            try:
                result=launch(label)
                print(f'[{label}] 已提交后台恢复，尚不代表启动成功。日志：{result["log"]}')
            except Exception as exc: print(f'[{label}] 提交失败：{exc}；请先查看恢复进度，避免因连接中断重复提交。')
        print('使用菜单 2 查看进度。关闭本机窗口不会中断已提交的服务器恢复。')


if __name__=='__main__':
    try: raise SystemExit(main())
    except (KeyboardInterrupt,EOFError): print('\n已退出；服务器上已提交的恢复不会取消。')
