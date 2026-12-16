"""Ubuntu/Debian service control. Never starts postgres as a child of the collector."""
import argparse
from dataclasses import dataclass
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import time

import psycopg
from psycopg.conninfo import conninfo_to_dict

from amazon_pages import settings
from amazon_pages.utils.db import build_dsn
from amazon_pages.utils import overnight
from amazon_pages.utils.stage2_db import ROOT


MARKER = '# Managed by hw1 task2 service_runtime v1'


class RuntimeFailure(Exception):
    def __init__(self, code, error_type=None):
        self.code = code
        self.error_type = error_type
        super().__init__(code)


@dataclass
class Runtime:
    task2_dir: str = '/srv/hw1/task2'
    run_user: str = 'hw1'
    database_unit: str = 'postgresql@17-main.service'
    collector_unit: str = 'hw1-task2.service'
    collector_config: str = 'scrapy/config/parallel.overnight.linux.json'
    hours: float = 10
    max_products: int = 10000
    reserve_gb: float = 10
    database_wait_seconds: int = 90

    def validate(self):
        if not isinstance(self.task2_dir, str) or not re.fullmatch(r'/[A-Za-z0-9_./-]+', self.task2_dir):
            raise RuntimeFailure('task2_dir_requires_absolute_ascii_linux_path')
        if '..' in PurePosixPath(self.task2_dir).parts or str(PurePosixPath(self.task2_dir)) != self.task2_dir:
            raise RuntimeFailure('task2_dir_requires_normalized_path')
        if self.task2_dir in ('/tmp', '/var/tmp') or self.task2_dir.startswith(('/tmp/', '/var/tmp/')):
            raise RuntimeFailure('project_must_not_be_inside_systemd_private_tmp')
        if not isinstance(self.run_user, str) or not re.fullmatch(r'[a-z_][a-z0-9_-]{0,31}', self.run_user) or self.run_user == 'root':
            raise RuntimeFailure('dedicated_non_root_user_required')
        for key in ('database_unit', 'collector_unit'):
            value = getattr(self, key)
            if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.@:-]*\.service', value):
                raise RuntimeFailure('invalid_service_unit_name')
        if not self.collector_unit.startswith('hw1-') or self.collector_unit == self.database_unit:
            raise RuntimeFailure('collector_requires_distinct_hw1_unit')
        if self.database_unit == 'postgresql.service':
            raise RuntimeFailure('use_concrete_postgresql_cluster_unit_not_meta_unit')
        if not isinstance(self.collector_config, str) or not re.fullmatch(r'[A-Za-z0-9_./-]+\.json', self.collector_config):
            raise RuntimeFailure('invalid_collector_config_path')
        if PurePosixPath(self.collector_config).is_absolute() or '..' in PurePosixPath(self.collector_config).parts:
            raise RuntimeFailure('collector_config_must_stay_inside_task2')
        for key in ('hours', 'reserve_gb'):
            value = getattr(self, key)
            if type(value) not in (int, float) or not math.isfinite(value):
                raise RuntimeFailure('invalid_runtime_number')
        if not 1 / 60 <= self.hours <= 24 or not 1 <= self.reserve_gb <= 10000:
            raise RuntimeFailure('invalid_hours_or_disk_reserve')
        if type(self.max_products) is not int or not 1 <= self.max_products <= 253059:
            raise RuntimeFailure('invalid_max_products')
        if type(self.database_wait_seconds) is not int or not 5 <= self.database_wait_seconds <= 300:
            raise RuntimeFailure('invalid_database_wait_seconds')
        return self

    @property
    def root(self):
        return PurePosixPath(self.task2_dir)

    @property
    def python(self):
        return str(self.root / 'scrapy/.venv/bin/python')

    def collector(self):
        return overnight.build_config(Path(self.task2_dir) / self.collector_config,
                                      self.hours, None, self.max_products, self.reserve_gb)


def load_runtime(path):
    values = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    if not isinstance(values, dict) or set(values) - set(Runtime.__dataclass_fields__):
        raise RuntimeFailure('unknown_runtime_keys_no_credentials_allowed')
    return Runtime(**values).validate()


def unit_text(config, runtime_path):
    # Values used in units are validated before rendering, including the config path.
    config.validate()
    path = str(PurePosixPath(runtime_path))
    if not re.fullmatch(r'/[A-Za-z0-9_./-]+', path) or '..' in PurePosixPath(path).parts:
        raise RuntimeFailure('runtime_path_requires_absolute_ascii_linux_path')
    return f'''{MARKER}
# Runtime: {path}
[Unit]
Description=HW1 Task2 collector with PostgreSQL readiness checks
Wants=network-online.target
Requires={config.database_unit}
BindsTo={config.database_unit}
After=network-online.target {config.database_unit}

[Service]
Type=exec
User={config.run_user}
WorkingDirectory={config.root / 'scrapy/amazon_pages'}
Environment=PYTHONPATH={config.root / 'scrapy/amazon_pages'}
Environment=PYTHONUNBUFFERED=1
Environment=PYTHONIOENCODING=utf-8
Environment=TMPDIR={config.root / 'output/runtime_tmp'}
UMask=0077
PrivateTmp=true
ExecStartPre={config.python} -m amazon_pages.utils.service_runtime preflight --runtime {path}
ExecStart={config.python} -u -m amazon_pages.utils.service_runtime run --runtime {path}
Restart=no
KillMode=mixed
TimeoutStartSec={max(180, config.database_wait_seconds + 90)}
TimeoutStopSec=300
StandardOutput=journal
StandardError=journal
'''


