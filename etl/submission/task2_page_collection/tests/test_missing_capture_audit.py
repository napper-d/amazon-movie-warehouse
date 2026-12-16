"""Audit of an actual queued timeout shape, without HTTP or database requests."""
import json
import unittest
import uuid
from amazon_pages.utils.stage2_db import ROOT
from amazon_pages.utils.session_batch_review import missing_capture_checks


class MissingCaptureTests(unittest.TestCase):
    def setUp(self):
        self.folder = ROOT / 'output/stage16/audit_tests' / uuid.uuid4().hex
        self.folder.mkdir(parents=True)
        (self.folder / 'events.jsonl').write_text(json.dumps({'event':'request_failed','error_type':'TimeoutException'})+'\n',encoding='utf-8')
        self.entry = {'run_dir':str(self.folder),'result':{'outcome':'timeout','evidence_id':None,'identity':{'known_http_status':None}}}
        self.exchange = {'sequence':1,'kind':'product','url':'https://www.amazon.com/dp/B000000001/'}

    def test_real_queued_timeout_shape_is_auditable(self):
        self.assertTrue(all(missing_capture_checks(self.entry,self.exchange).values()))

    def test_missing_error_journal_is_not_accepted(self):
        (self.folder / 'events.jsonl').write_text('',encoding='utf-8')
        self.assertFalse(all(missing_capture_checks(self.entry,self.exchange).values()))

    def test_success_or_fabricated_http_is_rejected(self):
        self.entry['result']['outcome']='success'
        self.assertFalse(all(missing_capture_checks(self.entry,self.exchange).values()))
        self.entry['result']['outcome']='timeout'
        self.exchange['http_status']=200
        self.assertFalse(all(missing_capture_checks(self.entry,self.exchange).values()))


if __name__=='__main__':
    unittest.main()
