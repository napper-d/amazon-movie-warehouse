"""Two user-owned Windows tasks: managed PostgreSQL + existing collector, no WSL."""
import argparse
from contextlib import contextmanager, redirect_stdout, redirect_stderr
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import ctypes
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from types import SimpleNamespace
import uuid
from amazon_pages.utils.state_io import read_json

ROOT = Path(__file__).resolve().parents[4]
MANAGED = 'Managed by HW1 Windows runtime v1'
HUMAN_PROGRESS = False
SAFE_ERRORS = {'collector_lock_exists_do_not_delete','restricted_source_requires_manual_review','pipeline_commits_require_explicit_recovery',
    'unfinished_acquisition_requires_review','no_fresh_pending_targets','operator_stop_file',
    'disk_space_reserve_reached','database_readiness_timeout','database_permissions_insufficient',
    'database_schema_not_deployed_restore_existing_crawl_first','database_sequence_permissions_insufficient',
    'database_authentication_or_database_name_invalid','database_private_configuration_missing'}


class Failure(Exception):
    pass


def announce(message):
    if HUMAN_PROGRESS:
        print(message,flush=True)


def failure_code(exc):
    if isinstance(exc,Failure):
        return str(exc)
    if isinstance(exc,ValueError) and str(exc) in SAFE_ERRORS:
        return str(exc)
    if getattr(exc,'code',None) in SAFE_ERRORS:
        return exc.code
    return 'windows_runtime_failed'


def atomic(path, value):
    from amazon_pages.utils.live_capture import atomic_json
    atomic_json(path,value)


def now():
    return datetime.now(timezone.utc).isoformat()


def local_path(value):
    path = Path(value)
    return path.resolve() if path.is_absolute() else (ROOT / path).resolve()


def inside(path, parent):
    return Path(path).resolve().is_relative_to(Path(parent).resolve())


@dataclass
class Config:
    postgres_bin: str = 'D:/your-path/PostgreSQL_HW1/pgsql/bin'
    postgres_data: str = 'D:/your-path/PostgreSQL_HW1/data'
    postgres_log: str = 'D:/your-path/PostgreSQL_HW1/log'
    postgres_port: int = 5432
    database_task: str = 'HW1-Task2-PostgreSQL'
    collector_task: str = 'HW1-Task2-Collector'
    capture_config: str = 'scrapy/config/parallel.overnight.json'
    env_file: str = 'scrapy/.env'
    database_wait_seconds: int = 90
    database_restart_limit: int = 2
    database_restart_delay: int = 30

    def validate(self):
        for key in ('postgres_bin','postgres_data','postgres_log','capture_config','env_file'):
            value = getattr(self,key)
            if not isinstance(value,str) or not value or any(c in value for c in '\r\n\0"'):
                raise Failure('invalid_path_' + key)
        for key in ('database_task','collector_task'):
            value = getattr(self,key)
            if not isinstance(value,str) or not re.fullmatch(r'HW1-[A-Za-z0-9_-]+',value):
                raise Failure('invalid_task_name')
        if self.database_task == self.collector_task:
            raise Failure('task_names_must_differ')
        if type(self.postgres_port) is not int or not 1 <= self.postgres_port <= 65535:
            raise Failure('invalid_postgres_port')
        if type(self.database_wait_seconds) is not int or not 5 <= self.database_wait_seconds <= 300:
            raise Failure('invalid_database_wait_seconds')
        if type(self.database_restart_limit) is not int or not 0 <= self.database_restart_limit <= 2:
            raise Failure('invalid_database_restart_limit')
        if type(self.database_restart_delay) is not int or not 15 <= self.database_restart_delay <= 300:
            raise Failure('invalid_database_restart_delay')
        if local_path(self.postgres_data) == local_path(self.postgres_log):
            raise Failure('database_data_and_log_must_differ')
        return self


def load_config(path):
    data = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    if not isinstance(data,dict) or set(data) - set(Config.__dataclass_fields__):
        raise Failure('unknown_runtime_keys_no_credentials_allowed')
    return Config(**data).validate()


