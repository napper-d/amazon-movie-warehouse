"""Real Scrapy engine, fixed transport responses only: no website or DB calls."""
import json
from pathlib import Path
import sys
import time

import scrapy
from scrapy.crawler import CrawlerProcess
from scrapy.http import HtmlResponse
from scrapy.settings import Settings
from selenium.common.exceptions import WebDriverException

from amazon_pages.utils.live_capture import PilotCapture, atomic_json
from amazon_pages.utils.navigation_gate import NavigationGate

scenario, directory=sys.argv[1],Path(sys.argv[2]).resolve()
directory.mkdir(parents=True,exist_ok=False)
gate=NavigationGate.create(directory/'gate.sqlite3',.01,120)
started=time.monotonic()
state={'scenario':scenario,'robots_navigations':0,'product_navigations':0,'product_callbacks':0}
origin='https://fixture.invalid'

class FixedTransport:
    @classmethod
    def from_crawler(cls,crawler):
        obj=cls(); obj.crawler=crawler; return obj

    def process_request(self,request):
        capture=self.crawler.spider.capture
        gate.acquire('fixture',request.url,capture.pause_path)
        if request.url.endswith('/robots.txt'):
            state['robots_navigations']+=1
            if state['robots_navigations']==1 or scenario=='twice_failed':
                if scenario not in ('restricted','disallowed'):
                    request.meta['browser_capture']={'browser_error_code':'ERR_CONNECTION_CLOSED',
                        'document_requests':[{'url':request.url}], 'final_document':None,
                        'network_failures':[{'type':'Document','errorText':'net::ERR_CONNECTION_CLOSED'}]}
                    atomic_json(capture.run_dir/f"{len(capture.exchanges):03d}_browser.json",request.meta['browser_capture'])
                    if scenario=='cancelled':
                        from twisted.internet import reactor
                        reactor.callLater(.1,capture.pause,'restricted_or_login_response')
                    raise WebDriverException('fixed transient document connection failure')
            request.meta['browser_capture']={'main_document_finished':True,'final_document':{'status':403 if scenario=='restricted' else 200}}
            return HtmlResponse(request.url,request=request,status=403 if scenario=='restricted' else 200,
                headers={'Content-Type':'text/plain'},encoding='utf-8',
                body=b'Blocked' if scenario=='restricted' else b'User-agent: *\n'+(b'Disallow: /\n' if scenario=='disallowed' else b'Allow: /\n'))
        assert capture.robots and capture.robots['valid_rules'] and capture.robots['allowed_for_target']
        state['product_navigations']+=1
        return HtmlResponse(request.url,request=request,status=200,encoding='utf-8',
            body=b'<input id="ASIN" value="B000000001"><span id="productTitle">Fixed</span>')

class FixedSpider(scrapy.Spider):
    name='robots_retry_fixture'

    @classmethod
    def from_crawler(cls,crawler,*args,**kwargs):
        spider=super().from_crawler(crawler,*args,**kwargs)
        spider.capture=PilotCapture(directory,'capture',origin+'/dp/B000000001/','fixture')
        spider.capture.navigation_gate=gate.path
        return spider

    async def start(self):
        yield scrapy.Request(self.capture.target_url,callback=self.parse_page,errback=self.failed)

    def parse_page(self,response):
        state['product_callbacks']+=1
        self.capture.summary(outcome='fixed_product_acquired')

    def failed(self,failure):
        state['failure_type']=type(failure.value).__name__
        self.capture.summary(outcome='fixed_product_not_requested')

settings=Settings({'ROBOTSTXT_OBEY':True,'RETRY_ENABLED':False,'TELNETCONSOLE_ENABLED':False,
    'TWISTED_REACTOR':'twisted.internet.asyncioreactor.AsyncioSelectorReactor',
    'ROBOTSTXT_PARSER':'scrapy.robotstxt.ProtegoRobotParser','USER_AGENT':'fixture',
    'HW1_NAVIGATION_GATE':gate.path,'HW1_ROBOTS_TRANSIENT_RETRIES':1,'HW1_RETRY_DELAY':15,
    'LOG_FILE':str(directory/'spider.log'),'DOWNLOAD_TIMEOUT':10,
    'DOWNLOADER_MIDDLEWARES':{'amazon_pages.middlewares.PilotTrafficMiddleware':950,
                            '__main__.FixedTransport':980}})
process=CrawlerProcess(settings=settings)
crawler=process.create_crawler(FixedSpider)
process.crawl(crawler)
process.start()
capture=crawler.spider.capture
state.update(duration_seconds=time.monotonic()-started,exchanges=len(capture.exchanges),
    robots_retries_used=getattr(capture,'robots_retries_used',0),
    pause=json.loads(capture.pause_path.read_text(encoding='utf-8')) if capture.pause_path.exists() else None,
    navigation_gate=gate.summary(),website_requests=0,database_connections=0,
    rendered_browser=False)
if scenario=='success':
    assert (state['robots_navigations'],state['product_navigations'],state['product_callbacks'])==(2,1,1)
    assert state['pause'] is None
    assert state['duration_seconds']>=15
else:
    assert state['product_navigations']==state['product_callbacks']==0
    assert state['pause'] is not None
    assert state['robots_navigations']==(2 if scenario=='twice_failed' else 1)
    if scenario=='cancelled': assert state['pause']['reason']=='restricted_or_login_response'
assert state['navigation_gate']['spacing_passed']
atomic_json(directory/'acceptance.json',state)
print(json.dumps({key:state[key] for key in ('scenario','robots_navigations','product_navigations','duration_seconds','website_requests')}))
