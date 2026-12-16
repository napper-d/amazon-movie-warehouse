"""Empty CLI startup probe: no browser, database connection or scheduled requests."""
import json
from pathlib import Path

import scrapy


class StartupCLIProbe(scrapy.Spider):
    name = 'startup_cli_probe'
    custom_settings = {
        'DOWNLOADER_MIDDLEWARES': {},
        'ITEM_PIPELINES': {},
        'DOWNLOAD_HANDLERS': {'http': None, 'https': None},
        'ROBOTSTXT_OBEY': False,
        'TELNETCONSOLE_ENABLED': False,
    }

    async def start(self):
        # An empty async iterator; no URL is constructed or dispatched.
        for request in ():
            yield request

    def closed(self, reason):
        Path(self.result_file).write_text(json.dumps({
            'reason': reason,
            'log_versions': self.crawler.settings.getlist('LOG_VERSIONS'),
            'requests': self.crawler.stats.get_value('downloader/request_count', 0),
        }), encoding='utf-8')
