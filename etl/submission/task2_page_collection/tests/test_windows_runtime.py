"""Task ownership, private environment selection and Windows run control fakes."""
from io import StringIO
from contextlib import nullcontext
import json
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from amazon_pages.utils import windows_runtime as runtime


class WindowsRuntimeTests(unittest.TestCase):
    def test_launch_mode_overrides_config_without_editing_it(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'capture.json'
            original = '{"execution_mode":"serial"}'
            path.write_text(original, encoding='utf-8')
            config = runtime.Config(capture_config=str(path))
            with patch.object(runtime,'private_environment'), \
                 patch('amazon_pages.utils.db.build_dsn',return_value='port=5432 dbname=fixture'), \
                 patch('amazon_pages.utils.service_runtime.wait_database',return_value={}), \
                 patch('amazon_pages.utils.overnight.preflight',return_value={}):
                capture,_,ready = runtime.health(config,execution_mode='pipeline')
                self.assertEqual(capture.execution_mode,'pipeline')
                self.assertEqual(ready['execution_mode'],'pipeline')
                self.assertEqual(runtime.health(config)[0].execution_mode,'serial')
            self.assertEqual(path.read_text(encoding='utf-8'),original)

    def test_start_freezes_selected_mode_for_background_worker(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(runtime,'ROOT',Path(folder)), \
             patch.object(runtime,'validate_files'),patch.object(runtime,'private_environment'), \
             patch.object(runtime,'start_database'), \
             patch.object(runtime,'health',return_value=(SimpleNamespace(execution_mode='pipeline'),'end',{})) as health:
            def task(config,path,action,role):
                if action == 'Query':
                    return {'exists':True,'state':'Ready'}
                if action == 'Run':
                    pointer=json.loads(Path(folder,'output/windows_runtime/latest_launch.json').read_text())
                    runtime.atomic(Path(pointer['directory'])/'worker.json',{'state':'starting'})
                    return {}
                self.fail('unexpected task operation')
            with patch.object(runtime,'task_api',side_effect=task):
                result=runtime.control(runtime.Config(),Path('runtime'),'start',10,100,10,'pipeline')
            health.assert_called_once_with(runtime.Config(),10,100,10,'pipeline')
            request=json.loads((Path(result['worker']).parent/'request.json').read_text())
            self.assertEqual(request['execution_mode'],'pipeline')
            self.assertEqual(result['execution_mode'],'pipeline')

    def test_collector_worker_uses_request_mode(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(runtime,'ROOT',Path(folder)), \
             patch.object(runtime,'keep_awake',return_value=nullcontext()), \
             patch.object(runtime,'health',return_value=(SimpleNamespace(execution_mode='pipeline'),'end',{})) as health, \
             patch('amazon_pages.utils.overnight.execute',return_value=0) as execute:
            root=Path(folder,'output/windows_runtime')
            launch=root/('e'*32)
            runtime.atomic(root/'latest_launch.json',{'directory':str(launch)})
            runtime.atomic(launch/'request.json',{'hours':10,'max_products':100,'reserve_gb':10,'execution_mode':'pipeline'})
            config=runtime.Config()
            self.assertEqual(runtime.worker(config,Path('runtime'),'collector'),0)
            health.assert_called_once_with(config,10,100,10,'pipeline')
            self.assertEqual(execute.call_args.args[0].execution_mode,'pipeline')
            self.assertEqual(json.loads((launch/'worker.json').read_text())['execution_mode'],'pipeline')

    def test_invalid_launch_mode_refused_before_any_operations(self):
        with patch.object(runtime,'validate_files') as validate:
            with self.assertRaisesRegex(runtime.Failure,'invalid_execution_mode'):
                runtime.control(runtime.Config(),Path('runtime'),'start',10,100,10,'invalid')
            validate.assert_not_called()

    def test_config_rejects_secrets_and_invalid_names_or_paths(self):
        for values in ({'database_task':'bad'}, {'collector_task':'HW1-Task2-PostgreSQL'},
                       {'postgres_port':True}, {'postgres_port':70000}, {'database_wait_seconds':0},
                       {'postgres_data':'a\n-b'}, {'env_file':''}, {'postgres_log':'D:/your-path/PostgreSQL_HW1/data'}):
            with self.subTest(values=values), self.assertRaises(runtime.Failure):
                runtime.Config(**values).validate()
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'runtime.json'
            path.write_text('{"password":"PRIVATE"}')
            with self.assertRaises(runtime.Failure):
                runtime.load_config(path)

    def test_owned_lock_rejects_second_owner_and_releases_after_exception(self):
        with tempfile.TemporaryDirectory() as folder:
            lock=Path(folder)/'lock'
            with self.assertRaises(ValueError):
                with runtime.owned_lock(lock,'one'):
                    with self.assertRaises(runtime.Failure):
                        with runtime.owned_lock(lock,'two'):
                            self.fail('second lock must not open')
                    raise ValueError('fixture')
            self.assertFalse(lock.exists())

    def test_changed_lock_token_is_not_removed(self):
        with tempfile.TemporaryDirectory() as folder:
            lock=Path(folder)/'lock'
            with runtime.owned_lock(lock,'one'):
                lock.write_text('different')
            self.assertEqual(lock.read_text(),'different')

    def test_task_spec_uses_native_quoting_and_ownership_marker(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(runtime,'ROOT',Path(folder)), \
             patch.object(runtime,'invoke',side_effect=[SimpleNamespace(returncode=0,stdout='{"sid":"S-1-5-21-123"}'),
                                                       SimpleNamespace(returncode=0,stdout='{"exists":false}')]) as invoke:
            runtime.task_api(runtime.Config(),Path(folder)/'a b/runtime.json','Query','collector')
            spec=json.loads(Path(folder,'output/windows_runtime/collector_spec.json').read_text(encoding='utf-8'))
            self.assertIn(runtime.MANAGED,spec['description'])
            self.assertIn('worker --role collector',spec['arguments'])
            self.assertIn('"'+str(Path(folder)/'a b/runtime.json')+'"',spec['arguments'])
            self.assertEqual(invoke.call_args.args[0][-4:],['-Action','Query','-Spec',str(Path(folder,'output/windows_runtime/collector_spec.json'))])

    def test_database_running_outside_task_is_not_restarted(self):
        with patch.object(runtime,'task_api',return_value={'exists':True,'state':'Ready'}) as tasks, \
             patch.object(runtime,'postgres_running',return_value=True), \
             patch('amazon_pages.utils.windows_support.prepare_adoption',side_effect=ValueError('unverified')):
            with self.assertRaisesRegex(runtime.Failure,'outside_managed'):
                runtime.start_database(runtime.Config(),Path('runtime.json'))
            tasks.assert_called_once()

    def test_database_supervisor_restarts_once_then_stops_on_normal_exit(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(runtime,'ROOT',Path(folder)), \
             patch.object(runtime,'postgres_running',return_value=False), \
             patch.object(runtime.time,'sleep') as sleep, \
             patch.object(runtime.subprocess,'Popen',side_effect=[SimpleNamespace(pid=101,wait=lambda:1),SimpleNamespace(pid=102,wait=lambda:0)]) as spawn:
            config=runtime.Config(postgres_log=str(Path(folder)/'log'))
            self.assertEqual(runtime.worker(config,Path('runtime.json'),'database'),0)
            self.assertEqual(spawn.call_count,2)
            sleep.assert_called_once_with(30)
            status=json.loads(Path(folder,'output/windows_runtime/database.status.json').read_text(encoding='utf-8'))
            self.assertEqual(status['restart_index'],1)
            self.assertEqual([row['exit_code'] for row in status['restart_history']],[1,0])

    def test_database_supervisor_has_finite_total_attempts(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(runtime,'ROOT',Path(folder)), \
             patch.object(runtime,'postgres_running',return_value=False), patch.object(runtime.time,'sleep'), \
             patch.object(runtime.subprocess,'Popen',return_value=SimpleNamespace(pid=101,wait=lambda:1)) as spawn:
            config=runtime.Config(postgres_log=str(Path(folder)/'log'))
            self.assertEqual(runtime.worker(config,Path('runtime.json'),'database'),1)
            self.assertEqual(spawn.call_count,3)

    def test_database_readiness_requires_expected_cluster_running(self):
        with patch.object(runtime,'task_api',side_effect=[{'exists':True,'state':'Ready'},{}]) as tasks, \
             patch.object(runtime,'postgres_running',side_effect=[False,True]), \
             patch('amazon_pages.utils.windows_support.prepare_stopped_lock'), \
             patch.object(runtime,'invoke',return_value=SimpleNamespace(returncode=0)):
            runtime.start_database(runtime.Config(),Path('runtime.json'))
            self.assertEqual(tasks.call_args.args[2:4],('Run','database'))

    def test_slow_database_probe_does_not_abort_the_readiness_budget(self):
        with patch.object(runtime,'task_api',return_value={'exists':True,'state':'Running'}), \
             patch.object(runtime,'postgres_running',return_value=True), \
             patch.object(runtime,'invoke',side_effect=[runtime.Failure('command_unavailable_or_timed_out'),SimpleNamespace(returncode=0)]), \
             patch.object(runtime.time,'sleep'):
            runtime.start_database(runtime.Config(),Path('runtime.json'))

    def test_event_parser_preserves_run_path_and_stop_during_start(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            cancel=root/'CANCEL'
            cancel.touch()
            state={}
            stream=StringIO()
            log=runtime.EventLog(stream,state,root/'status.json',cancel)
            line=json.dumps({'event':'overnight_start','run_dir':str(root),'stop_file':str(root/'STOP')})+'\n'
            log.write(line[:10]); log.write(line[10:])
            self.assertTrue((root/'STOP').exists())
            self.assertEqual(state['run_dir'],str(root))
            self.assertEqual(stream.getvalue(),line)

    def test_private_environment_override_reaches_settings_in_fresh_process(self):
        with tempfile.TemporaryDirectory() as folder:
            envfile=Path(folder)/'test.env'
            envfile.write_text('HW1_DB_HOST=127.0.0.1\nHW1_DB_PORT=55433\nHW1_DB_NAME=fixture\nHW1_DB_USER=fixture\nHW1_DB_PASSWORD=PRIVATE\n')
            code="from amazon_pages import settings; import json; print(json.dumps({'port':settings.HW1_DB_PORT,'database':settings.HW1_DB_NAME}))"
            env=runtime.os.environ.copy()
            for key in ('HW1_DB_DSN','HW1_DB_HOST','HW1_DB_PORT','HW1_DB_NAME','HW1_DB_USER','HW1_DB_PASSWORD'):
                env.pop(key,None)
            env['HW1_ENV_FILE']=str(envfile)
            result=subprocess.run([runtime.sys.executable,'-c',code],env=env,text=True,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
            self.assertEqual(result.returncode,0)
            self.assertEqual(json.loads(result.stdout),{'port':'55433','database':'fixture'})

    def test_stop_never_writes_outside_owned_runtime(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(runtime,'ROOT',Path(folder)), patch.object(runtime,'validate_files'), \
             patch.object(runtime,'task_api',return_value={'state':'Running'}):
            root=Path(folder,'output/windows_runtime')
            runtime.atomic(root/'latest_launch.json',{'directory':str(Path(folder)/'unrelated')})
            with self.assertRaisesRegex(runtime.Failure,'invalid_launch'):
                runtime.control(runtime.Config(),Path('runtime.json'),'stop',10,10000,10)
            self.assertFalse(Path(folder,'unrelated/CANCEL').exists())

    def test_controller_lock_releases_after_error_without_deleting_file(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'controller.lock'
            with self.assertRaises(ValueError):
                with runtime.controller_lock(path):
                    with self.assertRaises(runtime.Failure):
                        with runtime.controller_lock(path):
                            self.fail('overlapping controller')
                    raise ValueError('fixture')
            self.assertTrue(path.exists())
            with runtime.controller_lock(path):
                pass

    def test_error_reporting_only_exposes_known_state_codes(self):
        self.assertEqual(runtime.failure_code(ValueError('collector_lock_exists_do_not_delete')),'collector_lock_exists_do_not_delete')
        self.assertEqual(runtime.failure_code(ValueError('PRIVATE_DSN')),'windows_runtime_failed')

    def test_stop_rejects_finished_task(self):
        with patch.object(runtime,'validate_files'),patch.object(runtime,'task_api',return_value={'state':'Ready'}):
            with self.assertRaisesRegex(runtime.Failure,'no_active_collector'):
                runtime.control(runtime.Config(),Path('runtime.json'),'stop',10,10000,10)

    def test_windows_releases_controller_lock_after_launch_process_is_killed(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'controller.lock'
            code="from pathlib import Path; import time; from amazon_pages.utils.windows_runtime import controller_lock; "
            code += "\nwith controller_lock(Path("+repr(str(path))+")):\n print('held',flush=True)\n time.sleep(30)\n"
            child=subprocess.Popen([getattr(runtime.sys,'_base_executable',runtime.sys.executable),'-c',code],
                stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
            try:
                self.assertEqual(child.stdout.readline().strip(),'held')
                with self.assertRaises(runtime.Failure):
                    with runtime.controller_lock(path):
                        self.fail('lock held by helper')
                child.terminate()
                child.wait(10)
                with runtime.controller_lock(path):
                    pass
            finally:
                if child.poll() is None:
                    child.terminate(); child.wait(10)
                child.stdout.close(); child.stderr.close()


    def test_event_log_records_exact_batch_for_progress(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            state = {}
            log = runtime.EventLog(StringIO(), state, root/'worker.json', root/'CANCEL')
            batch = 'parallel_'+'b'*32
            log.write(json.dumps({'event': 'parallel_start', 'batch_id': batch})+'\n')
            self.assertEqual(json.loads((root/'worker.json').read_text())['batch_id'], batch)
            log.write(json.dumps({'event': 'parallel_start', 'batch_id': '../../other'})+'\n')
            self.assertEqual(state['batch_id'], batch)

    def test_status_reads_matching_batch_health_without_starting_anything(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            runtime_root = root/'output/windows_runtime'
            launch = runtime_root/('a'*32)
            launch.mkdir(parents=True)
            batch = 'parallel_'+'b'*32
            runtime.atomic(runtime_root/'latest_launch.json', {'directory': str(launch)})
            runtime.atomic(launch/'worker.json', {'batch_id': batch, 'state': 'running'})
            progress_path = root/'output/stage18'/batch/'status.json'
            progress_path.parent.mkdir(parents=True)
            runtime.atomic(progress_path, {'batch_id': batch, 'state': 'cooling',
                                           'source_health': {'cooldowns_used': 1}})
            telemetry_path = progress_path.parent/'telemetry/latest.json'
            runtime.atomic(telemetry_path, {'batch_id':batch,'cpu_percent':25})
            with patch.object(runtime, 'ROOT', root), patch.object(runtime, 'validate_files'), \
                 patch.object(runtime, 'task_api', return_value={'state': 'Running'}) as task_api, \
                 patch.object(runtime, 'postgres_running', return_value=True):
                result = runtime.control(runtime.Config(), Path('runtime'), 'status', 10, 100, 10)
                self.assertEqual(result['progress']['state'], 'cooling')
                self.assertEqual(result['progress']['source_health']['cooldowns_used'], 1)
                self.assertNotIn('telemetry', result)
                runtime.atomic(telemetry_path, {'batch_id':'foreign','cpu_percent':99})
                self.assertNotIn('telemetry', runtime.control(runtime.Config(), Path('runtime'), 'status',10,100,10))
                self.assertTrue(all(call.args[2] == 'Query' for call in task_api.call_args_list))
                runtime.atomic(progress_path, {'batch_id': 'different'})
                self.assertNotIn('progress', runtime.control(runtime.Config(), Path('runtime'), 'status', 10, 100, 10))

    def test_status_query_failures_keep_independent_progress_available(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            launch = root/'output/windows_runtime'/('a'*32)
            launch.mkdir(parents=True)
            batch = 'parallel_'+'c'*32
            runtime.atomic(launch.parent/'latest_launch.json',{'directory':str(launch)})
            runtime.atomic(launch/'worker.json',{'batch_id':batch,'state':'running'})
            runtime.atomic(root/'output/stage18'/batch/'status.json',{'batch_id':batch,'state':'running'})
            with patch.object(runtime,'ROOT',root),patch.object(runtime,'validate_files'), \
                 patch.object(runtime,'task_api',side_effect=[runtime.Failure('timeout'),{'state':'Running'}]) as tasks, \
                 patch.object(runtime,'postgres_running',side_effect=runtime.Failure('timeout')):
                result = runtime.control(runtime.Config(),Path('runtime'),'status',10,100,10)
            self.assertEqual(result['database']['state'],'Unknown')
            self.assertIsNone(result['postgres_running'])
            self.assertEqual(result['collector']['state'],'Running')
            self.assertEqual(result['progress']['batch_id'],batch)
            self.assertEqual({e['component'] for e in result['status_errors']},{'database','postgres'})
            self.assertTrue(all(c.args[2]=='Query' for c in tasks.call_args_list))

    def test_watch_snapshot_avoids_scheduler_wmi_and_database_commands(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            launch = root/'output/windows_runtime'/('d'*32)
            launch.mkdir(parents=True)
            started = '2026-10-25T06:00:00+00:00'
            runtime.atomic(launch.parent/'latest_launch.json',{'directory':str(launch)})
            runtime.atomic(launch/'worker.json',{'pid':123,'started_at':started,'state':'running'})
            identity = {'pid':123,'created_epoch':runtime.datetime.fromisoformat(started).timestamp()}
            with patch.object(runtime,'ROOT',root),patch.object(runtime,'validate_files'), \
                 patch.object(runtime,'task_api') as tasks,patch.object(runtime,'postgres_running') as postgres, \
                 patch('amazon_pages.utils.windows_support.process_identity',return_value=identity):
                result = runtime.watch_snapshot(runtime.Config(),Path('runtime'))
            self.assertTrue(result['latest_worker_process_alive'])
            self.assertEqual(result['status_source'],'local_process_and_batch_heartbeat')
            tasks.assert_not_called()
            postgres.assert_not_called()


if __name__=='__main__':
    unittest.main()
