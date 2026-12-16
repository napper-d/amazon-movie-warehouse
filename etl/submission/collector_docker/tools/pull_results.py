"""Download immutable READY bundles over one SSH session, import locally, then verify."""
import argparse
import contextlib
import datetime as dt
import ipaddress
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from collector.storage import VERSION, safe_file, single_writer, sync_dir
from collector.core.utils.live_capture import atomic_json
from tools.send_assignment import find_ssh_tool
from tools.import_results import load_packages, plan, apply_by_package
from tools.verify_db_import import verify_import
from tools.pull_progress import Phase, DownloadProgress, ImportProgress, emit
from tools.receive_bundle import receive
from collector.reclaim import PROTOCOL
from tools.bundle_validation import BundleValidation, file_stamp
from tools.db_connection import RetryingConnect, check_database
from tools.install_assignment_index import ensure_assignment_index

# Runs with the server's Python standard library. It only reads config and exports.
REMOTE_PROGRAM = r'''
import io,json,os,re,sys,tarfile,fcntl
from pathlib import Path
request=json.load(sys.stdin)
root=Path(request['directory'])
config=json.loads((root/'config/collector.json').read_text('utf-8-sig'))
for key in ('node_id','assignment_id'):
    if config[key]!=request[key]: raise ValueError('remote collector identity differs')
exports=root/'data/exports'
capability=root/'reclaim-capability.json'
if not capability.exists(): capability=root/'data/reclaim-capability.json'
protocol=json.loads(capability.read_text('utf-8'))['protocol'] if capability.exists() else None
lock=None
if protocol:
    lock=(root/'data/transfer/collector.lock').open('rb')
    fcntl.flock(lock,fcntl.LOCK_EX)
bundles=[]
targets=request.get('batches')
if targets is not None:
    if (not isinstance(targets,list) or not 1<=len(targets)<=20
            or any(not isinstance(batch,str) or not re.fullmatch('[A-Za-z0-9_-]+',batch) for batch in targets)
            or len(targets)!=len(set(targets))): raise ValueError('invalid targeted batch list')
    # The caller retains the first full snapshot. Subsequent batches need only
    # their own READY and reclamation state, under the same transfer lock.
    ready_paths=[exports/batch/'READY.json' for batch in sorted(targets)]
else:
    ready_paths=sorted(exports.glob('*/READY.json')) if exports.exists() else []
if exports.exists():
    for ready_path in ready_paths:
        folder=ready_path.parent
        if folder.is_symlink() or ready_path.is_symlink(): raise ValueError('symlink export refused')
        ready=json.loads(ready_path.read_text('utf-8'))
        batch=folder.name
        if not re.fullmatch('[A-Za-z0-9_-]+',batch) or ready['batch_id']!=batch: raise ValueError('invalid batch')
        if ready['archive']!='bundle.tar' or ready['version']!=request['version']: raise ValueError('unsupported bundle')
        archive=folder/'bundle.tar'
        ledger_path=folder/'RECLAIMED.json'
        ledger=json.loads(ledger_path.read_text('utf-8')) if ledger_path.exists() else {}
        reclaimed=bool(ledger)
        if reclaimed:
            if request['known'].get(batch)!=ready['sha256']: raise ValueError('server payload reclaimed; restore the verified local bundles cache before pulling this assignment')
        elif archive.is_symlink() or not archive.is_file() or archive.stat().st_size!=ready['bytes']: raise ValueError('archive missing or changed')
        if type(ready['record_count']) is not int or not 1<=ready['record_count']<=200: raise ValueError('invalid count')
        if not re.fullmatch('[0-9a-f]{64}',ready['sha256']): raise ValueError('invalid digest')
        bundles.append(dict(batch_id=batch,sha256=ready['sha256'],bytes=ready['bytes'],record_count=ready['record_count'],
                            server_reclaimed=ledger.get('state')=='reclaimed',server_freed_bytes=ledger.get('freed_bytes',0)))
if targets is not None and len(bundles)!=len(targets): raise ValueError('targeted READY bundle missing')
selected=[]
for entry in bundles:
    old=request['known'].get(entry['batch_id'])
    if old is not None and old!=entry['sha256']: raise ValueError('READY bundle changed since previous download')
    if (old is None and (request.get('batches') is None or entry['batch_id'] in request['batches'])
            and (not request['max_bundles'] or len(selected)<request['max_bundles'])): selected.append(entry)
index=dict(version=request['version'],node_id=request['node_id'],assignment_id=request['assignment_id'],bundles=bundles,transferred=[e['batch_id'] for e in selected],reclaim_protocol=protocol)
with tarfile.open(fileobj=sys.stdout.buffer,mode='w|') as output:
    data=json.dumps(index,separators=(',',':')).encode()
    member=tarfile.TarInfo('index.json'); member.size=len(data)
    output.addfile(member,io.BytesIO(data))
    for entry in selected:
        for name in ('bundle.tar','READY.json'):
            output.add(exports/entry['batch_id']/name,arcname=entry['batch_id']+'/'+name,recursive=False)
'''


