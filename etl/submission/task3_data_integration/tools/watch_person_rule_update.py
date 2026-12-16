"""Read-only progress display; never starts, stops or changes an ETL job."""
import argparse
from collections import deque
import datetime
import json
import math
import os
from pathlib import Path
import sqlite3
import time

TASK=Path(__file__).resolve().parents[1]


def snapshot(work):
    path=work/'integration.sqlite'
    if not path.exists():return {'message':'尚未创建更新结果库'}
    c=sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=2);c.row_factory=sqlite3.Row
    try:
        row=c.execute('SELECT * FROM update_run WHERE id=1').fetchone()
        if not row:return {'message':'尚未建立更新检查点'}
        state=dict(row);sig=json.loads(state.pop('signature'))
        last=c.execute('SELECT batch_no,committed_at FROM update_batch ORDER BY batch_no DESC LIMIT 1').fetchone()
    finally:c.close()
    total=None
    source=sqlite3.connect(Path(sig['source']).as_uri()+'?mode=ro',uri=True,timeout=2)
    try:
        if sig['pilot']:total=source.execute("SELECT count(*) FROM decision WHERE kind='person'").fetchone()[0]
        else:
            r=source.execute("SELECT n FROM progress_metric WHERE scope='decision:person' AND key='review'").fetchone()
            if r:total=r[0]
    finally:source.close()
    return dict(state=state,total=total,last=dict(last) if last else None,run_key=dumps_signature(sig))


def dumps_signature(sig):
    return json.dumps(sig,sort_keys=True)


class RateMonitor:
    def __init__(self):
        self.points=deque();self.key=None

    def update(self,value,now=None):
        now=time.monotonic() if now is None else now
        s=value['state'];processed=s['processed'];key=value['run_key']
        if key!=self.key or (self.points and processed<self.points[-1][1]):
            self.points.clear();self.key=key
        if not s['initialized']:
            self.points.clear();return None,None
        if s['complete']:
            self.points.clear();return 0.0,0.0
        previous=self.points[-1] if self.points else None
        self.points.append((now,processed))
        while len(self.points)>1 and self.points[0][0]<now-60:
            self.points.popleft()
        instant=(processed-previous[1])/(now-previous[0]) if previous and now>previous[0] else None
        first=self.points[0]
        average=(processed-first[1])/(now-first[0]) if now>first[0] else None
        return instant,average


def eta_text(value,average):
    s,total=value['state'],value['total']
    if s['complete']:return '配对处理已完成'
    if not s['initialized']:return '初始化期间暂不估算'
    if total is not None and s['processed']>=total:return '配对已处理完，等待收尾'
    if average is None:return '采样中，等待下次刷新'
    if average<=0 or total is None:return '近期无新增提交，暂不可估算'
    seconds=math.ceil((total-s['processed'])/average)
    days,seconds=divmod(seconds,86400);hours,seconds=divmod(seconds,3600);minutes,seconds=divmod(seconds,60)
    return (f'{days}天 ' if days else '')+f'{hours:02d}:{minutes:02d}:{seconds:02d}（按近一分钟速率估算）'


def show(work,rates=None):
    value=snapshot(work)
    print('人物规则更新：只读进度监控')
    print(datetime.datetime.now().astimezone().strftime('%Y-%m-%d %H:%M:%S'))
    print('关闭此监控窗口不影响作业；请保持原作业窗口打开。\n')
    if 'message' in value:print(value['message']);return
    s,total,last=value['state'],value['total'],value['last']
    status='配对处理已完成' if s['complete'] else ('初始化尚未提交完成' if not s['initialized'] else '配对处理尚未完成')
    print('已提交状态：'+status)
    progress=f"{s['processed']:,}"+(f" / {total:,}  ({s['processed']/total:.2%})" if total else '')
    print('已处理配对：'+progress)
    instant,average=(rates or RateMonitor()).update(value)
    if not s['initialized']:
        print('处理速率：初始化期间暂不计算')
    else:
        fmt=lambda rate:'采样中' if rate is None else f'{rate:,.1f} 对/秒（{rate*60:,.0f} 对/分钟）'
        print('当前提交速率：'+fmt(instant))
        print('近一分钟速率：'+fmt(average))
    print('预计剩余时间：'+eta_text(value,average))
    print(f"新增合并建议：{s['proposed']:,}")
    print(f"通过簇检查：  {s['applied']:,}")
    print(f"簇级保留复核：{s['blocked']:,}")
    if last:
        when=datetime.datetime.fromisoformat(last['committed_at']).astimezone()
        print(f"最近提交批次：{last['batch_no']:,}")
        print('最近提交时间：'+when.strftime('%Y-%m-%d %H:%M:%S'))
    else:print('最近提交批次：无（初始化事务未完成前，进度保持为0）')
    print('\n进度来自数据库检查点，不据此判断进程是否仍然存活。')
    print('最终成功以 Kitchen 正常结束及 summary.json 的质量检查为准。')
    print('速率按每5秒刷新间已提交的配对数计算；近一分钟不足60秒时按已采样时长计算。')


def main():
    p=argparse.ArgumentParser();p.add_argument('--work',type=Path,default=TASK/'output/entity_merge_person_v2_full');p.add_argument('--once',action='store_true');a=p.parse_args()
    rates=RateMonitor()
    while True:
        if not a.once:os.system('cls')
        try:show(a.work,rates)
        except (sqlite3.Error,OSError,ValueError) as e:print('暂时无法读取检查点，稍后重试：'+str(e))
        if a.once:return
        time.sleep(5)


if __name__=='__main__':
    try:main()
    except KeyboardInterrupt:pass
