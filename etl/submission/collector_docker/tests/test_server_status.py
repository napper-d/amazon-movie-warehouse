"""Monitor discovery and SSH transport; no website or database access."""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tools.server_status import discover_targets, query, render


class ServerStatusTests(unittest.TestCase):
    def test_uploaded_jobs_group_by_endpoint_and_support_new_servers(self):
        parent = Path(__file__).resolve().parents[1]/'test-data'
        parent.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=parent) as folder:
            root = Path(folder)
            for node, name, host, uploaded in (
                    ('node1', 'first', '192.0.2.1', True),
                    ('node1', 'second', '192.0.2.1', True),
                    ('node2', 'retry', '192.0.2.2', True),
                    ('node3', 'not_uploaded', '192.0.2.3', False)):
                path = root/node/name
                path.mkdir(parents=True)
                (path/'dispatch.json').write_text(json.dumps({'uploaded': uploaded}))
                (path/'selection.json').write_text(json.dumps({
                    'node_id': node, 'assignment_id': name,
                    'target': {'server_ip': host, 'ssh_user': 'operator', 'ssh_port': 2222,
                               'remote_directory': '/custom/tasks/'+node+'/'+name}}))
            targets = discover_targets(root)
            self.assertEqual(len(targets), 2)
            self.assertEqual(len(targets[0]['jobs']), 2)
            selected = discover_targets(root, ['192.0.2.2'])
            self.assertEqual(len(selected), 1)
            self.assertEqual(selected[0]['jobs'][0]['assignment'], 'retry')
            self.assertEqual((selected[0]['user'], selected[0]['port']), ('operator', 2222))

    def test_query_sends_utf8_bytes_with_endpoint_and_task_list(self):
        jobs = [{'directory': '/custom/tasks/node/retry', 'assignment': 'retry'}]
        with patch('tools.server_status.subprocess.run', return_value=SimpleNamespace(
                returncode=0, stdout=b'{"jobs": []}', stderr=b'')) as run:
            self.assertEqual(query('192.0.2.2', None, 10, jobs=jobs,
                                   user='operator', port=2222), {'jobs': []})
        args, kwargs = run.call_args
        self.assertIn('operator@192.0.2.2', args[0])
        self.assertIn('2222', args[0])
        self.assertIsInstance(kwargs['input'], bytes)
        self.assertNotIn(b'\r\n', kwargs['input'])
        self.assertIn(b'/custom/tasks/node/retry', kwargs['input'])
        compile(kwargs['input'], 'remote-probe', 'exec')

    def test_cooldown_render_distinguishes_attempts_from_success(self):
        text = render({'checked_at': 'fixture', 'servers': {'operator@192.0.2.2:2222': {
            'observed_at': 'fixture', 'disk': {'free': 10, 'total': 20},
            'jobs': [{'assignment': 'retry', 'label': 'node/retry',
                      'state': {'Running': True}, 'status': {'state': 'cooldown',
                      'completed_attempts': 2, 'remaining': 1507,
                      'outcomes': {'restricted_access': 2},
                      'next_restart_at': '2026-11-04T15:53:15+00:00'}}]}}})
        self.assertIn('冷却中', text)
        self.assertIn('已处理 2，剩余 1507', text)
        self.assertIn('restricted_access', text)
        self.assertIn('23:53:15', text)


if __name__ == '__main__':
    unittest.main()
