"""One download batch ahead of verified local archiving; bounded, resumable IO."""
import copy
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from collector.reclaim import PROTOCOL
from tools.bundle_validation import BundleValidation
from tools.pull_progress import emit


def run_pipeline(*,options,archive_root,receipt_path,verification,progress=None,batch_size=5,enabled=True,
                 download_fn=None,acknowledge_fn=None,reclaim_fn=None):
    from tools.pull_results import download,acknowledge_local,reclaim_remote,known_bundles
    download_fn=download_fn or download
    acknowledge_fn=acknowledge_fn or acknowledge_local
    reclaim_fn=reclaim_fn or reclaim_remote
    if batch_size<1:
        raise ValueError('pipeline batch size must be positive')
    options=dict(options)
    limit=options.pop('max_bundles',0)
    cache=Path(options['cache']).resolve()
    cache.mkdir(parents=True,exist_ok=True)
    emit(f'[流水线] 已启用：每批最多 {batch_size} 包；预下载下一批、归档当前批，小批确认清理。' if enabled else
         f'[顺序处理] 已启用：每批最多 {batch_size} 包，依次下载、归档、确认清理，不并发预下载。')
    transfer_verification=BundleValidation(
        verification.records_cache.directory if verification.records_cache is not None else None,
        force_full=verification.force_full)
    known=known_bundles(cache,transfer_verification)
    def fetch(names=None):
        return download_fn(**options,max_bundles=min(batch_size,limit) if names is None and limit else batch_size,
                           known=dict(known),batches=names,verification=transfer_verification)
    first=fetch()
    if first.get('reclaim_protocol')!=PROTOCOL:
        raise ValueError('server cleanup update is not installed; downloaded files retained; use --keep-remote')
    entries={e['batch_id']:e for e in first['bundles']}
    transferred=list(first['transferred'])
    for name in transferred:
        known[name]=entries[name]['sha256']
    remaining=[e['batch_id'] for e in first['bundles'] if e['batch_id'] not in known]
    if limit:
        remaining=remaining[:max(0,limit-len(transferred))]
    ready=[e for e in first['bundles'] if e['batch_id'] in known]
    history=[]
    statuses={e['batch_id']:dict(batch_id=e['batch_id'],state='reclaimed',freed_bytes=e.get('server_freed_bytes',0))
              for e in first['bundles'] if e.get('server_reclaimed',False)}
    cleanup=dict(completed_bundles=len(statuses),queued_bundles=0,
                 acknowledged_freed_bytes=sum(v['freed_bytes'] for v in statuses.values()))
    def notify():
        if progress:
            progress(dict(remote_ready_bundles=len(first['bundles']),downloaded_bundles=len(transferred),
                          state='archiving',archived_packages=len(history),cleanup=dict(cleanup),
                          server_files_deleted=cleanup['completed_bundles']>0,
                          pipeline=dict(enabled=enabled,batch_size=batch_size,download_batches_ahead=int(enabled))))
    def confirm(request):
        refresh=[batch for batch,value in statuses.items() if value['state']!='reclaimed']
        request=dict(request,status_batches=refresh)
        report=reclaim_fn(server=options['server'],user=options['user'],port=options['port'],
            remote_directory=options['remote_directory'],identity_file=options.get('identity_file'),request=request)
        for detail in report.get('bundles',[]):
            statuses[detail['batch_id']]=detail
        cleanup.update(completed_bundles=sum(v['state']=='reclaimed' for v in statuses.values()),
            queued_bundles=sum(v['state']!='reclaimed' for v in statuses.values()),
            acknowledged_freed_bytes=sum(v.get('freed_bytes',0) for v in statuses.values()))
        if 'server_free_bytes' in report:
            cleanup['server_free_bytes']=report['server_free_bytes']
        notify()  # Persist acknowledged progress even if a later download fails.
    notify()
    try:
        with ThreadPoolExecutor(max_workers=1,thread_name_prefix='bundle-download') as pool:
            while True:
                next_names=remaining[:batch_size]
                remaining=remaining[batch_size:]
                future=pool.submit(fetch,next_names) if next_names and enabled else None
                # Only completed, source-verified folders cross the thread boundary.
                # The downloader never touches these folders again in this run.
                for entry in ready:
                    folder=cache/entry['batch_id']
                    if folder in transfer_verification.bundles:
                        verification.bundles[folder]=copy.deepcopy(transfer_verification.bundles[folder])
                acknowledge_fn(cache,Path(archive_root),dict(first,bundles=ready),Path(receipt_path),
                    options.get('min_free_gb',2),verification=verification,on_batch=confirm,
                    batch_size=batch_size,history=history)
                notify()
                if not next_names:
                    break
                fetched=future.result() if future is not None else fetch(next_names)
                if set(fetched['transferred'])!=set(next_names):
                    raise ValueError('pipeline download did not match its fixed snapshot; retry the same task')
                # Do not chase newly collected bundles forever: one run drains
                # precisely the first server snapshot, subject to --max-bundles.
                for name in fetched['transferred']:
                    known[name]=entries[name]['sha256']
                transferred.extend(fetched['transferred'])
                ready=[entries[name] for name in fetched['transferred']]
        # Earlier queued confirmations may have completed while the remaining
        # batches were archived. Refresh them without sending new authorizations.
        if any(value['state']!='reclaimed' for value in statuses.values()):
            confirm(dict(protocol=PROTOCOL,node_id=options['node_id'],
                         assignment_id=options['assignment_id'],receipts=[]))
    finally:
        verification.full_checks+=transfer_verification.full_checks
        verification.cache_hits+=transfer_verification.cache_hits
        verification.persistent_bundle_hits+=transfer_verification.persistent_bundle_hits
    return dict(first,transferred=transferred),cleanup