def command(arguments, timeout=30):
    try:
        result = subprocess.run(arguments, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeFailure('system_command_unavailable_or_timed_out', type(exc).__name__) from None
    if result.returncode:
        # Do not echo command stderr: it may contain connection details or private paths.
        raise RuntimeFailure('system_command_failed')
    return result.stdout.strip()


def assert_host(config, root=False):
    if sys.platform != 'linux':
        raise RuntimeFailure('linux_systemd_host_required')
    if Path(config.task2_dir).resolve() != ROOT.resolve():
        raise RuntimeFailure('runtime_points_to_different_project_copy')
    if root and os.geteuid() != 0:
        raise RuntimeFailure('run_control_entry_with_sudo')


def wait_database(config):
    dsn = build_dsn(vars(settings))
    info = conninfo_to_dict(dsn)
    if not info.get('user') or not info.get('dbname'):
        raise RuntimeFailure('database_private_configuration_missing')
    # This entry manages a local DB service. It must not start a local cluster for a remote DSN.
    host = info.get('host', 'localhost')
    if host not in ('localhost', '127.0.0.1', '::1') and not (host.startswith('/') and ',' not in host):
        raise RuntimeFailure('local_database_service_requires_local_database_host')
    deadline = time.monotonic() + config.database_wait_seconds
    last_type = None
    while True:
        try:
            with psycopg.connect(dsn, connect_timeout=3,
                    options='-c default_transaction_read_only=on -c statement_timeout=5000') as conn:
                conn.execute('SELECT 1').fetchone()
                required = ('crawl.crawl_queue', 'crawl.crawl_attempts', 'crawl.page_evidence',
                            'crawl.page_fields', 'crawl.page_acquisition_current')
                if not all(conn.execute('SELECT to_regclass(%s)', (name,)).fetchone()[0] for name in required):
                    raise RuntimeFailure('database_schema_not_deployed_restore_existing_crawl_first')
                privileges = {'crawl.crawl_queue': ('SELECT', 'UPDATE'),
                    'crawl.crawl_attempts': ('SELECT', 'INSERT', 'UPDATE'),
                    'crawl.page_evidence': ('SELECT', 'INSERT'), 'crawl.page_fields': ('SELECT',),
                    'crawl.page_acquisition_current': ('SELECT',)}
                for relation, operations in privileges.items():
                    for operation in operations:
                        if not conn.execute('SELECT has_table_privilege(current_user,%s,%s)', (relation, operation)).fetchone()[0]:
                            raise RuntimeFailure('database_permissions_insufficient')
                for relation, column in (('crawl.crawl_attempts', 'attempt_id'), ('crawl.page_evidence', 'evidence_id')):
                    sequence = conn.execute('SELECT pg_get_serial_sequence(%s,%s)', (relation, column)).fetchone()[0]
                    if sequence and not conn.execute('SELECT has_sequence_privilege(current_user,%s,%s)', (sequence, 'USAGE')).fetchone()[0]:
                        raise RuntimeFailure('database_sequence_permissions_insufficient')
            return {'database': 'application_connection_ready', 'schema': 'required_relations_present',
                    'permissions': 'collection_tables_and_sequences_ready'}
        except psycopg.errors.InsufficientPrivilege as exc:
            raise RuntimeFailure('database_permissions_insufficient', type(exc).__name__) from None
        except psycopg.OperationalError as exc:
            last_type = type(exc).__name__
            if (exc.sqlstate or '').startswith(('28', '3D')):
                raise RuntimeFailure('database_authentication_or_database_name_invalid', last_type) from None
        if time.monotonic() >= deadline:
            raise RuntimeFailure('database_readiness_timeout', last_type)
        time.sleep(min(1, max(0, deadline - time.monotonic())))


def application_preflight(config):
    config.validate()
    ready = wait_database(config)
    capture, _ = config.collector()
    if not capture.headless:
        raise RuntimeFailure('system_service_requires_headless_browser')
    for key in ('chrome_binary', 'chromedriver'):
        value = getattr(capture, key)
        if not value or not Path(value).is_file() or not os.access(value, os.X_OK):
            raise RuntimeFailure('explicit_executable_' + key + '_required')
    for value in (ROOT / 'output', ROOT / 'output/runtime_tmp'):
        if not value.is_dir() or not os.access(value, os.W_OK):
            raise RuntimeFailure('output_directory_not_writable_by_service_user')
    return {**ready, **overnight.preflight(capture)}


def installed_unit(config, runtime_path):
    unit = Path('/etc/systemd/system') / config.collector_unit
    if not unit.exists() or unit.read_text(encoding='utf-8') != unit_text(config, runtime_path):
        raise RuntimeFailure('runtime_service_not_installed_or_definition_changed_run_install')
    return unit


def install(config, runtime_path):
    assert_host(config, root=True)
    # Do not create databases, reset tables, edit credentials or replace an unrelated unit.
    if command(['systemctl', 'show', config.database_unit, '--property=LoadState', '--value']) != 'loaded':
        raise RuntimeFailure('database_service_not_installed')
    command(['id', '-u', config.run_user])
    for file in (config.python, str(config.root / config.collector_config),
                 str(config.root / 'scrapy/.env'), str(runtime_path)):
        command(['runuser', '-u', config.run_user, '--', 'test', '-r', file])
    command(['runuser', '-u', config.run_user, '--', 'mkdir', '-p',
             str(config.root / 'output/runtime_tmp'), str(config.root / 'output/overnight')])
    unit = Path('/etc/systemd/system') / config.collector_unit
    if unit.exists():
        existing = unit.read_text(encoding='utf-8')
        if not existing.startswith(MARKER + '\n') or f'# Runtime: {runtime_path}\n' not in existing:
            raise RuntimeFailure('refuse_overwrite_unrelated_service_definition')
    active = command(['systemctl', 'show', config.collector_unit, '--property=ActiveState', '--value'])
    if active not in ('inactive', 'failed', ''):
        raise RuntimeFailure('collector_must_be_stopped_before_install')
    unit.write_text(unit_text(config, runtime_path), encoding='utf-8')
    unit.chmod(0o644)
    command(['systemctl', 'daemon-reload'])
    return {'installed': config.collector_unit, 'database_unit': config.database_unit,
            'collector_started': False, 'database_started': False}


def start(config, runtime_path, check_only=False):
    assert_host(config, root=True)
    installed_unit(config, runtime_path)
    state = command(['systemctl', 'show', config.collector_unit, '--property=ActiveState', '--value'])
    if state in ('active', 'activating', 'deactivating', 'reloading'):
        raise RuntimeFailure('collector_already_running_or_changing_state')
    # PostgreSQL is launched by PID 1, not by this shell or by Codex.
    command(['systemctl', 'start', config.database_unit], timeout=config.database_wait_seconds + 30)
    if check_only:
        command(['runuser', '-u', config.run_user, '--', 'env',
            'PYTHONPATH=' + str(config.root / 'scrapy/amazon_pages'),
            'TMPDIR=' + str(config.root / 'output/runtime_tmp'), config.python,
            '-m', 'amazon_pages.utils.service_runtime', 'preflight', '--runtime', str(runtime_path)],
            timeout=config.database_wait_seconds + 90)
        return {'preflight': 'passed_as_service_user', 'database_started': True,
                'collector_started': False, 'website_requests': 0}
    # ExecStartPre performs readiness and queue checks as the service user.
    command(['systemctl', 'start', config.collector_unit], timeout=config.database_wait_seconds + 100)
    return {'started': config.collector_unit, 'database_unit': config.database_unit,
            'journal': 'journalctl -u ' + config.collector_unit + ' -f',
            'note': 'service_started; inspect journal/status for actual acquisition progress'}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('install', 'start', 'check', 'status', 'stop', 'preflight', 'run', 'render'))
    parser.add_argument('--runtime', type=Path, default=ROOT / 'deploy/linux/runtime.local.json')
    args = parser.parse_args(argv)
    try:
        config = load_runtime(args.runtime)
        runtime_path = args.runtime.resolve()
        if args.action == 'render':
            print(unit_text(config, runtime_path), end='')
            return 0
        if args.action == 'install':
            result = install(config, runtime_path)
        elif args.action in ('start', 'check'):
            result = start(config, runtime_path, check_only=args.action == 'check')
        elif args.action == 'status':
            assert_host(config)
            result = {unit: command(['systemctl', 'show', unit, '--property=LoadState,ActiveState,SubState,MainPID,ExecMainStatus'])
                      for unit in (config.database_unit, config.collector_unit)}
        elif args.action == 'stop':
            assert_host(config, root=True)
            installed_unit(config, runtime_path)
            command(['systemctl', 'stop', config.collector_unit], timeout=310)
            result = {'stopped': config.collector_unit, 'database_left_running': True}
        else:
            assert_host(config)
            import pwd
            if os.geteuid() == 0 or pwd.getpwuid(os.geteuid()).pw_name != config.run_user:
                raise RuntimeFailure('application_must_run_as_configured_non_root_user')
            if args.action == 'preflight':
                result = application_preflight(config)
            else:
                # Reuse the existing run, target selection, evidence and DB path once.
                capture, planned_end = config.collector()
                return overnight.execute(capture, planned_end)
        print(json.dumps(result, ensure_ascii=False), flush=True)
        return 0
    except Exception as exc:
        result = {'failed': exc.code if isinstance(exc, RuntimeFailure) else 'runtime_operation_failed',
                  'error_type': type(exc).__name__}
        if isinstance(exc, RuntimeFailure) and exc.error_type:
            result['cause_type'] = exc.error_type
        # Never print raw driver/DB exception messages or private configuration.
        print(json.dumps(result), flush=True)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
