"""Read-only human-readable monitor; closing it never controls database/collector."""
from datetime import datetime, timezone, timedelta
import json
from pathlib import Path
import time
from amazon_pages.utils.state_io import read_json

LOCAL_ZONE = timezone(timedelta(hours=8))


def activity(snapshot):
    """True/False/None: observed activity, confirmed inactive, or unknown."""
    collector = snapshot.get('collector', {})
    worker = snapshot.get('latest_worker', {})
    progress = snapshot.get('progress', {})
    alive = snapshot.get('latest_worker_process_alive')
    if collector.get('state') in ('Running', 'Queued') or alive is True:
        return True
    if progress.get('state') in ('running', 'cooling', 'starting', 'stopping'):
        try:
            age = (datetime.now(LOCAL_ZONE)-datetime.fromisoformat(progress['updated_at'])).total_seconds()
            if 0 <= age <= 90:
                return True
        except (KeyError, ValueError, TypeError):
            pass
    if worker.get('state') in ('starting', 'running', 'stopping') and alive is not False:
        return None
    if any(e.get('component') in ('collector','latest_launch','worker_status','batch_progress','worker_process')
           for e in snapshot.get('status_errors',[])):
        return None
    if (snapshot.get('status_source') == 'local_process_and_batch_heartbeat'
            and alive is False and worker.get('state') in ('finished','failed')):
        return False
    if collector.get('state') in ('Ready', 'Disabled') or collector.get('exists') is False:
        if (not worker or alive is False or worker.get('state') in ('finished', 'failed')):
            return False
    return None


def local_time(value):
    if not value:
        return '未知'
    try:
        return datetime.fromisoformat(value).astimezone(LOCAL_ZONE).strftime('%Y-%m-%d %H:%M:%S +08:00')
    except (ValueError,TypeError):
        return '时间格式不可读'


def lines(snapshot, root):
    database = snapshot.get('database', {})
    collector = snapshot.get('collector', {})
    worker = snapshot.get('latest_worker', {})
    progress = snapshot.get('progress', {})
    active = activity(snapshot)
    historical = active is False
    attempts = progress.get('attempts_in_finished_chunks',0)
    for value in progress.get('active_chunks',[]):
        path = Path(value).resolve()/'collection.json'
        if path.is_relative_to((root/'output/stage18').resolve()) and path.is_file():
            try:
                collection = read_json(path)
                attempts += collection.get('completed_attempts', len(collection.get('results',[])))
            except (OSError,ValueError,TypeError):
                pass
    database_state = {True:'运行中',False:'未运行',None:'未知'}.get(snapshot.get('postgres_running'),'未知')
    text = [f"数据库：{database_state}；托管任务：{database.get('state','未知')}",
            f"采集任务：{collector.get('state','未知')}；最近worker：{worker.get('state','尚未启动')}{'（历史记录）' if historical else ''}"]
    if snapshot.get('status_source') == 'local_process_and_batch_heartbeat':
        text[0] = f"数据库进程：{database_state}；计划任务状态不在此窗口轮询"
        text[1] = (f"采集状态：{ {True:'运行中',False:'已结束',None:'待确认'}[active]}；"
                   f"最近worker：{worker.get('state','尚未启动')}{'（历史记录）' if historical else ''}")
        text.append('采集worker进程存活：'+str(snapshot.get('latest_worker_process_alive','未知')))
    if active is None:
        text.append('采集活动状态暂无法确认；继续观察，不将查询失败当作采集停止。')
    if snapshot.get('status_source') == 'local_process_and_batch_heartbeat':
        text.append('监控依据：worker进程及批次心跳；不轮询计划任务/WMI。数据库进程存活不代表连接就绪。')
    if snapshot.get('status_errors'):
        text.append('部分状态查询失败：'+', '.join(e['component'] for e in snapshot['status_errors'])+'；继续显示可用信息。')
    supervisor = snapshot.get('database_supervisor')
    if supervisor:
        text.append(f"数据库守护进程存活：{supervisor.get('process_alive','未知')}；心跳：{local_time(supervisor.get('heartbeat_at'))}")
    if progress:
        text.append('执行模式：'+str(progress.get('execution_mode', worker.get('execution_mode', 'serial'))))
        pending = 0
        unknown_pending = False
        for value in progress.get('active_chunks', []):
            file = Path(value).resolve()/'persistence.json'
            if file.is_relative_to((root/'output/stage18').resolve()) and file.is_file():
                try:
                    pending += read_json(file).get('pending_commits', 0)
                except (OSError, ValueError, TypeError):
                    unknown_pending = True
        pending_text = str(pending)+('（另有暂不可读记录）' if unknown_pending else '')
        text.append(f'后台待确认提交：{pending_text}；需补登记记录：{len(progress.get("pending_recovery", []))}')
        if 'attempts_in_finished_chunks' in progress:
            text.append(f"已结束尝试：{attempts}；目标上限：{progress.get('selected_products','未知')}；活动分块：{len(progress.get('active_chunks',[]))}")
        text.append(f"批次状态{'（历史）' if historical else ''}：{progress.get('state','未知')}；心跳：{local_time(progress.get('updated_at'))}")
        if progress.get('stop_reason'):
            text.append('停止原因：'+str(progress['stop_reason']))
    pause = root/'output/stage3/source_pause.json'
    if pause.is_file():
        try:
            reason = read_json(pause).get('reason','未知')
            text.append('来源暂停：'+str(reason)+'；数据库恢复不会自动解除网站暂停')
        except (OSError,ValueError):
            text.append('来源暂停记录暂不可读')
    if worker.get('run_dir'):
        text.append('本次/最近运行目录：'+str(worker['run_dir']))
    return text


