"""Linux service orchestration with isolated fakes; no website or production DB."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import psycopg
from amazon_pages.utils import service_runtime as runtime


class Connection:
    def __init__(self, missing=False):
        self.missing = missing
        self.queries = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def execute(self, statement, parameters=None):
        self.queries.append((statement, parameters))
        return SimpleNamespace(fetchone=lambda: (None if self.missing and parameters else 1,))


class RuntimeTests(unittest.TestCase):
    def test_validated_template_and_rejects_secrets_unknown_keys(self):
        config = runtime.load_runtime(runtime.ROOT / 'deploy/linux/runtime.example.json')
        self.assertEqual((config.run_user, config.hours, config.max_products), ('hw1', 10, 10000))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'runtime.json'
            path.write_text('{"password":"SECRET"}')
            with self.assertRaises(runtime.RuntimeFailure):
                runtime.load_runtime(path)

    def test_rejects_unsafe_paths_units_users_and_numeric_options(self):
        for options in ({'task2_dir': '/tmp/a\nExecStart=/evil'}, {'task2_dir': '/tmp/../etc'},
                        {'task2_dir': '/srv/hw1 task2'}, {'run_user': 'root'}, {'run_user': 'x\nUser=root'},
                        {'task2_dir': '/var/tmp/test'}, {'task2_dir': '/tmp/test'},
                        {'database_unit': '-bad.service'}, {'database_unit': 'postgresql.service'},
                        {'collector_unit': 'ssh.service'}, {'collector_unit': 'bad'},
                        {'collector_config': '../secret.json'}, {'collector_config': '/tmp/a.json'},
                        {'hours': 25}, {'hours': float('nan')}, {'max_products': True},
                        {'database_wait_seconds': 0}, {'reserve_gb': -1}):
            with self.subTest(options=options), self.assertRaises(runtime.RuntimeFailure):
                runtime.Runtime(**options).validate()

    def test_unit_uses_pid1_database_dependency_non_root_user_and_no_restart(self):
        text = runtime.unit_text(runtime.Runtime(), '/srv/hw1/task2_page_collection/deploy/linux/runtime.local.json')
        for value in ('Requires=postgresql@17-main.service', 'BindsTo=postgresql@17-main.service',
                      'After=network-online.target postgresql@17-main.service', 'User=hw1',
                      'ExecStartPre=', 'service_runtime preflight', 'service_runtime run',
                      'Restart=no', 'KillMode=mixed', 'TimeoutStopSec=300'):
            self.assertIn(value, text)
        self.assertNotIn('pg_ctl start', text)
        self.assertNotIn('HW1_DB_PASSWORD', text)
        with self.assertRaises(runtime.RuntimeFailure):
            runtime.unit_text(runtime.Runtime(), '/tmp/config%N.json')

    def test_database_readiness_retries_transient_connect_failure_then_checks_relations(self):
        conn = Connection()
        with patch.object(runtime, 'build_dsn', return_value='postgresql://test:PRIVATE@127.0.0.1/test'), \
             patch.object(runtime.psycopg, 'connect', side_effect=[psycopg.OperationalError('PRIVATE'), conn]) as connect, \
             patch.object(runtime.time, 'sleep'):
            result = runtime.wait_database(runtime.Runtime())
        self.assertEqual(connect.call_count, 2)
        self.assertEqual(result['schema'], 'required_relations_present')
        self.assertEqual(sum(query.startswith('SELECT to_regclass') for query, _ in conn.queries), 5)
        self.assertTrue(all(query.startswith('SELECT ') for query, _ in conn.queries))
        self.assertIn('default_transaction_read_only=on', connect.call_args.kwargs['options'])

    def test_database_readiness_is_bounded(self):
        with patch.object(runtime, 'build_dsn', return_value='postgresql://test@127.0.0.1/test'), \
             patch.object(runtime.psycopg, 'connect', side_effect=psycopg.OperationalError('PRIVATE')), \
             patch.object(runtime.time, 'monotonic', side_effect=[0, 10]):
            with self.assertRaisesRegex(runtime.RuntimeFailure, 'database_readiness_timeout'):
                runtime.wait_database(runtime.Runtime(database_wait_seconds=5))

    def test_auth_failure_is_not_retried_and_secret_never_printed(self):
        with patch.object(runtime, 'build_dsn', return_value='postgresql://test@127.0.0.1/test'), \
             patch.object(runtime.psycopg, 'connect', side_effect=psycopg.errors.InvalidPassword('PRIVATE')) as connect:
            with self.assertRaisesRegex(runtime.RuntimeFailure, 'authentication'):
                runtime.wait_database(runtime.Runtime())
            connect.assert_called_once()

    def test_missing_schema_is_not_created_or_ignored(self):
        with patch.object(runtime, 'build_dsn', return_value='postgresql://test@127.0.0.1/test'), \
             patch.object(runtime.psycopg, 'connect', return_value=Connection(missing=True)):
            with self.assertRaisesRegex(runtime.RuntimeFailure, 'schema_not_deployed'):
                runtime.wait_database(runtime.Runtime())

    def test_readable_but_not_writable_database_fails_before_collection(self):
        conn = Connection()
        original = conn.execute
        conn.execute = lambda query, parameters=None: (SimpleNamespace(fetchone=lambda: (False,))
            if query.startswith('SELECT has_table_privilege') else original(query, parameters))
        with patch.object(runtime, 'build_dsn', return_value='postgresql://test@127.0.0.1/test'), \
             patch.object(runtime.psycopg, 'connect', return_value=conn):
            with self.assertRaisesRegex(runtime.RuntimeFailure, 'database_permissions_insufficient'):
                runtime.wait_database(runtime.Runtime())

    def test_remote_database_is_rejected_before_local_service_assumptions(self):
        with patch.object(runtime, 'build_dsn', return_value='postgresql://test@remote.example/test'), \
             patch.object(runtime.psycopg, 'connect') as connect:
            with self.assertRaisesRegex(runtime.RuntimeFailure, 'local_database'):
                runtime.wait_database(runtime.Runtime())
            connect.assert_not_called()

    def test_start_orders_database_before_collector_and_no_pg_child(self):
        calls = []
        def command(args, **kwargs):
            calls.append(args)
            return 'inactive' if args[1] == 'show' else ''
        with patch.object(runtime, 'assert_host'), patch.object(runtime, 'installed_unit'), \
             patch.object(runtime, 'command', side_effect=command):
            runtime.start(runtime.Runtime(), Path('/srv/hw1/task2_page_collection/deploy/linux/runtime.local.json'))
        self.assertEqual(calls[1], ['systemctl', 'start', 'postgresql@17-main.service'])
        self.assertEqual(calls[2], ['systemctl', 'start', 'hw1-task2.service'])
        self.assertEqual(len(calls), 3)

    def test_failed_database_start_never_starts_collector(self):
        with patch.object(runtime, 'assert_host'), patch.object(runtime, 'installed_unit'), \
             patch.object(runtime, 'command', side_effect=['inactive', runtime.RuntimeFailure('db_failed')]) as command:
            with self.assertRaises(runtime.RuntimeFailure):
                runtime.start(runtime.Runtime(), Path('/srv/hw1/task2_page_collection/deploy/linux/runtime.local.json'))
            self.assertEqual(command.call_count, 2)

    def test_duplicate_start_does_not_multiply_browsers(self):
        with patch.object(runtime, 'assert_host'), patch.object(runtime, 'installed_unit'), \
             patch.object(runtime, 'command', return_value='active') as command:
            with self.assertRaisesRegex(runtime.RuntimeFailure, 'already_running'):
                runtime.start(runtime.Runtime(), Path('/srv/hw1/task2_page_collection/deploy/linux/runtime.local.json'))
            command.assert_called_once()

    def test_check_starts_only_database_and_checks_as_service_user(self):
        with patch.object(runtime, 'assert_host'), patch.object(runtime, 'installed_unit'), \
             patch.object(runtime, 'command', side_effect=['inactive', '', '']) as command:
            result = runtime.start(runtime.Runtime(), Path('/srv/hw1/task2_page_collection/deploy/linux/runtime.local.json'), check_only=True)
            self.assertFalse(result['collector_started'])
            self.assertEqual(command.call_args.args[0][:4], ['runuser', '-u', 'hw1', '--'])
            self.assertIn('preflight', command.call_args.args[0])

    def test_system_command_failure_does_not_echo_secret_stderr(self):
        with patch.object(runtime.subprocess, 'run', return_value=SimpleNamespace(returncode=1, stderr='PRIVATE', stdout='PRIVATE')):
            with self.assertRaises(runtime.RuntimeFailure) as caught:
                runtime.command(['fixture'])
            self.assertNotIn('PRIVATE', str(caught.exception))

    def test_main_error_redaction(self):
        output = StringIO()
        with patch.object(runtime, 'load_runtime', side_effect=psycopg.OperationalError('PRIVATE_DSN')), redirect_stdout(output):
            code = runtime.main(['check'])
        self.assertEqual(code, 1)
        self.assertNotIn('PRIVATE_DSN', output.getvalue())
        self.assertEqual(json.loads(output.getvalue())['error_type'], 'OperationalError')


if __name__ == '__main__':
    unittest.main()