def known_bundles(cache, verification=None):
    verification = verification if verification is not None else BundleValidation()
    known = {}
    paths = sorted(cache.glob('*/READY.json'))
    if paths:
        with Phase('本机缓存校验') as progress:
            for number,ready in enumerate(paths,1):
                progress.note(f'正在校验 {number}/{len(paths)}：{ready.parent.name}')
                verification.verify(ready.parent)
                value = json.loads(ready.read_text('utf-8'))
                known[ready.parent.name] = value['sha256']
    else:
        emit('[本机缓存] 尚无完成包，将查询服务器。')
    if paths:
        emit(f'[本机缓存] 已检查 {len(paths)} 包；历史校验复用 {verification.persistent_bundle_hits} 包，'
             f'本次完整校验 {verification.full_checks} 包。')
    return known


def download(*,server,user,port,remote_directory,node_id,assignment_id,cache,identity_file=None,
             max_bundles=0,min_free_gb=2,runner=subprocess.run,verification=None,known=None,batches=None):
    verification = verification if verification is not None else BundleValidation()
    cache = Path(cache).resolve()
    cache.mkdir(parents=True,exist_ok=True)
    known = known_bundles(cache,verification) if known is None else dict(known)
    incoming = cache.parent/'incoming'/uuid.uuid4().hex
    incoming.mkdir(parents=True)
    stream_path = incoming/'download.tar.partial'
    request = dict(directory=remote_directory,node_id=node_id,assignment_id=assignment_id,
                   version=VERSION,known=known,max_bundles=max_bundles,batches=batches)
    command = [find_ssh_tool('ssh'),'-p',str(port),'-o','ConnectTimeout=20','-o','ServerAliveInterval=15']
    if identity_file:
        command += ['-i',str(identity_file),'-o','IdentitiesOnly=yes']
    command += [user+'@'+server,'python3 -c '+shlex.quote(REMOTE_PROGRAM)]
    emit(f'[连接] 服务器 {server}，本机已校验 {len(known)} 包；如有 SSH 认证提示，请在当前窗口完成。')
    if shutil.disk_usage(cache).free < min_free_gb*1024**3:
        raise ValueError('not enough local disk reserve')
    # stdout is binary tar; SSH prompts/errors remain on the interactive terminal.
    with tempfile.TemporaryFile(dir=incoming) as source, stream_path.open('wb') as target:
        source.write(json.dumps(request).encode()); source.seek(0)
        observer = DownloadProgress(stream_path,node_id,assignment_id)
        with Phase('下载传输',detail=observer.sample):
            status = runner(command,stdin=source,stdout=target,check=False)
            target.flush(); os.fsync(target.fileno())
            if status.returncode:
                raise RuntimeError(f'SSH download failed (exit {status.returncode}); incomplete data retained at {incoming}; no database import started')
        emit(f'[下载传输] 已收到 {stream_path.stat().st_size/1024**2:.1f} MiB，开始检查数据完整性。')
    with Phase('解包与完整性校验'):
        index = unpack_response(stream_path,incoming,cache,node_id,assignment_id,min_free_gb,verification=verification)
    emit(f'[结果包] 服务器已完成 {len(index["bundles"])} 包，本次新下载并校验 {len(index["transferred"])} 包。')
    stream_path.unlink()
    try:
        incoming.rmdir()
    except OSError:
        pass
    return index


