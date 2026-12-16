"""Exercise the remote controller locally with fake Docker; no SSH or real restarts."""
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from server_restart import DRIVER, eligible


class RestartMenuTests(unittest.TestCase):
    def simulate(self, *, running=False, stop=False, remaining=10, incomplete=False, failure=False, busy=False):
        parent=Path(__file__).resolve().parents[1]/'test-data'
        parent.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=parent) as folder:
            root=Path(folder); data=root/'data'; (data/'captures').mkdir(parents=True)
            (root/'config').mkdir(); (root/'config/collector.json').write_text('{"min_free_gb":0}')
            (root/'.restart-control').mkdir()
            (data/'status.json').write_text(json.dumps(dict(state='running',completed_attempts=2,remaining=remaining)))
            if stop: (data/'STOP').touch()
            if incomplete: (data/'captures/unfinished').mkdir()
            calls=[]; started=[]
            def check(args,**kwargs):
                if args[1]=='inspect': return json.dumps([dict(State=dict(Status='running' if running or started else 'exited',Running=bool(running or started)),Image='sha256:test')])
                if args[1]=='image': return 'sha256:test\n'
                return json.dumps({'services':{'collector':{'image':'test'}}})
            def run(args,**kwargs):
                calls.append(args)
                if args[1]=='start':
                    started.append(True)
                    (data/'status.json').write_text(json.dumps(dict(state='running',completed_attempts=3,remaining=9)))
                return SimpleNamespace(returncode=int(failure))
            def flock(*args):
                if busy: raise BlockingIOError()
            fake=SimpleNamespace(flock=flock,LOCK_EX=1,LOCK_NB=2)
            with patch.dict(sys.modules,fcntl=fake), patch('sys.argv',['driver',str(root),'fixture']), \
                 patch('subprocess.check_output',side_effect=check), patch('subprocess.run',side_effect=run), \
                 contextlib.redirect_stdout(io.StringIO()):
                try: exec(compile(DRIVER,'restart-driver','exec'),{})
                except SystemExit: pass
            report=root/'.restart-control/latest.json'
            return json.loads(report.read_text()) if report.exists() else None,calls

    def test_running_or_finished_never_restarted(self):
        for options in ({'running':True},{'remaining':0},{'stop':True}):
            report,calls=self.simulate(**options)
            self.assertIn(report['state'],('blocked','skipped')); self.assertEqual(calls,[])

    def test_incomplete_is_recovered_before_resume_and_start(self):
        report,calls=self.simulate(incomplete=True)
        self.assertEqual(report['state'],'verified')
        self.assertIn('recover',calls[0]); self.assertIn('--entrypoint',calls[1]); self.assertEqual(calls[2][1],'start')

    def test_failed_recovery_never_starts_container(self):
        report,calls=self.simulate(incomplete=True,failure=True)
        self.assertEqual(report['state'],'failed'); self.assertEqual(len(calls),1)

    def test_duplicate_controller_cannot_replace_report_or_restart(self):
        report,calls=self.simulate(busy=True)
        self.assertIsNone(report); self.assertEqual(calls,[])

    def test_exit_state_overrides_stale_task_running_in_menu(self):
        self.assertTrue(eligible({'state':{'Status':'exited','Running':False},'status':{'state':'running','remaining':10}}))
        self.assertFalse(eligible({'error':'offline'}))


if __name__=='__main__': unittest.main()