def invoke(arguments, timeout=30):
    try:
        process = subprocess.run(arguments, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding='utf-8', errors='replace', timeout=timeout,
            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    except (OSError,subprocess.TimeoutExpired):
        raise Failure('command_unavailable_or_timed_out') from None
    return process


def task_api(config, runtime_path, action, role):
    script = ROOT / 'deploy/windows/task-control.ps1'
    python = ROOT / 'scrapy/.venv/Scripts/pythonw.exe'
    legacy_python = ROOT / 'scrapy/.venv/Scripts/python.exe'
    task = config.database_task if role == 'database' else config.collector_task
    powershell = str(Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe')
    identity = invoke([powershell,'-NoProfile','-File',str(script),'-Action','Identity'])
    if identity.returncode:
        raise Failure('cannot_read_windows_identity')
    sid = json.loads(identity.stdout)['sid']
    # subprocess.list2cmdline implements native Windows argument quoting; no shell evaluation.
    arguments = subprocess.list2cmdline(['-u','-m','amazon_pages.utils.windows_runtime','worker',
                                        '--role',role,'--runtime',str(runtime_path)])
    spec = {'task_name':task,'description':MANAGED + '; root=' + str(ROOT) + '; role=' + role,
            'python':str(python),'arguments':arguments,'working_directory':str(ROOT/'scrapy/amazon_pages'),
            'legacy_python':str(legacy_python),
            'sid':sid,'role':role}
    spec_path = ROOT / 'output/windows_runtime' / (role + '_spec.json')
    atomic(spec_path,spec)
    result = invoke([powershell,'-NoProfile','-ExecutionPolicy','Bypass','-File',str(script),
                     '-Action',action,'-Spec',str(spec_path)])
    if result.returncode:
        raise Failure('task_scheduler_operation_failed_check_user_permissions')
    return json.loads(result.stdout)


def postgres_running(config):
    result = invoke([str(local_path(config.postgres_bin)/'pg_ctl.exe'),'status','-D',str(local_path(config.postgres_data))])
    if result.returncode not in (0,3):
        raise Failure('cannot_inspect_postgres_data_directory')
    return result.returncode == 0


def validate_files(config):
    for name in ('python.exe','pythonw.exe'):
        if not (ROOT/'scrapy/.venv/Scripts'/name).is_file():
            raise Failure('windows_python_runtime_missing')
    for name in ('postgres.exe','pg_ctl.exe','pg_isready.exe'):
        if not (local_path(config.postgres_bin)/name).is_file():
            raise Failure('postgres_binaries_missing')
    if not (local_path(config.postgres_data)/'PG_VERSION').is_file():
        raise Failure('existing_postgres_cluster_required_no_initdb_performed')
    for value in (config.capture_config,config.env_file):
        if not local_path(value).is_file():
            raise Failure('capture_or_private_configuration_missing')


def start_database(config,runtime_path):
    status = task_api(config,runtime_path,'Query','database')
    if not status.get('exists'):
        raise Failure('run_windows_install_first')
    running = postgres_running(config)
    if status.get('needs_hidden_upgrade') and status.get('state') not in ('Running','Queued'):
        announce('[数据库] 将本项目的旧托管任务升级为无窗口运行。')
        task_api(config,runtime_path,'Ensure','database')
    if running and status.get('state') != 'Running':
        announce('[数据库] 检测到托管已退出但数据库仍在，正在核验进程归属。')
        try:
            from amazon_pages.utils.windows_support import prepare_adoption
            prepare_adoption(sys.modules[__name__],config)
        except (OSError,ValueError,KeyError,TypeError):
            raise Failure('postgres_running_outside_managed_task_review_before_restart') from None
        task_api(config,runtime_path,'Run','database')
        announce('[数据库] 归属核验通过；恢复后台监控，不重启现有数据库。')
    if not running and status.get('state') not in ('Running','Queued'):
        try:
            from amazon_pages.utils.windows_support import prepare_stopped_lock
            prepare_stopped_lock(sys.modules[__name__],config)
        except (OSError,ValueError,KeyError,TypeError):
            raise Failure('database_stale_lock_requires_review') from None
        task_api(config,runtime_path,'Run','database')
        announce('[数据库] 已提交后台启动任务，等待数据库就绪。')
    deadline = time.monotonic() + config.database_wait_seconds
    while time.monotonic() < deadline:
        try:
            probe = invoke([str(local_path(config.postgres_bin)/'pg_isready.exe'),'-h','127.0.0.1',
                            '-p',str(config.postgres_port),'-t','2'],timeout=10)
            if probe.returncode == 0 and postgres_running(config):
                if running and status.get('state') != 'Running':
                    managed = task_api(config,runtime_path,'Query','database')
                    state_file = ROOT/'output/windows_runtime/database.status.json'
                    state = read_json(state_file) if state_file.exists() else {}
                    from amazon_pages.utils.windows_support import process_identity
                    if managed.get('state') != 'Running' or not state.get('adopted_existing') or process_identity(state.get('pid',0)) is None:
                        time.sleep(.5)
                        continue
                return
        except Failure as exc:
            if str(exc) != 'command_unavailable_or_timed_out':
                raise
        time.sleep(.5)
    raise Failure('managed_database_start_timeout_inspect_database_log')


def private_environment(config):
    # Explicit override also prevents test environments from loading the production .env.
    for key in ('HW1_DB_DSN','HW1_DB_HOST','HW1_DB_PORT','HW1_DB_NAME','HW1_DB_USER','HW1_DB_PASSWORD'):
        os.environ.pop(key,None)
    os.environ['HW1_ENV_FILE'] = str(local_path(config.env_file))
    temporary = ROOT / 'output/runtime_tmp'
    temporary.mkdir(parents=True,exist_ok=True)
    os.environ['TEMP'] = os.environ['TMP'] = str(temporary)


def health(config,hours=10,max_products=10000,reserve_gb=10,execution_mode=None):
    if execution_mode not in (None,'serial','pipeline'):
        raise Failure('invalid_execution_mode')
    private_environment(config)
    from amazon_pages import settings
    from psycopg.conninfo import conninfo_to_dict
    from amazon_pages.utils.db import build_dsn
    from amazon_pages.utils.service_runtime import wait_database
    from amazon_pages.utils import overnight
    # A successful connection to another local cluster is not this runtime's readiness.
    info = conninfo_to_dict(build_dsn(vars(settings)))
    if int(info.get('port',5432)) != config.postgres_port:
        raise Failure('private_database_port_does_not_match_managed_cluster')
    ready = wait_database(SimpleNamespace(database_wait_seconds=config.database_wait_seconds))
    capture,end = overnight.build_config(local_path(config.capture_config),hours,None,max_products,reserve_gb)
    if execution_mode is not None:
        capture.execution_mode = execution_mode
        capture.validate()
    return capture,end,{**ready,**overnight.preflight(capture),'execution_mode':capture.execution_mode}


@contextmanager
def keep_awake():
    api = ctypes.windll.kernel32.SetThreadExecutionState
    api.argtypes = [ctypes.c_uint32]
    api.restype = ctypes.c_uint32
    if not api(0x80000001):
        raise Failure('cannot_request_temporary_sleep_prevention')
    try:
        yield
    finally:
        api(0x80000000)


@contextmanager
def owned_lock(path,token):
    path.parent.mkdir(parents=True,exist_ok=True)
    try:
        fd = os.open(path,os.O_CREAT|os.O_EXCL|os.O_WRONLY)
    except FileExistsError:
        raise Failure('windows_runtime_lock_exists_do_not_delete') from None
    with os.fdopen(fd,'w',encoding='utf-8') as stream:
        stream.write(token)
    try:
        yield
    finally:
        if path.read_text(encoding='utf-8') == token:
            path.unlink()


@contextmanager
def controller_lock(path):
    """Byte-range lock is released by Windows even if the launch terminal is closed."""
    import msvcrt
    path.parent.mkdir(parents=True,exist_ok=True)
    with path.open('a+b') as stream:
        if stream.tell()==0:
            stream.write(b'0')
            stream.flush()
        stream.seek(0)
        try:
            msvcrt.locking(stream.fileno(),msvcrt.LK_NBLCK,1)
        except OSError:
            raise Failure('another_windows_controller_is_starting') from None
        try:
            yield
        finally:
            stream.seek(0)
            msvcrt.locking(stream.fileno(),msvcrt.LK_UNLCK,1)


class EventLog(io.TextIOBase):
    def __init__(self,stream,record,path,cancel):
        self.stream,self.record,self.path,self.cancel = stream,record,path,cancel
        self.buffered = ''

    def write(self,text):
        self.stream.write(text)
        self.stream.flush()
        self.buffered += text
        while '\n' in self.buffered:
            line,self.buffered = self.buffered.split('\n',1)
            try:
                value = json.loads(line)
            except (ValueError,TypeError):
                continue
            if not isinstance(value,dict):
                continue
            if value.get('event') == 'overnight_start':
                self.record.update(run_dir=value['run_dir'],stop_file=value['stop_file'])
                atomic(self.path,self.record)
                if self.cancel.exists():
                    Path(value['stop_file']).touch()
            if value.get('event') == 'overnight_finished':
                self.record['acquisition_summary'] = value
            if value.get('event') == 'parallel_start' and re.fullmatch(r'parallel_[0-9a-f]{32}', str(value.get('batch_id', ''))):
                self.record['batch_id'] = value['batch_id']
                self.record['execution_mode'] = value.get('execution_mode', 'serial')
                atomic(self.path,self.record)
        return len(text)

    def flush(self):
        if not self.stream.closed:
            self.stream.flush()


def worker(config,runtime_path,role):
    root = ROOT/'output/windows_runtime'
    if role == 'database':
        token = uuid.uuid4().hex
        folder = root/'database'/token
        folder.mkdir(parents=True)
        record = {'role':role,'pid':os.getpid(),'started_at':now(),'state':'starting','log_dir':str(folder)}
        with owned_lock(root/'database_process.lock',token):
            adopted = None
            if postgres_running(config):
                from amazon_pages.utils.windows_support import verified_orphan
                try:
                    adopted = verified_orphan(sys.modules[__name__],config)['identity']
                except (OSError,ValueError,KeyError,TypeError):
                    raise Failure('postgres_already_running_do_not_start_duplicate') from None
            local_path(config.postgres_log).mkdir(parents=True,exist_ok=True)
            atomic(root/'database.status.json',record)
            record['restart_history'] = []
            for index in range(config.database_restart_limit+1):
                if adopted is not None:
                    from amazon_pages.utils.windows_support import wait_existing
                    record.update(state='running',postgres_pid=adopted['pid'],postgres_identity=adopted,
                                  restart_index=index,adopted_existing=True,heartbeat_at=now())
                    atomic(root/'database.status.json',record)
                    code = wait_existing(adopted,record,root/'database.status.json',sys.modules[__name__])
                    record['restart_history'].append({'postgres_pid':adopted['pid'],'exit_code':None,
                        'reason':'adopted_process_exited_or_identity_changed','finished_at':now()})
                    adopted = None
                else:
                    with (folder/'postgres_console.log').open('ab') as stream:
                        child = subprocess.Popen([str(local_path(config.postgres_bin)/'postgres.exe'),
                            '-D',str(local_path(config.postgres_data)),'-p',str(config.postgres_port),
                            '-c','logging_collector=on','-c','log_directory='+str(local_path(config.postgres_log))],
                            stdin=subprocess.DEVNULL,stdout=stream,stderr=subprocess.STDOUT,creationflags=subprocess.CREATE_NO_WINDOW)
                        record.update(state='running',postgres_pid=child.pid,restart_index=index,
                                      adopted_existing=False,heartbeat_at=now())
                        atomic(root/'database.status.json',record)
                        from amazon_pages.utils.windows_support import wait_child
                        code = wait_child(child,record,root/'database.status.json',sys.modules[__name__])
                    record['restart_history'].append({'postgres_pid':child.pid,'exit_code':code,'finished_at':now()})
                if code == 0 or index == config.database_restart_limit:
                    record.update(state='finished' if code==0 else 'failed',exit_code=code,finished_at=now())
                    atomic(root/'database.status.json',record)
                    return 0 if code==0 else 1
                record.update(state='restart_wait',previous_exit_code=code,retry_delay_seconds=config.database_restart_delay)
                atomic(root/'database.status.json',record)
                time.sleep(config.database_restart_delay)
                if postgres_running(config):
                    raise Failure('postgres_restarted_outside_owned_supervisor')
    pointer = json.loads((root/'latest_launch.json').read_text(encoding='utf-8'))
    folder = Path(pointer['directory'])
    if not inside(folder,root) or folder.parent != root or not re.fullmatch(r'[0-9a-f]{32}',folder.name):
        raise Failure('invalid_launch_directory')
    request = json.loads((folder/'request.json').read_text(encoding='utf-8'))
    record = {'role':role,'launch_id':folder.name,'pid':os.getpid(),'started_at':now(),'state':'starting',
              'execution_mode':request.get('execution_mode')}
    status = folder/'worker.json'
    atomic(status,record)
    with owned_lock(root/'collector_process.lock',folder.name):
        with (folder/'console.log').open('w',encoding='utf-8',buffering=1) as stream:
            log = EventLog(stream,record,status,folder/'CANCEL')
            with redirect_stdout(log),redirect_stderr(log):
                try:
                    if (folder/'CANCEL').exists():
                        raise Failure('cancelled_before_acquisition')
                    capture,end,ready = health(config,request['hours'],request['max_products'],request['reserve_gb'],
                                               request.get('execution_mode'))
                    record.update(state='running',preflight=ready,execution_mode=capture.execution_mode)
                    atomic(status,record)
                    from amazon_pages.utils import overnight
                    with keep_awake():
                        code = overnight.execute(capture,end)
                    record.update(state='finished',exit_code=code)
                except Exception as exc:
                    record.update(state='failed',exit_code=1,error_type=type(exc).__name__)
                    record['failure'] = failure_code(exc)
                    code = 1
                finally:
                    record['finished_at'] = now()
                    atomic(status,record)
    return code


def watch_snapshot(config, path):
    """Fast local monitor: never wait on Task Scheduler/WMI or database probes."""
    return control(config,path,'watch_status',10,10000,10)


def control(config,path,action,hours,max_products,reserve_gb,execution_mode=None):
    if execution_mode not in (None,'serial','pipeline'):
        raise Failure('invalid_execution_mode')
    root = ROOT/'output/windows_runtime'
    if action == 'config':
        return {'valid':True,'config':asdict(config)}
    validate_files(config)
    if action == 'install':
        for role in ('database','collector'):
            task_api(config,path,'Register',role)
        return {'installed':[config.database_task,config.collector_task],
                'database_started':False,'collector_started':False,'requires_logged_in_user':True}
    if action in ('status','watch_status'):
        local_only = action == 'watch_status'
        result = {}
        errors = []
        def observe(name, callback, default=None):
            try:
                return callback()
            except (Failure,OSError,ValueError,KeyError,TypeError) as exc:
                errors.append({'component':name,'error_type':type(exc).__name__})
                return default
        # A failed database/task query must not hide independently available
        # collector progress or turn a monitoring outage into a stopped state.
        for role in ('database','collector'):
            result[role] = ({'state':'Unknown'} if local_only else
                observe(role,lambda role=role:task_api(config,path,'Query',role),{'state':'Unknown'}))
        result['postgres_running'] = None if local_only else observe('postgres',lambda:postgres_running(config))
        if local_only:
            result['status_source'] = 'local_process_and_batch_heartbeat'
        pause_path = ROOT/'output/stage3/source_pause.json'
        if pause_path.is_file():
            try:
                pause = read_json(pause_path)
                result['source_pause'] = {key:pause.get(key) for key in ('reason','origin','paused_at','run_dir')}
            except (OSError,ValueError):
                result['source_pause'] = {'reason':'pause_record_unreadable'}
        state_path = root/'database.status.json'
        if state_path.is_file():
            state = observe('database_status',lambda:read_json(state_path), {})
            from amazon_pages.utils.windows_support import process_identity
            try:
                alive = process_identity(state.get('pid',0)) is not None
            except OSError:
                alive = None
            result['database_supervisor'] = {key:state.get(key) for key in
                ('pid','state','heartbeat_at','adopted_existing','log_dir')}
            result['database_supervisor']['process_alive'] = alive
            if local_only and state.get('postgres_identity'):
                def database_alive():
                    identity = process_identity(state['postgres_pid'])
                    return identity == state['postgres_identity'] if identity is not None else False
                result['postgres_running'] = observe('postgres_process',database_alive)
        if (root/'latest_launch.json').exists():
            pointer = observe('latest_launch',lambda:read_json(root/'latest_launch.json'), {})
            folder = Path(pointer.get('directory',root/'missing_launch'))
            if inside(folder,root) and (folder/'worker.json').exists():
                result['latest_worker'] = observe('worker_status',lambda:read_json(folder/'worker.json'), {})
                worker_state = result['latest_worker']
                if worker_state.get('pid') and worker_state.get('started_at'):
                    def worker_alive():
                        from amazon_pages.utils.windows_support import process_identity
                        identity = process_identity(worker_state['pid'])
                        if identity is None:
                            return False
                        # PID reuse must not make an old launch look active.
                        return abs(identity['created_epoch']-datetime.fromisoformat(worker_state['started_at']).timestamp()) < 60
                    result['latest_worker_process_alive'] = observe('worker_process',worker_alive)
                batch = worker_state.get('batch_id') or worker_state.get('acquisition_summary', {}).get('batch_id', '')
                if re.fullmatch(r'parallel_[0-9a-f]{32}', str(batch)):
                    progress_path = ROOT/'output/stage18'/batch/'status.json'
                    if progress_path.is_file():
                        progress = observe('batch_progress',lambda:read_json(progress_path), {})
                        if progress.get('batch_id') == batch:
                            result['progress'] = progress

        if errors:
            result['status_errors'] = errors
        return result
    if action == 'stop':
        current = task_api(config,path,'Query','collector')
        if current.get('state') not in ('Running','Queued'):
            raise Failure('no_active_collector_task')
        pointer = json.loads((root/'latest_launch.json').read_text(encoding='utf-8'))
        folder = Path(pointer['directory'])
        if not inside(folder,root):
            raise Failure('invalid_launch_directory')
        (folder/'CANCEL').touch()
        if (folder/'worker.json').exists():
            state = json.loads((folder/'worker.json').read_text(encoding='utf-8'))
            if state.get('stop_file'):
                target = Path(state['stop_file'])
                if not inside(target,ROOT/'output/overnight'):
                    raise Failure('invalid_acquisition_stop_path')
                target.touch()
        return {'stop_requested':folder.name,'database_left_running':True}
    private_environment(config)
    from amazon_pages.utils.overnight import planned_budget
    planned_budget(hours)
    if not 1 <= max_products <= 253059 or not 1 <= reserve_gb <= 10000:
        raise Failure('invalid_budget')
    with controller_lock(root/'controller.lock'):
        task = task_api(config,path,'Query','collector')
        if not task.get('exists'):
            raise Failure('run_windows_install_first')
        if task.get('state') in ('Running','Queued'):
            if action == 'start':
                announce('[采集任务] 已有任务在运行；本次参数不覆盖旧任务，仅连接日志查看。')
                return {'already_running':True,'requested_settings_not_applied':True,
                        'independent_of_launch_terminal':True}
            raise Failure('collector_already_running')
        if task.get('needs_hidden_upgrade'):
            announce('[采集任务] 将本项目的旧采集任务升级为无窗口运行。')
            task_api(config,path,'Ensure','collector')
        start_database(config,path)
        announce('[预检] 数据库已就绪，检查连接、权限、队列和网站来源暂停。')
        if action == 'check':
            _,_,result = health(config,hours,max_products,reserve_gb,execution_mode)
            return {'preflight':result,'collector_started':False}
        # Fail immediately on stale acquisition state rather than acknowledge a doomed task.
        capture,_,ready = health(config,hours,max_products,reserve_gb,execution_mode)
        announce('[采集模式] '+capture.execution_mode+'；仅作用于本次启动。')
        if (root/'collector_process.lock').exists():
            raise Failure('windows_runtime_lock_exists_do_not_delete')
        if (root/'latest_launch.json').exists():
            prior = json.loads((root/'latest_launch.json').read_text(encoding='utf-8'))
            prior_folder = Path(prior['directory'])
            if inside(prior_folder,root) and not (prior_folder/'worker.json').exists():
                raise Failure('previous_task_submission_unacknowledged_inspect_before_restart')
        token = uuid.uuid4().hex
        folder = root/token
        folder.mkdir(parents=True)
        atomic(folder/'request.json',{'hours':hours,'max_products':max_products,'reserve_gb':reserve_gb,
                                     'execution_mode':capture.execution_mode,'submitted_at':now()})
        atomic(root/'latest_launch.json',{'launch_id':token,'directory':str(folder)})
        task_api(config,path,'Run','collector')
        announce('[采集任务] 已提交，等待后台进程确认；确认后将显示实时状态。')
        deadline = time.monotonic()+20
        while time.monotonic()<deadline:
            if (folder/'worker.json').exists():
                return {'submitted':token,'worker':str(folder/'worker.json'),
                        'console':str(folder/'console.log'),'preflight':ready,
                        'execution_mode':capture.execution_mode,
                        'independent_of_launch_terminal':True}
            time.sleep(.25)
        raise Failure('task_submitted_but_not_acknowledged_inspect_task_scheduler')


def main(argv=None):
    global HUMAN_PROGRESS
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=('install','start','check','status','stop','config','watch','worker'))
    parser.add_argument('--runtime',type=Path,default=ROOT/'deploy/windows/runtime.local.json')
    parser.add_argument('--hours',type=float,default=10)
    parser.add_argument('--max-products',type=int,default=10000)
    parser.add_argument('--reserve-gb',type=float,default=10)
    parser.add_argument('--execution-mode',choices=('serial','pipeline'),
                        help='Override capture configuration for this launch only')
    parser.add_argument('--role',choices=('database','collector'))
    parser.add_argument('--watch-interval',type=int,default=30)
    parser.add_argument('--watch-seconds',type=float)
    args = parser.parse_args(argv)
    HUMAN_PROGRESS = args.action in ('start','check')
    try:
        if sys.platform != 'win32':
            raise Failure('windows_host_required')
        path = args.runtime.resolve()
        if args.action == 'install' and not path.exists():
            atomic(path,json.loads((ROOT/'deploy/windows/runtime.example.json').read_text(encoding='utf-8')))
        config = load_config(path)
        if args.action == 'watch':
            from amazon_pages.utils.windows_watch import watch
            return watch(sys.modules[__name__],config,path,args.watch_interval,args.watch_seconds,
                events_path=ROOT/'output/windows_runtime/watch'/(uuid.uuid4().hex+'.jsonl'))
        if args.action == 'worker':
            if not args.role:
                raise Failure('worker_role_required')
            # pythonw has no terminal. Preserve startup/lock failures as well.
            log = ROOT/'output/windows_runtime'/(args.role+'_launcher.log')
            log.parent.mkdir(parents=True,exist_ok=True)
            with log.open('a',encoding='utf-8',buffering=1) as stream, redirect_stdout(stream), redirect_stderr(stream):
                try:
                    return worker(config,path,args.role)
                except Exception as exc:
                    atomic(log.with_suffix('.json'),{'state':'failed','at':now(),
                        'failure':failure_code(exc),'error_type':type(exc).__name__})
                    raise
        result = control(config,path,args.action,args.hours,args.max_products,args.reserve_gb,args.execution_mode)
        print(json.dumps(result,ensure_ascii=False),flush=True)
        return 0
    except Exception as exc:
        code = failure_code(exc)
        print(json.dumps({'failed':code,
                          'error_type':type(exc).__name__}),flush=True)
        if args.action in ('start','check'):
            help_text = {
                'pipeline_commits_require_explicit_recovery':'发现流水线待确认提交；先对原批次补登记，不会自动重抓、删锁或清除来源暂停。',
                'restricted_source_requires_manual_review':'数据库准备已通过，当前阻塞是网站验证暂停；需复核来源证据，不会自动清除暂停。',
                'postgres_running_outside_managed_task_review_before_restart':'数据库仍在，但无法证明可安全接管；已保留数据库进程和锁，未执行重启。',
                'collector_already_running':'采集正在运行；请用Watch查看状态，用Stop请求安全停止。',
                'unfinished_acquisition_requires_review':'发现未结束的历史尝试，需先核验并收尾；本次没有派发新页面。'
            }.get(code)
            if help_text:
                print('[原因] '+help_text,flush=True)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
