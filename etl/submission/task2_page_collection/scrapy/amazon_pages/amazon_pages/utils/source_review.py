"""Foreground single-worker source review; never starts the long-running collector."""
import argparse
from contextlib import redirect_stdout, redirect_stderr
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
import uuid

from amazon_pages.utils import windows_runtime as runtime


class ReviewFailure(Exception):
    pass


class Tee:
    def __init__(self, console, log):
        self.console, self.log = console, log

    def write(self, text):
        self.console.write(text)
        self.log.write(text)
        return len(text)

    def flush(self):
        self.console.flush()
        self.log.flush()


def prepare(path):
    """Prepare only the managed DB; reject an active collector before any probe."""
    config = runtime.load_config(path)
    runtime.validate_files(config)
    if runtime.task_api(config, path, 'Query', 'collector').get('state') in ('Running', 'Queued'):
        raise ReviewFailure('collector_already_running')
    runtime.private_environment(config)
    runtime.start_database(config, path)
    from psycopg.conninfo import conninfo_to_dict
    from types import SimpleNamespace
    from amazon_pages import settings
    from amazon_pages.utils.db import build_dsn
    from amazon_pages.utils.service_runtime import wait_database
    if int(conninfo_to_dict(build_dsn(vars(settings))).get('port', 5432)) != config.postgres_port:
        raise ReviewFailure('database_port_mismatch')
    wait_database(SimpleNamespace(database_wait_seconds=config.database_wait_seconds))
    from amazon_pages.utils.stage2_db import connect
    with connect(options='-c default_transaction_read_only=on -c statement_timeout=60000') as conn:
        running, fetching = conn.execute(
            "SELECT (SELECT count(*) FROM crawl.crawl_attempts WHERE outcome='running'),"
            "(SELECT count(*) FROM crawl.crawl_queue WHERE crawl_status='fetching')").fetchone()
    if running or fetching:
        raise ReviewFailure('unfinished_acquisition_requires_review')
    return runtime.local_path(config.capture_config)


def successful(report, code):
    """Batch completion alone also accepts 404/mismatch: require real product success."""
    rows = report.get('attempt_summary', [])
    return (code == 0 and report.get('stop_reason') == 'selected_products_completed'
            and not report.get('error_type') and not report.get('cleanup_error_type')
            and report.get('database_summary_available') is True
            and report.get('selected_products') == 1
            and report.get('outcome_counts') == {'success': 1}
            and len(rows) == 1 and rows[0].get('outcome') == 'success'
            and rows[0].get('http_status') == 200 and rows[0].get('dispatched') is True
            and any(e.get('product_id') == rows[0].get('asin') and e.get('attempt_id') == rows[0].get('attempt_id')
                    and e.get('http_status') == 200 and e.get('storage_path') and e.get('content_sha256')
                    for e in report.get('evidence', [])))