def acknowledge_local(cache, archive_root, index, receipt_path, min_free_gb=2, *, verification=None,
                      on_batch=None,batch_size=5,history=None):
    """Only durable, fully verified local archives may authorize remote deletion."""
    receipts = []
    archive_timings = history if history is not None else []
    if batch_size < 1:
        raise ValueError('cleanup batch size must be positive')
    submitted = 0
    verification = verification if verification is not None else BundleValidation()
    archive_root = Path(archive_root)
    archive_root.mkdir(parents=True,exist_ok=True)
    eligible = [entry for entry in index['bundles'] if (Path(cache)/entry['batch_id']/'READY.json').exists()]
    state = dict(packages=0,records=0,current='准备归档')
    total_records = sum(entry['record_count'] for entry in eligible)
    def flush():
        nonlocal submitted
        request = dict(protocol=PROTOCOL,node_id=index['node_id'],assignment_id=index['assignment_id'],receipts=list(receipts))
        atomic_json(receipt_path,request)
        sync_dir(Path(receipt_path).parent)
        if on_batch is not None and len(receipts)>submitted:
            # Persist the durable receipt before attempting SSH. A failed send
            # leaves every published archive and receipt available for retry.
            on_batch(dict(request,receipts=receipts[submitted:]))
            submitted = len(receipts)
        return request
    def detail(elapsed):
        snapshot = dict(state)
        return (f'已归档 {snapshot["packages"]}/{len(eligible)} 个包，{snapshot["records"]}/{total_records} 条；'
                f'{snapshot["current"]}')
    with Phase('本机归档与服务器清理凭据',detail=detail) as progress:
        for number,entry in enumerate(eligible,1):
            folder = Path(cache)/entry['batch_id']
            if not (folder/'READY.json').exists():
                continue  # --max-bundles may leave some packages on the server.
            ready = json.loads((folder/'READY.json').read_text('utf-8'))
            if any(ready[k] != entry[k] for k in ('batch_id','sha256','bytes','record_count')):
                raise ValueError('local bundle differs from server before acknowledgement')
            state['current'] = f'正在确认第 {number} 包：{entry["batch_id"]}'
            if not (archive_root/entry['batch_id']).exists():
                manifest = verification.verify(folder)
                needed = sum(f['bytes'] for f in manifest['files']) + 8*1024**2
                if shutil.disk_usage(archive_root).free < needed + min_free_gb*1024**3:
                    raise ValueError('not enough local archive space; no server cleanup confirmed')
            received = receive(folder, archive_root,verification=verification)
            archive_timings.append(dict(batch_id=entry['batch_id'],reused=received['reused'],
                                        timings=received.get('timings',{})))
            atomic_json(Path(receipt_path).with_name('archive-performance.latest.json'),
                        dict(packages=archive_timings,completed_packages=len(archive_timings)))
            if not entry.get('server_reclaimed',False):
                receipts.append(dict(entry, local_archive_verified=True, local_archive=received['directory']))
            state.update(packages=number,records=state['records']+entry['record_count'],current='当前包已归档')
            progress.note(detail(0))
            if on_batch is not None and len(receipts)-submitted>=batch_size:
                flush()
        request = flush()
    return request


