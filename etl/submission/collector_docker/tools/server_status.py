"""One-shot read-only SSH status check. Standard library only; no DB connection."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone, timedelta
import json
import ipaddress
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess

ROOT = Path(__file__).resolve().parents[1]
def discover_targets(dispatches=None, hosts=()):
    """Uploaded assignment records are the shared deployment/monitor inventory."""
    groups = {}
    for path in sorted(Path(dispatches or ROOT/'dispatches').glob('*/*/dispatch.json')):
        dispatch = json.loads(path.read_text('utf-8'))
        if dispatch.get('uploaded') is not True:
            continue
        selection = json.loads((path.parent/'selection.json').read_text('utf-8'))
        target = selection['target']
        host = str(ipaddress.IPv4Address(target['server_ip']))
        if hosts and host not in hosts:
            continue
        user, port = target['ssh_user'], target['ssh_port']
        node, assignment = selection['node_id'], selection['assignment_id']
        directory = target['remote_directory']
        if (not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_-]*', user)
                or type(port) is not int or not 1 <= port <= 65535
                or any(not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', v) for v in (node, assignment))
                or not PurePosixPath(directory).is_absolute() or '..' in PurePosixPath(directory).parts
                or not directory.endswith('/'+node+'/'+assignment)):
            raise ValueError(f'任务连接或目录配置不正确：{path}')
        key = (host, user, port)
        group = groups.setdefault(key, dict(host=host, user=user, port=port, jobs=[]))
        if not any(job['directory'] == directory for job in group['jobs']):
            group['jobs'].append(dict(directory=directory, node_id=node, assignment=assignment))
    return list(groups.values())


REMOTE = r'''
import datetime,json,shutil,subprocess
from pathlib import Path
folders = [Path(job['directory']) for job in REQUEST] if REQUEST else [p.parent.parent for p in Path('/srv/collector').glob('*/*/config/collector.json')]
root=next((p for p in folders if p.exists()),Path('/'))
result={'observed_at':datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).isoformat(),'disk':shutil.disk_usage(root)._asdict(),'jobs':[]}
mem={}
for line in Path('/proc/meminfo').read_text().splitlines():
 key,value=line.split(':',1); mem[key]=int(value.split()[0])*1024
result['memory']={k:mem.get(k) for k in ('MemTotal','MemAvailable','SwapTotal','SwapFree')}
for folder in folders:
 job={'label':folder.parent.name+'/'+folder.name,'assignment':folder.name}
 if not folder.exists():
  job['error']='任务目录不存在'; result['jobs'].append(job); continue
 p=subprocess.run(['docker','inspect',folder.name+'-collector-1'],capture_output=True,text=True,timeout=8)
 if p.returncode: job['error']=p.stderr.strip()
 else:
  c=json.loads(p.stdout)[0]; job.update(state=c['State'],image=c['Config']['Image'],restart_count=c['RestartCount'])
  log=subprocess.run(['docker','logs','--tail','6',c['Id']],capture_output=True,text=True,timeout=8)
  job['logs']=(log.stdout+log.stderr)[-4000:]
 status=folder/'data/status.json'
 if status.exists():
  try: job['status']=json.loads(status.read_text())
  except (OSError,ValueError) as exc: job['status_error']=str(exc)
 memory=folder/'data/memory.latest.json'
 if memory.exists():
  try: job['memory_sample']=json.loads(memory.read_text())
  except (OSError,ValueError): pass
 result['jobs'].append(job)
try:
 stats=subprocess.run(['docker','stats','--no-stream','--format','{{json .}}'],capture_output=True,text=True,timeout=8)
 result['stats']=[json.loads(s) for s in stats.stdout.splitlines() if s]
except (subprocess.TimeoutExpired,ValueError): result['stats_warning']='resource sampling unavailable'
print(json.dumps(result))
'''


def query(host, identity, timeout, *, jobs=None, user='root', port=22):
    ssh = Path(os.environ.get('WINDIR', 'C:/Windows'))/'System32/OpenSSH/ssh.exe'
    executable = str(ssh) if ssh.is_file() else shutil.which('ssh')
    if not executable:
        return {'error': '未找到 OpenSSH 客户端'}
    command = [executable, '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10',
               '-o', 'ConnectionAttempts=1', '-o', 'ServerAliveInterval=5',
               '-o', 'ServerAliveCountMax=1']
    if identity:
        command += ['-i', str(identity)]
    try:
        program = 'REQUEST = '+repr(jobs or [])+'\n'+REMOTE
        proc = subprocess.run([*command, '-p', str(port), user+'@'+host, 'python3 -'], input=program.encode('utf-8'),
                              capture_output=True, timeout=timeout,
                              creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        if proc.returncode:
            return {'error': proc.stderr.decode('utf-8',errors='replace').strip()[-1500:] or f'SSH exit {proc.returncode}'}
        return json.loads(proc.stdout)
    except subprocess.TimeoutExpired:
        return {'error': f'查询超过 {timeout} 秒，当前状态未知；请稍后重试。'}
    except (OSError, ValueError) as exc:
        return {'error': f'{type(exc).__name__}: {str(exc)[:1500]}'}


def describe(job):
    if job.get('error'):
        return '查询失败'
    state = job.get('state', {})
    if not state.get('Running'):
        if state.get('OOMKilled'):
            return '已退出：OOM（内存不足）'
        return f"已退出：退出码 {state.get('ExitCode', '?')}"
    if state.get('Paused'):
        return 'Docker 已暂停'
    status = job.get('status', {}).get('state')
    return {'running': '运行中（以最新进度时间核实）', 'cooldown': '冷却中',
            'ready_to_resume': '自动/手动续跑加载中', 'waiting_for_disk': '等待磁盘空间',
            'stopped': '容器运行，任务可能仍在初始化', 'failed': '容器运行，但任务记录为失败',
            'paused': '任务暂停，等待恢复'}.get(status, f'容器运行；任务状态 {status or "未知"}')


def gib(value):
    return f'{value/1024**3:.2f} GiB' if value is not None else '未知'


def local_time(value):
    if not value or value.startswith('0001-'):
        return '未知'
    try:
        return datetime.fromisoformat(value.replace('Z','+00:00')).astimezone(timezone(timedelta(hours=8))).strftime('%Y-%m-%d %H:%M:%S 北京时间')
    except ValueError:
        return value


def render(report):
    lines = [f"检查时间：{report['checked_at']}", '仅查询，不重启、不回收、不连接数据库。']
    for host, server in report['servers'].items():
        lines += ['', f'=== {host} ===']
        if server.get('error'):
            lines += ['连接/查询失败；当前状态未知（未引用旧快照）。', server['error']]
            continue
        disk, memory = server['disk'], server.get('memory', {})
        lines += [f"服务器采样：{server['observed_at']}",
                  f"磁盘可用 {gib(disk['free'])} / 总计 {gib(disk['total'])}",
                  f"可用内存 {gib(memory.get('MemAvailable'))} / 总计 {gib(memory.get('MemTotal'))}"]
        stats = {s['Name']: s for s in server.get('stats', [])}
        for job in server.get('jobs', []):
            status = job.get('status', {})
            sample = stats.get(job['assignment']+'-collector-1', {})
            lines += ['', f"[{job['label']}] {describe(job)}", f"任务：{job['assignment']}",
                      f"已处理 {status.get('completed_attempts', '?')}，剩余 {status.get('remaining', '?')}",
                      f"最新任务状态：{status.get('state', '未知')}；更新时间：{local_time(status.get('updated_at'))}",
                      f"CPU {sample.get('CPUPerc', '未采样')}；容器内存 {sample.get('MemUsage', '未采样')}",
                      f"镜像：{job.get('image', '未知')}"]
            if status.get('outcomes'):
                lines.append('结果分类：'+json.dumps(status['outcomes'],ensure_ascii=False))
            if status.get('state') == 'cooldown':
                lines.append('预计接续：'+local_time(status.get('next_restart_at')))
            if job.get('state') and not job['state'].get('Running'):
                lines.append('退出时间：'+local_time(job['state'].get('FinishedAt')))
            if job.get('error'):
                lines.append(job['error'])
            if job.get('logs'):
                lines += ['最近日志：', job['logs'].rstrip()]
            if job.get('memory_sample'):
                mem=job['memory_sample']
                lines += [f"内存采样时间：{local_time(mem.get('at'))}；阶段：{mem.get('stage')}；进度：{mem.get('completed')}",
                          f"Python RSS {gib(mem.get('python',{}).get('VmRSS'))}；浏览器 PSS 合计 {gib(mem.get('browser_pss_bytes'))}"]
    return '\n'.join(lines)+'\n'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--identity-file', type=Path, default=Path.home()/'.ssh/id_ed25519')
    parser.add_argument('--timeout', type=int, default=45)
    parser.add_argument('--report-dir', type=Path, default=ROOT/'reviews/server-status')
    parser.add_argument('--server', action='append', default=[], help='只查询指定IPv4，可重复传入；默认查询全部已上传任务')
    args = parser.parse_args()
    import sys
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    try:
        targets = discover_targets(hosts=args.server)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.error('无法读取已上传任务配置：'+str(exc))
    if not targets:
        parser.error('未找到匹配的已上传任务；请先使用分配工具上传清单。')
    print(f'正在检查 {len(targets)} 个服务器连接、{sum(len(t["jobs"]) for t in targets)} 个已上传任务（单连接最长约 {args.timeout} 秒）……', flush=True)
    report = {'checked_at': datetime.now(timezone(timedelta(hours=8))).isoformat(), 'servers': {}}
    with ThreadPoolExecutor(max_workers=min(8,len(targets))) as pool:
        futures = {pool.submit(query, target['host'], args.identity_file, args.timeout,
            jobs=target['jobs'], user=target['user'], port=target['port']):
            f'{target["user"]}@{target["host"]}:{target["port"]}' for target in targets}
        for future in as_completed(futures):
            report['servers'][futures[future]] = future.result()
    report['servers'] = dict(sorted(report['servers'].items()))
    args.report_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone(timedelta(hours=8))).strftime('%Y%m%d-%H%M%S-%f')
    body = render(report)
    for name in (stamp, 'latest'):
        (args.report_dir/(name+'.json')).write_text(json.dumps(report, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
        (args.report_dir/(name+'.txt')).write_text(body, encoding='utf-8-sig')
    print(body)
    print('报告：'+str(args.report_dir/'latest.txt'))
    return int(any(s.get('error') or any(j.get('error') or j.get('status_error')
        for j in s.get('jobs', [])) for s in report['servers'].values()))


if __name__ == '__main__':
    raise SystemExit(main())
