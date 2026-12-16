"""Actual Scrapy error signal with fixed transport and simulated commit, no network/DB."""
import json
from pathlib import Path
import sys
import time
from unittest.mock import patch
import scrapy
from scrapy.crawler import CrawlerProcess
from scrapy.http import HtmlResponse
from scrapy.settings import Settings

from amazon_pages.spiders.session_batch_spider import SessionBatchSpider
from amazon_pages.utils.live_capture import PilotCapture, atomic_json
from amazon_pages.utils.navigation_gate import NavigationGate
from amazon_pages.utils.state_io import read_json, completed_chunk

directory=Path(sys.argv[1]).resolve()
directory.mkdir(parents=True,exist_ok=True)
gate=NavigationGate.create(directory/'gate.sqlite3',.01,60)
requests=[]


class FixedTransport:
    def process_request(self, request):
        requests.append(request.meta['asin'])
        body=b'<html><input id="ASIN" value="B000000001"><span id="productTitle">Fixed</span></html>'
        return HtmlResponse(request.url,request=request,status=200,body=body,encoding='utf-8')


class FixedSpider(SessionBatchSpider):
    name='publication_failure_fixture'
    async def start(self):
        self.targets=['B000000001','B000000002']
        self.asin=self.targets[0]
        self.batch_started=time.monotonic()
        # Seed the exact stale state observed in the historical failure.
        atomic_json(self.batch_dir/'collection.json',{'results':[],'stop_reason':'running'})
        yield self.make_request()

    def make_request(self):
        self.capture=PilotCapture(directory/'captures','first','https://fixture.invalid/dp/'+self.asin,'fixture')
        self.capture.attempt_id=1
        self.capture.pause_path=directory/'source_pause.json'
        self.capture.closed=True
        self.capture.summary(outcome='success',queue_status='success',database_committed=True,evidence_id=1)
        return scrapy.Request(self.capture.target_url,callback=self.parse_page,meta={'asin':self.asin})

    def parse_page(self, response):
        # Exercise production advance(), its generator failure and Scrapy's signal.
        yield from self.advance()


real_atomic=atomic_json
def fail_collection(path,value):
    if Path(path).name=='collection.json' and value.get('results'):
        error=PermissionError(13,'private fixture content')
        error.atomic_write_context={'step':'replace','target':str(path),'attempts':4}
        raise error
    return real_atomic(path,value)

settings=Settings({'ROBOTSTXT_OBEY':False,'RETRY_ENABLED':False,'TELNETCONSOLE_ENABLED':False,
    'TWISTED_REACTOR':'twisted.internet.asyncioreactor.AsyncioSelectorReactor',
    'DOWNLOAD_HANDLERS':{'http':None,'https':None},
    'DOWNLOADER_MIDDLEWARES':{'__main__.FixedTransport':980},
    'HW1_NAVIGATION_GATE':gate.path,'HW1_WORKER_ID':'fixture',
    'HW1_SESSION_BUDGET':60,'LOG_FILE':str(directory/'spider.log')})
process=CrawlerProcess(settings)
crawler=process.create_crawler(FixedSpider)
with patch('amazon_pages.spiders.session_batch_spider.atomic_json',side_effect=fail_collection):
    process.crawl(crawler,batch_dir=str(directory))
    process.start()
collection,reason,fault=completed_chunk(directory,0,['B000000001','B000000002'])
assert requests==['B000000001']
assert collection['stop_reason']=='running' and collection['results']==[]
assert reason=='worker_result_publication_failed' and gate.health()['stopped']==reason
assert fault['error']['type']=='PermissionError'
assert crawler.stats.get_value('finish_reason')==reason
assert read_json(directory/'captures/first/result.json')['database_committed'] is True
result={'website_requests':0,'database_writes':0,'reason':reason,'finish_reason':crawler.stats.get_value('finish_reason'),
        'requests':requests,'stale_collection_preserved':True,'committed_result_preserved':True}
atomic_json(directory/'acceptance.json',result)
print(json.dumps(result))
