"""页面响应 Item：spider 回调产出，由 pipelines 依次验证、落盘、入库。"""

import scrapy


class PageItem(scrapy.Item):
    product_id = scrapy.Field()          # ASIN
    url = scrapy.Field()                 # 原始请求 URL（重定向前）
    final_url = scrapy.Field()           # 重定向后最终 URL
    redirect_urls = scrapy.Field()       # 重定向链证据
    http_status = scrapy.Field()
    body = scrapy.Field()                # 响应体（RawSavePipeline 会 pop 出去）
    body_sha256 = scrapy.Field()         # 内容哈希（去重键）
    fetched_at = scrapy.Field()          # datetime（UTC）
    snapshot_date = scrapy.Field()       # 路线 B 快照片取时间，路线 A 为 None
    fetched_by = scrapy.Field()          # live / wayback_snapshot / teacher_source
    page_kind = scrapy.Field()           # product / captcha / error / redirect_out
    validated = scrapy.Field()
    attempt_id = scrapy.Field()          # crawl.crawl_attempts.attempt_id
    storage_path = scrapy.Field()        # 落盘文件路径（RawSavePipeline 回填）
    content_bytes = scrapy.Field()       # 落盘文件字节数（gzip）
    content_type = scrapy.Field()
    evidence_id = scrapy.Field()         # crawl.page_evidence.evidence_id
