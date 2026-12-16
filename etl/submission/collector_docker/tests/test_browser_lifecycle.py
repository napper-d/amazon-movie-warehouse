import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from collector.browser_lifecycle import prepare_profile, finish_worker_group, group_members


@unittest.skipUnless(os.name == 'posix', 'Linux process lifecycle')
class LifecycleTests(unittest.TestCase):
    def test_stale_symlinks_are_archived_without_touching_profile_data(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder); profile=root/'profile'; profile.mkdir()
            (profile/'Preferences').write_text('retain')
            (profile/'SingletonLock').symlink_to('old-host-123')
            prepare_profile(root)
            self.assertFalse((profile/'SingletonLock').is_symlink())
            self.assertEqual((profile/'Preferences').read_text(), 'retain')
            backups=list((root/'browser-lock-backups').iterdir())
            self.assertEqual(len(backups),1)
            self.assertTrue((backups[0]/'SingletonLock').is_symlink())
            self.assertEqual(os.readlink(backups[0]/'SingletonLock'),'old-host-123')

    def test_live_profile_owner_blocks_lock_removal(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder); profile=root/'profile'; profile.mkdir()
            lock=profile/'SingletonLock'; lock.symlink_to('live')
            proc=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)', '--user-data-dir='+str(profile.resolve())])
            try:
                with self.assertRaisesRegex(ValueError,'live owner'):
                    prepare_profile(root)
                self.assertTrue(lock.is_symlink())
            finally:
                proc.terminate(); proc.wait()

    def test_orphan_group_is_terminated_before_next_worker(self):
        # Parent exits while a child remains; cleanup must find the reparented child.
        proc=subprocess.Popen([sys.executable,'-c',
            'import subprocess,sys; subprocess.Popen([sys.executable,"-c","import time; time.sleep(60)"])'],start_new_session=True)
        proc.wait()
        try:
            self.assertTrue(group_members(proc.pid))
            finish_worker_group(proc.pid)
            self.assertFalse(group_members(proc.pid))
        finally:
            finish_worker_group(proc.pid)

    def test_supervisor_group_is_never_killed(self):
        with self.assertRaises(ValueError):
            finish_worker_group(os.getpgrp())