def watch(runtime, config, path, interval=30, seconds=None, events_path=None):
    if not 1 <= interval <= 60 or (seconds is not None and seconds <= 0):
        raise runtime.Failure('invalid_monitor_interval_or_duration')
    print(f'这是只读日志窗口，每{interval}秒报告一次。关闭窗口或按Ctrl+C只结束查看，后台任务继续。',flush=True)
    print('停止采集请在另一个终端执行 start-windows.ps1 -Action Stop。',flush=True)
    def record(event, **details):
        if events_path is None:
            return
        try:
            target = Path(events_path)
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open('a', encoding='utf-8') as stream:
                stream.write(json.dumps({'at':datetime.now(LOCAL_ZONE).isoformat(),
                    'event':event, **details},ensure_ascii=False)+'\n')
        except OSError:
            print('查看窗口诊断日志暂无法写入；继续显示状态。',flush=True)
    if events_path is not None:
        print('查看窗口诊断日志：'+str(events_path),flush=True)
    record('watch_started')
    began = time.monotonic()
    inactive_samples = 0
    try:
        while True:
            print('\n['+datetime.now(LOCAL_ZONE).strftime('%Y-%m-%d %H:%M:%S +08:00')+']',flush=True)
            print('正在读取状态；查询延迟不会停止后台采集。',flush=True)
            try:
                sample = getattr(runtime,'watch_snapshot',None)
                snapshot = sample(config,path) if sample else runtime.control(config,path,'status',10,10000,10)
                for line in lines(snapshot,runtime.ROOT):
                    print(line,flush=True)
                active = activity(snapshot)
                inactive_samples = inactive_samples+1 if active is False else 0
                record('status', collector=snapshot.get('collector',{}).get('state'),
                    worker=snapshot.get('latest_worker',{}).get('state'), active=active,
                    batch_id=snapshot.get('progress',{}).get('batch_id'),
                    heartbeat_at=snapshot.get('progress',{}).get('updated_at'),
                    errors=snapshot.get('status_errors',[]), inactive_samples=inactive_samples)
                if seconds is None and inactive_samples >= 3:
                    print('连续3次确认没有活动采集，日志查看结束。',flush=True)
                    record('watch_finished', reason='confirmed_inactive')
                    return 0
            except (runtime.Failure,OSError,ValueError,TypeError,KeyError) as exc:
                inactive_samples = 0
                print('本次状态查询失败（'+type(exc).__name__+'）；无法据此判断采集停止，将继续重试。',flush=True)
                record('status_query_failed', error_type=type(exc).__name__)
            if seconds is not None and time.monotonic()-began >= seconds:
                record('watch_finished', reason='observation_duration')
                return 0
            time.sleep(interval)
    except KeyboardInterrupt:
        print('\n已结束查看；未停止数据库或采集。',flush=True)
        record('watch_finished', reason='keyboard_interrupt')
        return 0
