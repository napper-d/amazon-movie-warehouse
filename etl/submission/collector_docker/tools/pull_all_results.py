"""Sequential overnight finish: reuse the existing per-assignment receiver unchanged."""
import argparse
import ctypes
import datetime as dt
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import time

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from collector.storage import single_writer
from collector.core.utils.live_capture import atomic_json
from tools.pull_menu import assignments,command,load_settings,validate
from tools.send_assignment import find_ssh_tool
from tools.validation_records import fingerprint


# Already collected; explicitly excluded from overnight runs at the user's request.
COMPLETED_LEGACY_TASKS = frozenset({
    'server1000_20261026', 'server10000_20261026_a', 'server10000_20261026_b',
})


def now():
    return dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).isoformat()


def tasks(settings):
    result=[]
    for job in assignments():
        if job['assignment_id'] in COMPLETED_LEGACY_TASKS:
            continue
        config=dict(settings,**{k:v for k,v in job.items() if k!='count'})
        config.update(max_bundles=0,cleanup_remote=True,full_verify=False,pipeline_enabled=False)
        validate(config)
        result.append(dict(settings=config,expected=job['count'],state='queued',attempts=[]))
    # Large jobs first, followed by the remaining small allocation.
    return sorted(result,key=lambda j:(j['expected']<70000,j['settings']['assignment_id']))


def remote_status(settings):
    directory=settings['remote_root'].rstrip('/')+'/'+settings['node_id']+'/'+settings['assignment_id']
    program="""
import json,sys
from pathlib import Path
r=json.load(sys.stdin);root=Path(r['directory'])
c=json.loads((root/'config/collector.json').read_text('utf-8-sig'))
assert c['node_id']==r['node_id'] and c['assignment_id']==r['assignment_id'], 'remote identity differs'
s=json.loads((root/'data/status.json').read_text())
print(json.dumps({k:s.get(k) for k in ('state','completed_attempts','remaining','exported_attempts')}))
"""
    args=[find_ssh_tool('ssh'),'-o','BatchMode=yes','-o','ConnectTimeout=20','-p',str(settings['port'])]
    if settings['identity_file']:
        args+=['-i',settings['identity_file'],'-o','IdentitiesOnly=yes']
    args+=[settings['user']+'@'+settings['server'],'python3 -c '+shlex.quote(program)]
    request=dict(directory=directory,node_id=settings['node_id'],assignment_id=settings['assignment_id'])
    p=subprocess.run(args,input=json.dumps(request),capture_output=True,text=True,encoding='utf-8',timeout=45)
    if p.returncode:
        raise RuntimeError('SSH 状态检查失败：'+p.stderr.strip()[-1500:])
    return json.loads(p.stdout)


def finished(status,expected):
    return (status.get('state')=='finished' and status.get('remaining')==0
            and status.get('completed_attempts')==status.get('exported_attempts')==expected)


def receive(settings,log):
    # Child keeps the original transaction, integrity, checkpoint and cleanup logic.
    with log.open('a',encoding='utf-8') as output:
        output.write('\n=== '+now()+' ===\n'); output.flush()
        with subprocess.Popen(command(settings,'apply'),stdout=subprocess.PIPE,stderr=subprocess.STDOUT,
                              text=True,encoding='utf-8',errors='replace') as child:
            for line in child.stdout:
                print(line,end='',flush=True)
                output.write(line);output.flush()
            return child.wait()


def completed_report(settings,expected):
    path=Path(settings['local_root'])/settings['server']/settings['node_id']/settings['assignment_id']/'pull.latest.json'
    value=json.loads(path.read_text('utf-8'))
    if (not value.get('success') or value.get('state') not in ('verified','up_to_date')
            or value.get('plan',{}).get('records')!=expected or not value.get('verification',{}).get('valid')
            or value.get('cleanup',{}).get('queued_bundles',0)):
        raise RuntimeError('任务未达到全量入库、核验和清理确认条件，请查看 '+str(path))
    return dict(path=str(path),state=value['state'],records=expected,cleanup=value.get('cleanup'))


def task_key(job):
    settings=job['settings']
    identity={k:settings[k] for k in ('server','user','port','remote_root','node_id','assignment_id')}
    identity.update(expected=job['expected'],local_root=str(Path(settings['local_root']).resolve()),
                    archive_root=str(Path(settings['archive_root']).resolve()))
    selection=ROOT/'dispatches'/settings['node_id']/settings['assignment_id']/'selection.json'
    identity['allocation_sha256']=json.loads(selection.read_text('utf-8'))['asins_sha256'] if selection.exists() else None
    return fingerprint(identity)


def prior_import(settings,expected):
    """Bootstrap older batches from a full successful import, not a partial snapshot."""
    path=Path(settings['local_root'])/settings['server']/settings['node_id']/settings['assignment_id']/'import.latest.json'
    try:
        value=json.loads(path.read_text('utf-8'))
        audit=value.get('verification',{})
        covered=audit.get('records',0)+value.get('history_reuse',{}).get('records',0)
        if (value.get('state')=='verified' and value.get('plan',{}).get('records')==expected
                and audit.get('valid') and covered==expected and audit.get('archive_root')
                and Path(audit['archive_root']).resolve()==Path(settings['archive_root']).resolve()):
            return dict(path=str(path),state='verified',records=expected,scope='previous_full_import')
    except (OSError,ValueError,TypeError):
        pass
    return None


