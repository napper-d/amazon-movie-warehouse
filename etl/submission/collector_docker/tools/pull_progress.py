"""Read-only console progress for result downloads and long local processing."""
import json
from pathlib import Path
import tarfile
import threading
import time


def duration(seconds):
    seconds = max(0,int(seconds))
    minutes,seconds = divmod(seconds,60)
    hours,minutes = divmod(minutes,60)
    return f'{hours:02d}:{minutes:02d}:{seconds:02d}'


def emit(message):
    print(message,flush=True)


class Phase:
    """Keep the terminal responsive while the main thread performs blocking work."""
    def __init__(self,label,*,detail=None,interval=15,output=emit):
        self.label,self.detail,self.interval,self.output = label,detail,interval,output
        self.stop = threading.Event()

    def __enter__(self):
        self.started = time.monotonic()
        self.output(f'[{self.label}] 开始。')
        self.thread = threading.Thread(target=self._watch,daemon=True)
        self.thread.start()
        return self

    def _watch(self):
        while not self.stop.wait(self.interval):
            elapsed = time.monotonic()-self.started
            try:
                message = self.detail(elapsed) if self.detail else f'处理中，已用 {duration(elapsed)}'
            except (OSError,ValueError):
                message = f'处理中，已用 {duration(elapsed)}'
            if not self.stop.is_set():
                self.output(f'[{self.label}] {message}')

    def note(self,message):
        self.output(f'[{self.label}] {message}')

    def __exit__(self,kind,value,traceback):
        self.stop.set()
        self.thread.join(timeout=1)
        elapsed = time.monotonic()-self.started
        self.output(f'[{self.label}] '+('完成' if kind is None else '未完成')+f'，耗时 {duration(elapsed)}。')


class ImportProgress:
    """Rows/batches processed inside one transaction are not committed rows yet."""
    def __init__(self,packages,*,output=emit,per_package=False):
        self.total_packages = len(packages)
        self.total_records = sum(len(p['records']) for p in packages)
        self.completed_packages = self.processed_records = 0
        self.current_package = self.current_records = self.current_total = 0
        self.inserted = self.reused = 0
        self.message = '准备数据库连接'
        self.committed = False
        self.per_package = per_package
        self.committed_packages = self.committed_records = 0
        self.current_committed = False
        self.started = time.monotonic()
        self.output = output
        self.lock = threading.Lock()

    def __call__(self,event,**details):
        with self.lock:
            if event=='stage':
                self.message = details['message']
            elif event=='package_start':
                self.current_package = details['number']
                self.current_records = 0
                self.current_total = details['records']
                self.current_committed = False
                self.message = '处理当前包'
            elif event=='record_complete':
                self.current_records += 1
                self.processed_records += 1
                self.inserted += int(details['inserted'])
                self.reused += int(not details['inserted'])
            elif event=='package_complete':
                self.completed_packages += 1
            elif event=='committing':
                self.message = '等待当前包事务提交' if self.per_package else '所有包已处理，等待事务提交'
            elif event=='package_skipped':
                self.current_records = details['records']
                self.processed_records += details['records']
                self.reused += details['records']
                self.completed_packages += 1
            elif event=='package_committed':
                self.committed_packages += 1
                self.committed_records += details['records']
                self.current_committed = True
                self.message = f'第 {details["number"]} 包'+('原已入库，已跳过' if details['skipped'] else '事务已提交')
            elif event=='committed':
                self.committed = True
                self.message = '事务已提交'
            else:
                raise ValueError('unknown import progress event')
        if event in (('package_committed','committed') if self.per_package else ('package_complete','committing','committed')):
            self.output('[数据库入库] '+self.sample(time.monotonic()-self.started))

    def sample(self,elapsed):
        with self.lock:
            text = (f'已处理 {self.completed_packages}/{self.total_packages} 个包，'
                    f'{self.processed_records}/{self.total_records} 条；'
                    f'新增 {self.inserted} 条，复用 {self.reused} 条')
            if self.per_package:
                text = f'已提交/确认 {self.committed_packages}/{self.total_packages} 个包，{self.committed_records}/{self.total_records} 条；'+text
            if self.current_package and self.completed_packages<self.total_packages:
                text += f'；当前第 {self.current_package} 包 {self.current_records}/{self.current_total} 条'
            state = ('全部包已提交' if self.committed else '当前包已提交' if self.current_committed else '当前包尚未提交') if self.per_package else ('已提交' if self.committed else '事务尚未提交')
            text += f'；{self.message}；'+state
            return text+f'；已用 {duration(elapsed)}'


class DownloadProgress:
    """Observe the growing tar file; never alter SSH output or published packages."""
    def __init__(self,path,node_id,assignment_id):
        self.path = Path(path)
        self.node_id,self.assignment_id = node_id,assignment_id
        self.previous_bytes = 0
        self.previous_elapsed = 0
        self.last_growth = 0
        self.metadata = None

    def _metadata(self):
        if self.metadata is not None:
            return self.metadata
        try:
            with self.path.open('rb') as stream:
                header = stream.read(512)
                if len(header)!=512:
                    return None
                member = tarfile.TarInfo.frombuf(header,'utf-8','strict')
                if member.name!='index.json' or not member.isfile() or not 0<member.size<=8*1024**2:
                    return None
                data = stream.read(member.size)
                if len(data)!=member.size:
                    return None
                index = json.loads(data)
            if index['node_id']!=self.node_id or index['assignment_id']!=self.assignment_id:
                return None
            entries = {v['batch_id']:v for v in index['bundles']}
            selected = index['transferred']
            sizes = [entries[name]['bytes'] for name in selected]
            if any(type(size) is not int or size<0 for size in sizes):
                return None
            self.metadata = dict(count=len(selected),ready=len(entries),bytes=sum(sizes))
        except (OSError,ValueError,KeyError,TypeError,tarfile.TarError,UnicodeError):
            return None
        return self.metadata

    def sample(self,elapsed):
        try:
            received = self.path.stat().st_size
        except OSError:
            received = self.previous_bytes
        delta = max(0,received-self.previous_bytes)
        rate = delta/max(0.001,elapsed-self.previous_elapsed)
        if delta:
            self.last_growth = elapsed
        self.previous_bytes,self.previous_elapsed = received,elapsed
        if received==0:
            return f'尚未收到数据，等待 SSH 认证或服务器响应；已用 {duration(elapsed)}。如有密码或密钥口令提示，请在当前窗口输入。'
        meta = self._metadata()
        size = f'{received/1024**2:.1f} MiB'
        if meta and meta['bytes']:
            total = meta['bytes']
            percent = min(99.9,100*received/total)
            size += f' / 约 {total/1024**2:.1f} MiB（{percent:.1f}%），本次 {meta["count"]} 包'
        message = f'已接收 {size}，近期速度 {rate/1024**2:.2f} MiB/s，已用 {duration(elapsed)}'
        stalled = elapsed-self.last_growth
        if delta==0 and stalled>=6:
            message += f'；连续 {int(stalled)} 秒无新增数据，正在等待后续传输'
        elif rate>0 and meta and meta['bytes']>received:
            message += f'，预计剩余约 {duration((meta["bytes"]-received)/rate)}'
        return message
