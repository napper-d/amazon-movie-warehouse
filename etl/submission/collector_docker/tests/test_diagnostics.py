"""Startup diagnostics identify actionable failures without emitting raw messages."""
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from collector.cli import error_context
import test_resume as resume_fixture


class DiagnosticTests(unittest.TestCase):
    def test_exception_is_classified_without_leaking_message(self):
        error = type('SessionNotCreatedException', (Exception,), {})(
            'user data directory is already in use; Cookie: private; https://secret.invalid/?token=private')
        result = error_context(error)
        self.assertEqual(result['reason'], 'browser_profile_locked')
        self.assertNotIn('private', json.dumps(result))
        self.assertNotIn('secret.invalid', json.dumps(result))

    def test_log_can_explain_generic_start_failure_without_emitting_its_contents(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root/'chromedriver.log').write_text('Failed to create a ProcessSingleton; secret-cookie')
            result = error_context(Exception('Chrome exited'), root, browser_start=True)
            self.assertEqual(result['reason'], 'browser_start_failed')
            self.assertEqual(result['reason_hint'], 'browser_profile_locked')
            self.assertEqual(result['browser_log'], str(root/'chromedriver.log'))
            self.assertNotIn('secret-cookie', json.dumps(result))

    def test_missing_log_does_not_hide_original_failure(self):
        result = error_context(Exception('secret response'), Path('missing-diagnostic-directory'), browser_start=True)
        self.assertEqual(result['reason'], 'browser_start_failed')
        self.assertNotIn('secret response', json.dumps(result))


class StartupFailureIntegrationTests(unittest.TestCase):
    setUp = resume_fixture.ResumeTests.setUp
    tearDown = resume_fixture.ResumeTests.tearDown
    invoke = resume_fixture.ResumeTests.invoke

    def test_records_diagnostics(self):
        self.assertEqual(self.invoke()[0], 0)
        error = type('SessionNotCreatedException', (Exception,), {})('user data directory is already in use')
        from collector.cli import run
        with patch('collector.cli.SeleniumTransport') as browser:
            browser.return_value.open.side_effect = error
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(type(error)):
                    run(self.c)
            browser.return_value.close.assert_called_once()
        status = json.loads((self.root/'status.json').read_text(encoding='utf-8'))
        self.assertEqual(status['state'], 'failed')
        self.assertEqual(status['error_context']['reason'], 'browser_profile_locked')
        self.assertEqual(status['completed_attempts'], 1)


if __name__ == '__main__':
    unittest.main()