def run(jobs,report,logs,*,attempts=2,wait_minutes=120,status_fn=remote_status,receive_fn=receive,
        result_fn=completed_report,sleep=time.sleep,clock=time.monotonic,resume=True):
    completed_path=report.with_name('completed.json')
    try:
        completed=json.loads(completed_path.read_text('utf-8'))
        if not isinstance(completed,dict):completed={}
    except (OSError,ValueError):
        completed={}
    result=dict(started_at=now(),state='running',tasks=jobs)
    def save():
        atomic_json(report,result)
        atomic_json(logs/'summary.json',result)
    if resume:
        for job in jobs:
            key=task_key(job)
            previous=completed.get(key) or prior_import(job['settings'],job['expected'])
            if isinstance(previous,dict) and previous.get('records')==job['expected'] and previous.get('state') in ('verified','up_to_date'):
                job.update(state='verified',result=previous,skipped_previous=True)
                completed[key]=previous
                print(f'[跳过已完成任务] {job["settings"]["assignment_id"]}：{job["expected"]} 条已全量入库并核验。',flush=True)
        atomic_json(completed_path,completed)
    save()
    try:
        for round_number in range(1,attempts+1):
            for number,job in enumerate(jobs,1):
                if job['state']=='verified':continue
                config=job['settings'];name=config['assignment_id']
                job.update(state='running',attempt=round_number)
                attempt=dict(started_at=now());job['attempts'].append(attempt);save()
                print(f'\n[全部收尾 {number}/{len(jobs)}] {name}；第 {round_number}/{attempts} 次尝试',flush=True)
                try:
                    deadline=clock()+wait_minutes*60
                    while True:
                        status=status_fn(config);job['server_status']=status;save()
                        if finished(status,job['expected']):break
                        if clock()>=deadline:
                            raise RuntimeError('服务器尚未完成或完成数量不符，等待期限已到：'+json.dumps(status,ensure_ascii=False))
                        print(f'[等待采集结束] {name}：{status.get("completed_attempts")}/{job["expected"]}；最多等待 {wait_minutes} 分钟',flush=True)
                        sleep(min(60,max(0,deadline-clock())))
                    log=logs/(name+'.log');attempt['log']=str(log);save()
                    code=receive_fn(config,log);attempt['exit_code']=code
                    if code!=0:raise RuntimeError(f'拉取子脚本退出码 {code}，现场及入库断点已保留。')
                    job['result']=result_fn(config,job['expected'])
                    completed[task_key(job)]=job['result']
                    atomic_json(completed_path,completed)
                    job['state']='verified';job.pop('error',None)
                    print(f'[任务完成] {name}：{job["expected"]} 条，已入库并核验。',flush=True)
                except (OSError,ValueError,RuntimeError,subprocess.SubprocessError) as exc:
                    job.update(state='failed',error=str(exc));attempt['error']=str(exc)
                    print(f'[任务未完成，继续下一项] {name}：{exc}',flush=True)
                finally:
                    attempt['finished_at']=now();save()
        result['state']='verified' if all(j['state']=='verified' for j in jobs) else 'incomplete'
    except KeyboardInterrupt:
        result['state']='interrupted'
        raise
    finally:
        result.update(finished_at=now(),completed_tasks=sum(j['state']=='verified' for j in jobs),total_tasks=len(jobs))
        save()
        print(f'\n[批量结果] {result["completed_tasks"]}/{len(jobs)} 个任务完成；状态：{result["state"]}\n报告：{report}',flush=True)
    return 0 if result['state']=='verified' else 1


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--settings-file',type=Path,default=ROOT/'.local/pull-settings.json')
    parser.add_argument('--list',action='store_true',help='show plan only; no SSH or DB')
    parser.add_argument('--attempts',type=int,default=2,choices=(1,2))
    parser.add_argument('--wait-minutes',type=int,default=120,help='maximum wait per unfinished task and attempt')
    parser.add_argument('--recheck-completed',action='store_true',help='include previously completed tasks again')
    args=parser.parse_args()
    if not 0<=args.wait_minutes<=720:parser.error('wait-minutes must be between 0 and 720')
    jobs=tasks(load_settings(args.settings_file))
    if not jobs:raise ValueError('没有找到 dispatches 中的已分配任务。')
    print('串行执行：下载全部完成包 → 归档并清理服务器 → 按包入库 → 核验。',flush=True)
    for number,job in enumerate(jobs,1):
        print(f'{number}. {job["settings"]["server"]} / {job["settings"]["assignment_id"]}：{job["expected"]} 条',flush=True)
    if args.list:return 0
    batch=ROOT/'.local/pull-all'
    report=batch/'latest.json'
    with single_writer(batch):
        logs=ROOT/'reviews/pull-all'/dt.datetime.now().strftime('%Y%m%d_%H%M%S')
        logs.mkdir(parents=True,exist_ok=False)
        awake=False
        try:
            if os.name=='nt':
                awake=bool(ctypes.windll.kernel32.SetThreadExecutionState(0x80000001))
                print('[整夜运行] '+('运行期间阻止系统自动睡眠；请保持供电和网络。' if awake else '未能阻止睡眠，请自行检查系统电源设置。'),flush=True)
            return run(jobs,report,logs,attempts=args.attempts,wait_minutes=args.wait_minutes,resume=not args.recheck_completed)
        finally:
            if awake:ctypes.windll.kernel32.SetThreadExecutionState(0x80000000)


if __name__=='__main__':
    try:raise SystemExit(main())
    except KeyboardInterrupt:
        print('\n已中断；等待子进程退出后可用同一入口恢复。',flush=True)
        raise SystemExit(130)
    except (OSError,ValueError) as exc:
        print('无法启动：'+str(exc),file=sys.stderr)
        raise SystemExit(1)