def reclaim_remote(*, server, user, port, remote_directory, request, identity_file=None, runner=subprocess.run):
    if not request['receipts'] and not request.get('status_batches'):
        return dict(completed_bundles=0,queued_bundles=0,acknowledged_freed_bytes=0)
    # Only an installed and tested image processes deletion requests; no shell rm.
    command = [find_ssh_tool('ssh'),'-p',str(port),'-o','ConnectTimeout=20','-o','ServerAliveInterval=15']
    if identity_file:
        command += ['-i',str(identity_file),'-o','IdentitiesOnly=yes']
    script = ('cd '+shlex.quote(remote_directory)+' && docker compose -p '+shlex.quote(request['assignment_id'])+
              ' run --rm --no-deps -T collector reclaim --config /app/config/collector.json')
    with Phase('服务器确认与空间回收'):
        result = runner([*command,user+'@'+server,script],input=json.dumps(request).encode(),
                        stdout=subprocess.PIPE,stderr=subprocess.PIPE,check=False)
        if result.returncode:
            error=(result.stderr or b'').decode('utf-8',errors='replace').strip()[-3000:]
            output=(result.stdout or b'').decode('utf-8',errors='replace').strip()[-1000:]
            raise RuntimeError(f'server cleanup confirmation failed (exit {result.returncode}); '
                'local files retained; retry the same pull to finish confirmation; '
                f'stderr: {error or "(empty)"}; stdout: {output or "(empty)"}')
        lines = result.stdout.decode('utf-8').splitlines()
        report = json.loads(lines[-1])
        if report.get('protocol') != PROTOCOL:
            raise ValueError('server returned an unsupported cleanup protocol')
    emit(f'[服务器清理] 已回收 {report["completed_bundles"]} 包，排队 {report["queued_bundles"]} 包；'
         f'已确认包累计释放 {report["acknowledged_freed_bytes"]/1024**3:.2f} GiB。')
    if report['queued_bundles']:
        emit('[服务器清理] 采集器将在当前记录处理完毕或磁盘等待期间自动回收；可以关闭本机。')
    return report


def unpack_response(stream_path,incoming,cache,node_id,assignment_id,min_free_gb=2, *, verification=None):
    """Validate the outer transport and each original bundle before cache publication."""
    verification = verification if verification is not None else BundleValidation()
    with tarfile.open(stream_path,'r:') as bundle:
        members = bundle.getmembers()
        by_name = {m.name:m for m in members}
        if len(by_name)!=len(members) or any(not m.isfile() for m in members):
            raise ValueError('download must contain unique regular files only')
        for member in members:
            safe_file(incoming,member.name)
        member = by_name.get('index.json')
        if member is None or member.size > 8*1024**2:
            raise ValueError('missing or oversized download index')
        index = json.load(bundle.extractfile(member))
        if (index['version']!=VERSION or index['node_id']!=node_id or index['assignment_id']!=assignment_id):
            raise ValueError('download source identity differs')
        entries = {e['batch_id']:e for e in index['bundles']}
        transferred = index['transferred']
        if len(entries)!=len(index['bundles']) or len(set(transferred))!=len(transferred):
            raise ValueError('duplicate batch identity')
        for batch,entry in entries.items():
            if (not re.fullmatch(r'[A-Za-z0-9_-]+',batch) or not re.fullmatch(r'[0-9a-f]{64}',entry['sha256'])
                    or type(entry['bytes']) is not int or entry['bytes']<1
                    or type(entry['record_count']) is not int or not 1<=entry['record_count']<=200):
                raise ValueError('invalid bundle index entry')
        expected = {'index.json'} | {f'{batch}/{name}' for batch in transferred for name in ('READY.json','bundle.tar')}
        if set(by_name)!=expected or not set(transferred).issubset(entries):
            raise ValueError('downloaded file set differs')
        needed = sum(m.size for m in members)
        if shutil.disk_usage(cache).free < needed+min_free_gb*1024**3:
            raise ValueError('not enough space to unpack download while keeping disk reserve')
        for number,batch in enumerate(transferred,1):
            emit(f'[解包与完整性校验] 正在处理 {number}/{len(transferred)}：{batch}')
            folder = incoming/batch
            folder.mkdir()
            for name in ('READY.json','bundle.tar'):
                with bundle.extractfile(by_name[f'{batch}/{name}']) as source, (folder/name).open('xb') as target:
                    shutil.copyfileobj(source,target)
                    target.flush(); os.fsync(target.fileno())
            ready = json.loads((folder/'READY.json').read_text('utf-8'))
            entry = entries[batch]
            if any(ready[k]!=entry[k] for k in ('batch_id','sha256','bytes','record_count')):
                raise ValueError('READY metadata differs from download index')
            manifest = verification.verify(folder)
            if manifest['assignment']['node_id']!=node_id or manifest['assignment']['assignment_id']!=assignment_id:
                raise ValueError('bundle belongs to a different assignment')
        # Nothing is made importable until all transferred bundles have passed.
        for batch in transferred:
            dest = cache/batch
            if dest.exists():
                verification.verify(dest)
                if json.loads((dest/'READY.json').read_text('utf-8'))['sha256']!=entries[batch]['sha256']:
                    raise ValueError('local cache conflicts with downloaded bundle')
            else:
                (incoming/batch).rename(dest)
                verification.moved(incoming/batch,dest)
    return index