def review(config_path, folder, wait_seconds=300, budget=900, reserve_gb=10):
    # Import after private_environment in prepare() so no default production env leaks in.
    from amazon_pages import settings
    from amazon_pages.utils import parallel_batch
    from amazon_pages.utils.live_capture import atomic_json, atomic_bytes
    live = Path(settings.HW1_PILOT_DIR)
    if any((live / name).exists() for name in ('single_live.lock', 'small_batch.lock')):
        raise ReviewFailure('collector_lock_exists_do_not_delete')
    pause = live / 'source_pause.json'
    if not pause.is_file():
        raise ReviewFailure('no_source_pause_to_review')
    original = pause.read_bytes()
    previous = json.loads(original)
    if previous.get('origin') != 'www.amazon.com':
        raise ReviewFailure('unexpected_source_origin')
    digest = hashlib.sha256(original).hexdigest()
    atomic_bytes(folder / 'previous_source_pause.json', original)
    atomic_json(folder / 'review_request.json', {'pause_sha256': digest,
        'authorization': 'operator launched source review; one fresh target, one visible worker',
        'previous_reason': previous.get('reason'), 'automatic_bulk_resume': False})
    config = parallel_batch.load_config(config_path, {'workers': 1, 'limit': 1, 'chunk_size': 1,
        'global_interval': 2.0, 'budget': budget, 'headless': False, 'manual_wait_seconds': wait_seconds,
        'continue_automatic_click': True, 'reviewed_pause_sha256': digest,
        'asins_file': '', 'stop_file': '', 'observation_seconds': 0, 'min_free_gb': reserve_gb})
    print('[复核] 已归档当前暂停记录；仅启动一个可见浏览器、采集一个新目标。', flush=True)
    print(f'[操作] 先自动处理Continue按钮；仍有可识别验证入口时等待{wait_seconds}秒，请操作采集器窗口，不要登录。', flush=True)
    report = {}
    code = parallel_batch.run(config, report_out=report)
    current_bytes = pause.read_bytes() if pause.exists() else None
    current = json.loads(current_bytes) if current_bytes is not None else {}
    owned_normal = (current.get('reason') == 'bounded_parallel_batch_finished_requires_review'
                    and current.get('batch_id') == report.get('batch_id') and bool(report.get('batch_id')))
    passed = successful(report, code) and owned_normal
    if not passed and (owned_normal or current_bytes is None):
        # A mismatch/404 must not silently turn a previous website hold into bulk eligibility.
        held = {**previous, 'reason': 'source_review_not_successful',
            'previous_reason': previous.get('reason'), 'review_batch_id': report.get('batch_id'),
            'review_outcome_counts': report.get('outcome_counts'),
            'reviewed_at': datetime.now(timezone.utc).isoformat()}
        # Recheck bytes before touching the marker. Never overwrite a new restriction.
        if (pause.read_bytes() if pause.exists() else None) != current_bytes:
            raise ReviewFailure('pause_changed_during_review_finish')
        atomic_json(pause, held)
    result = {'state': 'verified' if passed else 'not_verified', 'can_start_bulk': passed,
        'automatic_bulk_resume': False, 'batch_id': report.get('batch_id'),
        'outcome_counts': report.get('outcome_counts'), 'stop_reason': report.get('stop_reason'),
        'report': str(parallel_batch.ROOT / 'output/stage18' / report['batch_id'] / 'report.json') if report.get('batch_id') else None,
        'review_directory': str(folder)}
    atomic_json(folder / 'result.json', result)
    atomic_json(runtime.ROOT / 'output/source_review/latest.json', result)
    print('[结果] ' + ('单页商品采集成功；可手动运行启动采集.cmd。' if passed else
        '未证明目标商品采集成功；保持来源暂停，请查看result.json及批次报告。'), flush=True)
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return 0 if passed else 2


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runtime', type=Path, default=runtime.ROOT / 'deploy/windows/runtime.local.json')
    parser.add_argument('--wait-seconds', type=int, choices=range(1, 301), metavar='1..300', default=300)
    parser.add_argument('--budget', type=int, choices=range(60, 1801), metavar='60..1800', default=900)
    parser.add_argument('--reserve-gb', type=float, default=10)
    args = parser.parse_args(argv)
    if not 1 <= args.reserve_gb <= 10000 or args.budget < args.wait_seconds + 60:
        parser.error('budget must allow wait-seconds + 60; reserve-gb must be 1..10000')
    folder = runtime.ROOT / 'output/source_review' / (datetime.now().strftime('%Y%m%d_%H%M%S_') + uuid.uuid4().hex[:8])
    folder.mkdir(parents=True)
    with (folder / 'console.log').open('w', encoding='utf-8', buffering=1) as log:
        with redirect_stdout(Tee(sys.stdout, log)), redirect_stderr(Tee(sys.stderr, log)):
            try:
                if sys.platform != 'win32':
                    raise ReviewFailure('windows_host_required')
                print('[准备] 此脚本前台运行，复核期间请保留终端。关闭它可能中断本次复核。', flush=True)
                with runtime.controller_lock(runtime.ROOT / 'output/windows_runtime/controller.lock'):
                    capture_config = prepare(args.runtime.resolve())
                    with runtime.keep_awake():
                        return review(capture_config, folder, args.wait_seconds, args.budget, args.reserve_gb)
            except (Exception, KeyboardInterrupt) as exc:
                safe = str(exc) if isinstance(exc, ReviewFailure) else runtime.failure_code(exc)
                result = {'state': 'failed', 'can_start_bulk': False, 'failed': safe,
                          'error_type': type(exc).__name__, 'review_directory': str(folder)}
                runtime.atomic(folder / 'result.json', result)
                runtime.atomic(runtime.ROOT / 'output/source_review/latest.json', result)
                print(json.dumps(result, ensure_ascii=False), flush=True)
                return 1


if __name__ == '__main__':
    raise SystemExit(main())
