"""Owned orphan recovery, hidden launch and monitor control without real DB/task writes."""
from datetime import datetime, timezone
from io import StringIO
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from contextlib import nullcontext

from amazon_pages.utils import windows_runtime as runtime, windows_support as support, windows_watch
from amazon_pages.utils.python_runtime import child_python


class RecoveryTests(unittest.TestCase):
    def fixture(self, root):
        token = 'a'*32
        config = runtime.Config(postgres_bin=str(root/'bin'),postgres_data=str(root/'data'))
        (root/'data').mkdir()
        (root/'data/postmaster.pid').write_text('100\n'+str(root/'data')+'\n100000\n5432\n')
        folder = root/'output/windows_runtime/database'/token
        folder.mkdir(parents=True)
        state = {'pid':104,'postgres_pid':100,'started_at':datetime.fromtimestamp(99999,timezone.utc).isoformat(),
                 'state':'running','log_dir':str(folder)}
        runtime.atomic(root/'output/windows_runtime/database.status.json',state)
        lock = root/'output/windows_runtime/database_process.lock'
        lock.write_text(token)
        identity = {'pid':100,'executable':str(root/'bin/postgres.exe'),'created_epoch':100000.25}
        return config,lock,identity

    def test_verified_orphan_is_adopted_without_stopping_database(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder); config,lock,identity=self.fixture(root)
            with patch.object(runtime,'ROOT',root), patch.object(support,'process_identity',side_effect=lambda pid:identity if pid==100 else None), \
                 patch.object(runtime,'postgres_running',return_value=True):
                proof=support.prepare_adoption(runtime,config)
            self.assertEqual(proof['identity'],identity)
            self.assertFalse(lock.exists())
            audits=list((root/'output/windows_runtime/database_recovery').glob('*/review.json'))
            self.assertEqual(len(audits),1)
            self.assertFalse(json.loads(audits[0].read_text())['postgres_restarted'])
            self.assertTrue((root/'data/postmaster.pid').exists())

    def test_pid_reuse_foreign_cluster_alive_supervisor_and_changed_lock_refused(self):
        for scenario in ('pid_reuse','foreign_data','supervisor_alive','lock_changed','access_denied'):
            with self.subTest(scenario=scenario), tempfile.TemporaryDirectory() as folder:
                root=Path(folder);config,lock,identity=self.fixture(root)
                if scenario=='pid_reuse':identity['created_epoch']=200000
                if scenario=='foreign_data':
                    (root/'data/postmaster.pid').write_text('100\n'+str(root/'foreign')+'\n100000\n5432\n')
                if scenario=='lock_changed':lock.write_text('different')
                def inspect(pid):
                    if scenario=='access_denied':raise OSError('denied')
                    return identity if pid==100 or scenario=='supervisor_alive' else None
                with patch.object(runtime,'ROOT',root), patch.object(support,'process_identity',side_effect=inspect):
                    with self.assertRaises((ValueError,OSError)):
                        support.prepare_adoption(runtime,config)
                self.assertTrue(lock.exists())

    def test_stopped_cluster_only_archives_proven_dead_owned_lock(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);config,lock,identity=self.fixture(root)
            with patch.object(runtime,'ROOT',root),patch.object(runtime,'postgres_running',return_value=False), \
                 patch.object(support,'process_identity',return_value=None):
                support.prepare_stopped_lock(runtime,config)
            self.assertFalse(lock.exists())
            self.assertEqual(len(list((root/'output/windows_runtime/database_recovery').glob('*/review.json'))),1)

    def test_start_recover_adoption_waits_for_new_supervisor(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            runtime.atomic(root/'output/windows_runtime/database.status.json',{'pid':200,'adopted_existing':True})
            with patch.object(runtime,'ROOT',root),patch.object(runtime,'task_api',side_effect=[
                    {'exists':True,'state':'Ready'},{},{'exists':True,'state':'Running'}]) as tasks, \
                 patch.object(runtime,'postgres_running',return_value=True), \
                 patch.object(runtime,'invoke',return_value=SimpleNamespace(returncode=0)) as commands, \
                 patch.object(support,'prepare_adoption') as review, \
                 patch.object(support,'process_identity',return_value={'pid':200}):
                runtime.start_database(runtime.Config(),Path('runtime.json'))
                review.assert_called_once()
                self.assertTrue(any(call.args[2:4]==('Run','database') for call in tasks.call_args_list))
                self.assertTrue(all('stop' not in call.args[0] for call in commands.call_args_list))

    def test_hidden_task_spec_preserves_console_child_python(self):
        with patch('amazon_pages.utils.python_runtime.sys.executable',r'D:\runtime\pythonw.exe'):
            self.assertEqual(Path(child_python()).name,'python.exe')
        with tempfile.TemporaryDirectory() as folder,patch.object(runtime,'ROOT',Path(folder)), \
             patch.object(runtime,'invoke',side_effect=[SimpleNamespace(returncode=0,stdout='{"sid":"S-1-5-21-1"}'),
                                                        SimpleNamespace(returncode=0,stdout='{"exists":true}')]):
            runtime.task_api(runtime.Config(),Path(folder)/'runtime.json','Query','collector')
            spec=json.loads((Path(folder)/'output/windows_runtime/collector_spec.json').read_text())
            self.assertTrue(spec['python'].endswith('pythonw.exe'))
            self.assertTrue(spec['legacy_python'].endswith('python.exe'))

    def test_repeated_start_only_attaches_without_new_database_or_collector(self):
        with patch.object(runtime,'validate_files'),patch.object(runtime,'private_environment'), \
             patch.object(runtime,'controller_lock',return_value=nullcontext()), \
             patch.object(runtime,'task_api',return_value={'exists':True,'state':'Running'}) as tasks, \
             patch.object(runtime,'start_database') as database:
            result=runtime.control(runtime.Config(),Path('runtime.json'),'start',10,10000,10,'pipeline')
            self.assertTrue(result['already_running'])
            self.assertTrue(result['requested_settings_not_applied'])
            database.assert_not_called()
            tasks.assert_called_once()

    def test_read_only_watch_interrupt_never_requests_stop_or_run(self):
        fake=SimpleNamespace(ROOT=Path('fixture'),Failure=runtime.Failure,
            control=lambda *args:{'database':{'state':'Running'},'postgres_running':True,
                                 'collector':{'state':'Running'},'latest_worker':{'state':'running'}})
        with patch.object(windows_watch.time,'sleep',side_effect=KeyboardInterrupt),patch('sys.stdout',new_callable=StringIO) as stream:
            self.assertEqual(windows_watch.watch(fake,None,None),0)
            self.assertIn('未停止数据库或采集',stream.getvalue())

    def test_watch_historical_state_and_active_chunk_attempts(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);chunk=root/'output/stage18/batch/worker/chunk'
            chunk.mkdir(parents=True)
            runtime.atomic(chunk/'collection.json',{'results':[{},{}]})
            text=windows_watch.lines({'collector':{'state':'Ready'},'progress':{
                'attempts_in_finished_chunks':3,'active_chunks':[str(chunk)]}},root)
            self.assertTrue(any('已结束尝试：5' in line for line in text))
            self.assertTrue(any('历史记录' in line for line in text))

    def test_watch_query_failure_retries_without_controlling_collector(self):
        control = unittest.mock.Mock(side_effect=[runtime.Failure('fixture timeout'),
            {'collector':{'state':'Running'},'latest_worker':{'state':'running'}}])
        fake = SimpleNamespace(ROOT=Path('fixture'),Failure=runtime.Failure,control=control)
        with tempfile.TemporaryDirectory() as folder:
            events = Path(folder)/'watch.jsonl'
            with patch.object(windows_watch.time,'sleep',side_effect=[None,KeyboardInterrupt]), \
                 patch('sys.stdout',new_callable=StringIO) as stream:
                self.assertEqual(windows_watch.watch(fake,None,None,events_path=events),0)
            self.assertIn('将继续重试',stream.getvalue())
            self.assertEqual([c.args[2] for c in control.call_args_list],['status','status'])
            journal = [json.loads(line) for line in events.read_text('utf-8').splitlines()]
            self.assertTrue(any(e['event']=='status_query_failed' for e in journal))
            self.assertEqual(journal[-1]['reason'],'keyboard_interrupt')

    def test_watch_scheduler_ready_during_live_worker_does_not_exit(self):
        snapshot = {'collector':{'state':'Ready'},'latest_worker':{'state':'running'},
                    'latest_worker_process_alive':True}
        fake = SimpleNamespace(ROOT=Path('fixture'),Failure=runtime.Failure,
                               control=unittest.mock.Mock(return_value=snapshot))
        with patch.object(windows_watch.time,'sleep',side_effect=[None,None,None,KeyboardInterrupt]), \
             patch('sys.stdout',new_callable=StringIO) as stream:
            self.assertEqual(windows_watch.watch(fake,None,None),0)
        self.assertEqual(fake.control.call_count,4)
        self.assertNotIn('没有活动采集',stream.getvalue())

    def test_watch_requires_consecutive_confirmed_inactive_and_logs_exit(self):
        idle = {'collector':{'state':'Ready'},'latest_worker':{'state':'finished'}}
        unknown = {'collector':{'state':'Unknown'}}
        fake = SimpleNamespace(ROOT=Path('fixture'),Failure=runtime.Failure,
            control=unittest.mock.Mock(side_effect=[idle,unknown,idle,idle,idle]))
        with tempfile.TemporaryDirectory() as folder:
            events = Path(folder)/'watch.jsonl'
            with patch.object(windows_watch.time,'sleep'),patch('sys.stdout',new_callable=StringIO):
                self.assertEqual(windows_watch.watch(fake,None,None,events_path=events),0)
            self.assertEqual(fake.control.call_count,5)
            self.assertEqual(json.loads(events.read_text('utf-8').splitlines()[-1])['reason'],'confirmed_inactive')

    def test_activity_uses_fresh_batch_heartbeat_and_keeps_unknown_distinct(self):
        fresh = {'collector':{'state':'Ready'},'progress':{'state':'running',
                  'updated_at':datetime.now(timezone.utc).isoformat()}}
        self.assertIs(windows_watch.activity(fresh),True)
        self.assertIsNone(windows_watch.activity({'collector':{'state':'Unknown'}}))
        self.assertIsNone(windows_watch.activity({'collector':{'state':'Ready'},
            'status_errors':[{'component':'worker_status','error_type':'JSONDecodeError'}]}))
        self.assertIs(windows_watch.activity({'collector':{'state':'Unknown'},
            'latest_worker':{'state':'finished'},'latest_worker_process_alive':False,
            'status_source':'local_process_and_batch_heartbeat'}),False)
        text = windows_watch.lines({'collector':{'state':'Unknown'},'postgres_running':None},Path('fixture'))
        self.assertIn('数据库：未知',text[0])


if __name__=='__main__':
    unittest.main()