def import_cached(cache,archive_root,connect,*,mode='apply',report=None,verification=None):
    from tools.import_audit_cache import ImportAuditCache,database_scope,ledger_fingerprints
    verification = verification if verification is not None else BundleValidation()
    audits=ImportAuditCache(verification,cache)
    scope=None
    prior_ledger={}
    if not list(Path(cache).glob('*/READY.json')):
        emit('[等待结果] 服务器尚无可入库的完成包，本次不写数据库。')
        return dict(state='waiting_for_ready',imported_attempts=0)
    with Phase('待入库结果包校验'):
        packages = load_packages(cache,verification=verification)
    with Phase('数据库预检'):
        with connect(options='-c default_transaction_read_only=on -c statement_timeout=60000') as conn:
            assessment = plan(conn,packages)
            scope=database_scope(conn)
            if mode=='apply' and not verification.force_full and scope is not None:
                prior_ledger=ledger_fingerprints(conn,packages)
    emit(f'[数据库预检] 共 {assessment["records"]} 条，待新增 {assessment["new_records"]} 条，已入库 {assessment["already_imported"]} 条。')
    result = dict(state='planned',plan=assessment)
    if report:
        atomic_json(report,result)
    if not assessment['ready']:
        raise ValueError('database conflicts found; inspect the saved plan; no database import committed')
    if mode=='plan':
        return result
    # The cleanup phase already published and verified these archives. Hand
    # their directories directly to the importer, instead of rescanning every
    # archived file through receive(). Snapshot bodies are still checked inside
    # the DB transaction, and post-import verification remains unchanged.
    pending=[]
    handed_off=0
    archive_root=Path(archive_root).resolve()
    for package in packages:
        batch=package['batch_id']
        if not re.fullmatch(r'[A-Za-z0-9_-]+',batch):
            raise ValueError('invalid archive batch identifier')
        destination=archive_root/batch
        cached=verification.archives.get(destination)
        if cached is None:
            pending.append(package)
            continue
        if cached[0]!=package['archive_sha256']:
            raise ValueError('verified archive source identity differs before import')
        if (not destination.is_dir() or destination.is_symlink()
                or getattr(destination,'is_junction',lambda:False)()):
            raise ValueError('verified archive directory changed before import')
        # One receipt check per package; do not rewalk the payload file set.
        receipt=safe_file(destination,'RECEIVED.json')
        if file_stamp(receipt)!=dict(cached[1]).get('RECEIVED.json'):
            raise ValueError('verified archive receipt changed before import')
        package['directory']=destination
        handed_off+=1
    result['archive_handoff_packages']=handed_off
    if handed_off:
        emit(f'[归档复用] 直接接入前一步已验证的 {handed_off} 个包，不再重复接收归档。')
    # Standalone/keep-remote callers may not have run the cleanup/archive phase.
    archive_state = dict(packages=0,records=0,current='准备归档')
    archive_timings = []
    total_records = sum(len(p['records']) for p in pending)
    def archive_detail(elapsed):
        return (f'已归档 {archive_state["packages"]}/{len(pending)} 个包，'
                f'{archive_state["records"]}/{total_records} 条；{archive_state["current"]}')
    with (Phase('接收至本机统一归档',detail=archive_detail) if pending else contextlib.nullcontext()) as archive_progress:
        for number,package in enumerate(pending,1):
            archive_state['current'] = f'正在接收第 {number} 包：{package["batch_id"]}'
            received = receive(Path(cache)/package['batch_id'],Path(archive_root),verification=verification)
            archive_timings.append(dict(batch_id=package['batch_id'],reused=received['reused'],
                                        timings=received.get('timings',{})))
            package['directory'] = Path(received['directory'])
            archive_state.update(packages=number,records=archive_state['records']+len(package['records']),current='当前包已归档')
            archive_progress.note(archive_detail(0))
    result['archive_performance'] = archive_timings
    historical=[p for p in packages if audits.reusable(p,scope,prior_ledger)]
    historical_ids={p['batch_id'] for p in historical}
    packages=[p for p in packages if p['batch_id'] not in historical_ids]
    result['history_reuse']=dict(packages=len(historical),records=sum(len(p['records']) for p in historical),
        current_packages=len(packages),current_records=sum(len(p['records']) for p in packages),
        scope='signed_previous_audit_and_matching_live_ledger_and_archive_state')
    emit(f'[增量入库] 复用历史核验 {len(historical)} 包，'
         f'{result["history_reuse"]["records"]} 条；本轮处理/核验 {len(packages)} 包，'
         f'{result["history_reuse"]["current_records"]} 条。')
    if not packages:
        result.update(state='up_to_date',production_database_committed=True,
            database=dict(inserted_attempts=0,inserted_evidence=0,reused_attempts=0,
                completed_packages=0,total_packages=0,skipped_packages=0,committed_records=0,commit_unit='bundle'),
            verification=dict(valid=True,scope='history_audit_reuse',records=0,
                local_paths_and_hashes_verified=0,queue_statuses={}))
        if report: atomic_json(report,result)
        return result
    observer = ImportProgress(packages,per_package=True)
    def checkpoint(value):
        result.update(value)
        result['production_database_committed'] = bool(historical) or value['database']['completed_packages']>0
        if report:
            atomic_json(report,result)
    with Phase('正式入库与事务提交',detail=observer.sample):
        imported = apply_by_package(connect,packages,progress=observer,checkpoint=checkpoint)
    result.update(state='committed',database=imported,production_database_committed=True)
    if report:
        atomic_json(report,result)
    emit(f'[数据库] 事务已提交，新增 {imported["inserted_attempts"]} 条，复用 {imported["reused_attempts"]} 条；开始核验。')
    validation_status={'text':'准备核验连接'}
    def validation_progress(stage,completed,total):
        validation_status['text']=f'{stage}：{completed}/{total} 条'
    try:
        result['state']='verifying'
        if report: atomic_json(report,result)
        with Phase('入库后状态与快照核验',detail=lambda elapsed:validation_status['text']):
            with connect(options='-c default_transaction_read_only=on -c statement_timeout=60000') as conn:
                conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ')
                audit_result = verify_import(conn,packages,archive_root,progress=validation_progress)
                if conn.execute("SELECT to_regclass('crawl.remote_assignment_items')").fetchone()[0]:
                    first = packages[0]['records'][0]
                    states = dict(conn.execute('SELECT state,count(*) FROM crawl.remote_assignment_items '
                        'WHERE node_id=%s AND assignment_id=%s GROUP BY state', (first['node_id'],first['assignment_id'])))
                    result['assignment_progress'] = {key:states.get(key,0) for key in ('reserved','imported','released')}
                audited_scope=database_scope(conn)
                audited_ledger=ledger_fingerprints(conn,packages) if audits.cache is not None and audited_scope is not None else {}
    except BaseException as exc:
        result.update(state='verification_failed',production_database_committed=True,
            verification_error=dict(error_type=type(exc).__name__,message=str(exc),
                stage=validation_status['text'],details=getattr(exc,'details',{})))
        if report: atomic_json(report,result)
        raise
    if audit_result.get('valid'):
        audits.record_success(packages,audited_scope,audited_ledger)
    audit_result['scope']='current_packages'
    result.update(state='verified',verification=audit_result)
    if report:
        atomic_json(report,result)
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--server',default='47.111.159.50')
    p.add_argument('--user',default='root')
    p.add_argument('--port',type=int,default=22)
    p.add_argument('--remote-root',default='/srv/collector')
    p.add_argument('--node-id',default='aliyun01')
    p.add_argument('--assignment-id',default='server1000_20261026')
    p.add_argument('--identity-file',type=Path)
    p.add_argument('--local-root',type=Path,default=ROOT/'downloads')
    p.add_argument('--archive-root',type=Path,default=ROOT.parent/'task2_page_collection/pages/remote')
    p.add_argument('--project-root',type=Path,default=ROOT.parent)
    p.add_argument('--max-bundles',type=int,default=0,help='maximum new downloads; 0 means all READY bundles')
    p.add_argument('--min-free-gb',type=float,default=2)
    p.add_argument('--keep-remote',action='store_true',help='keep server payloads; plan-only always keeps them')
    p.add_argument('--full-verify',action='store_true',help='ignore persistent validation records and fully verify bytes this run')
    p.add_argument('--batch-size',type=int,default=5,help='pipeline download and cleanup batch size')
    p.add_argument('--no-pipeline',action='store_true',help='process batches sequentially without background predownload')
    mode = p.add_mutually_exclusive_group()
    mode.add_argument('--download-only',action='store_true')
    mode.add_argument('--plan-only',action='store_true')
    args = p.parse_args()
    args.server = str(ipaddress.IPv4Address(args.server))
    if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_-]*',args.user) or not 1<=args.port<=65535:
        raise ValueError('invalid SSH user/port')
    for name in (args.node_id,args.assignment_id):
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,64}',name):
            raise ValueError('invalid node/assignment ID')
    if (not re.fullmatch(r'/[A-Za-z0-9_./-]+',args.remote_root) or '..' in PurePosixPath(args.remote_root).parts):
        raise ValueError('remote-root must be an absolute Linux path without spaces or ..')
    if args.max_bundles<0 or not 0<=args.min_free_gb<=10000 or not 1<=args.batch_size<=20:
        raise ValueError('invalid download limit/disk reserve')
    if args.identity_file and not args.identity_file.is_file():
        raise ValueError('identity file not found')
    local = args.local_root.resolve()/args.server/args.node_id/args.assignment_id
    report = local/'pull.latest.json'
    with single_writer(local):
        if (local/'CACHE_PRUNED.json').exists():
            raise RuntimeError('This completed task has had its original tar cache pruned; '
                'the database page archives are retained. The batch launcher skips this task. '
                'Do not pull it again or delete the retained task2_page_collection/pages/remote archive.')
        verification = BundleValidation(local/'validation-cache',force_full=args.full_verify)
        result = dict(server=args.server,node_id=args.node_id,assignment_id=args.assignment_id,
            started_at=dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).isoformat(),state='downloading',
            server_files_deleted=False,website_requests=0)
        atomic_json(report,result)
        database_report = local/'import.latest.json'
        database_report_before=None
        stage = 'database_connection_check' if not args.download_only else 'download'
        try:
            connect = None
            if not args.download_only:
                result['state'] = 'checking_database'
                atomic_json(report,result)
                sys.path.insert(0,str(args.project_root.resolve()/'task2_page_collection/scrapy/amazon_pages'))
                from amazon_pages.utils.stage2_db import connect as database_connect
                connect = RetryingConnect(database_connect)
                with Phase('下载前数据库连接检查'):
                    result['database_precheck'] = check_database(connect)
                if not args.plan_only:
                    stage = 'database_index_check'
                    with Phase('下载前入库查询索引检查'):
                        result['assignment_index'] = ensure_assignment_index(connect)
                emit('[数据库连接] 只读检查通过，开始查询和拉取服务器结果。')
                result['state'] = 'downloading'
                atomic_json(report,result)
            stage = 'download'
            download_options = dict(server=args.server,user=args.user,port=args.port,
                remote_directory=f'{args.remote_root.rstrip("/")}/{args.node_id}/{args.assignment_id}',
                node_id=args.node_id,assignment_id=args.assignment_id,cache=local/'bundles',
                identity_file=args.identity_file,max_bundles=args.max_bundles,min_free_gb=args.min_free_gb)
            if not args.keep_remote and not args.plan_only:
                from tools.pull_pipeline import run_pipeline
                stage = 'download_archive_pipeline'
                def pipeline_progress(value):
                    result.update(value)
                    atomic_json(report,result)
                index,cleanup = run_pipeline(options=download_options,archive_root=args.archive_root.resolve(),
                    receipt_path=local/'reclaim.receipts.json',verification=verification,
                    progress=pipeline_progress,batch_size=args.batch_size,enabled=not args.no_pipeline)
                result.update(cleanup=cleanup,server_files_deleted=cleanup['completed_bundles']>0)
            else:
                index = download(**download_options,verification=verification)
            result.update(remote_ready_bundles=len(index['bundles']),downloaded_bundles=len(index['transferred']),state='downloaded')
            atomic_json(report,result)
            if not args.download_only:
                stage = 'database_import'
                database_report_before=database_report.stat().st_mtime_ns if database_report.exists() else None
                imported = import_cached(local/'bundles',args.archive_root.resolve(),connect,
                    mode='plan' if args.plan_only else 'apply',report=database_report,verification=verification)
                result.update(imported)
            result['success'] = True
        except (Exception,KeyboardInterrupt) as exc:
            result.update(success=False,error=str(exc) or type(exc).__name__,
                state='interrupted' if isinstance(exc,KeyboardInterrupt) else 'failed',
                failed_stage=stage,database_report=str(database_report))
            if stage=='database_import' and database_report.exists():
                try:
                    if database_report.stat().st_mtime_ns!=database_report_before:
                        saved=json.loads(database_report.read_text('utf-8'))
                        if saved.get('state') in ('failed','interrupted','committed','verifying','verification_failed','verified') and 'database' in saved:
                            result.update(database=saved['database'],
                                production_database_committed=saved.get('production_database_committed',False) or saved['database'].get('completed_packages',0)>0)
                            if 'history_reuse' in saved:
                                result['history_reuse']=saved['history_reuse']
                        if saved.get('state')=='verification_failed':
                            result.update(state='verification_failed',failed_stage='post_import_verification',
                                production_database_committed=True,database=saved['database'],
                                verification_error=saved['verification_error'])
                except (OSError,ValueError,KeyError,TypeError):
                    pass
            raise
        finally:
            result['bundle_validation'] = dict(full_checks=verification.full_checks,cache_hits=verification.cache_hits,
                persistent_bundle_hits=verification.persistent_bundle_hits,persistent_archive_hits=verification.persistent_archive_hits,
                scope='persistent_with_file_state',force_full=args.full_verify,max_record_age_days=7,
                cache_errors=verification.records_cache.errors if verification.records_cache is not None else 0)
            result['finished_at'] = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).isoformat()
            atomic_json(report,result)
            print(json.dumps(result,ensure_ascii=True))
    print(f'Report: {report}')


if __name__=='__main__':
    try:
        main()
    except (ValueError,RuntimeError) as exc:
        print(f'ERROR: {exc}',file=sys.stderr)
        raise SystemExit(1)
