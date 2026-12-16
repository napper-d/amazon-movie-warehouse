"""
Task 2 采集器核心配置。

设计依据：
- task2_page_collection/Scrapy采集器搭建规划.md 第 4 节（作业说明采集要求的逐条落地）
- task2_page_collection/Task2_操作指引.md 第 3.3 节（crawl.* 表结构）
- 数据存储与管理_ETL作业说明.docx 任务 2（Scrapy、断点续跑、缓存、限速、有上限重试）

配置优先级：本文件默认值 < config/crawl_settings.local.yaml < 环境变量 / .env
"""

import os
from pathlib import Path

# ------------------------------------------------------------------
# 路径定位
# settings.py 位于 task2_page_collection/scrapy/amazon_pages/amazon_pages/settings.py
# parents[3] 即 task2_page_collection/
# ------------------------------------------------------------------
_TASK2_ROOT = Path(__file__).resolve().parents[3]
_SCRAPY_DIR = _TASK2_ROOT / "scrapy"

BOT_NAME = "amazon_pages"

# Optional platform.platform() can invoke Windows WMI and abort Scrapy startup.
# Keep dependency versions; omit only that optional hardware/OS description.
from scrapy.settings.default_settings import LOG_VERSIONS as _DEFAULT_LOG_VERSIONS
LOG_VERSIONS = [name for name in _DEFAULT_LOG_VERSIONS if name.lower() != 'platform']

SPIDER_MODULES = ["amazon_pages.spiders"]
NEWSPIDER_MODULE = "amazon_pages.spiders"

# ------------------------------------------------------------------
# 合规与礼貌性参数（作业说明任务 2 的硬性要求）
# ------------------------------------------------------------------
# robots.txt 禁止路径不抓（作业说明："配置 robots.txt 处理"）
ROBOTSTXT_OBEY = True

# 限速与并发：起步保守值；小批量测试通过后可在 yaml 中调整
DOWNLOAD_DELAY = 10.0
DOWNLOAD_DELAY_JITTER = 0
CONCURRENT_REQUESTS = 1
CONCURRENT_REQUESTS_PER_DOMAIN = 1

# 自适应限速（作业说明参考资料 [3] AutoThrottle）
AUTOTHROTTLE_ENABLED = True
AUTOTHROTTLE_START_DELAY = 10.0
AUTOTHROTTLE_MAX_DELAY = 120.0
AUTOTHROTTLE_TARGET_CONCURRENCY = 0.5
AUTOTHROTTLE_DEBUG = False

# 有上限的重试：404 属确定性结果，不列入重试
RETRY_ENABLED = False
RETRY_TIMES = 3
RETRY_HTTP_CODES = [408, 429, 500, 502, 503, 504]
DOWNLOAD_TIMEOUT = 45

# HTTP 状态处理：404 等 4xx 进 errback 记为 http_404；HTTP 200 的验证页/错误页
# 由 detect.classify 识别，（作业说明：不得标记为成功）
HTTPERROR_ALLOWED_CODES = []
HTTPERROR_ALLOW_ALL = True
DOWNLOAD_MAXSIZE = 0
DOWNLOAD_WARNSIZE = 4 * 1024 * 1024

# Fixed browser-format UA. Version derived from locally installed Chrome;
# this does not imply Scrapy executes JavaScript or is an actual browser.
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/156.0.0.0 Safari/537.36"
HW1_UA_SOURCE = "browser-format UA derived from installed chrome.exe 156.0.8078.47; not copied from navigator.userAgent"
DEFAULT_REQUEST_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}
ROBOTSTXT_PARSER = "scrapy.robotstxt.ProtegoRobotParser"

TELNETCONSOLE_ENABLED = False
REMOTE_CONTROL_ENABLED = False
LOG_LEVEL = "INFO"
REDIRECT_ENABLED = True
REDIRECT_MAX_TIMES = 3
COOKIES_ENABLED = False

# 响应体缓存默认关（"缓存"能力：开发期重跑可在 yaml 中临时开启）
HTTPCACHE_ENABLED = False
HTTPCACHE_STORAGE = "scrapy.extensions.httpcache.FilesystemCacheStorage"
HTTPCACHE_POLICY = "scrapy.extensions.httpcache.DummyPolicy"
HTTPCACHE_DIR = "httpcache"
HTTPCACHE_EXPIRATION_SECS = 0

# Single-page callbacks save both successful and failed responses and commit
# evidence/attempt/queue together. Legacy success-only pipelines are bypassed.
ITEM_PIPELINES = {}
DOWNLOADER_MIDDLEWARES = {
    "amazon_pages.middlewares.PilotTrafficMiddleware": 950,
    "amazon_pages.browser.SeleniumTransport": 980,
    # Decode before capture, and capture before RedirectMiddleware consumes 3xx.
    "scrapy.downloadermiddlewares.httpcompression.HttpCompressionMiddleware": 960,
}

REQUEST_FINGERPRINTER_IMPLEMENTATION = "2.7"
TWISTED_REACTOR = "twisted.internet.asyncioreactor.AsyncioSelectorReactor"

# ------------------------------------------------------------------
# hw1 项目参数
# ------------------------------------------------------------------
HW1_TASK2_ROOT = str(_TASK2_ROOT)
# 页面证据落盘目录（HTML gzip 压缩；DB 只存指针）
HW1_PAGES_DIR = str(_TASK2_ROOT / "pages" / "raw")
HW1_PILOT_DIR = str(_TASK2_ROOT / "output" / "stage3")
HW1_SELENIUM_ENABLED = True
HW1_EXECUTION_MODE = 'serial'
HW1_BROWSER_HEADLESS = True
HW1_BROWSER_NO_SANDBOX = True  # Compatibility with this restricted Windows automation host.
HW1_CHROME_BINARY = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
HW1_CHROMEDRIVER = ""
HW1_SELENIUM_CACHE = str(_TASK2_ROOT / "output/selenium_cache")
HW1_BROWSER_PROFILE = str(_TASK2_ROOT / "output/browser_profile")
HW1_AMAZONCAPTCHA_ENABLED = False
HW1_AMAZONCAPTCHA_MAX_OPERATIONS_PER_WORKER = 1
HW1_CONTINUE_ONCE = False
HW1_PAGE_CONDITION_VERSION = 'page-conditions-v1'
HW1_CONTINUE_AUTOMATIC_CLICK = True
HW1_REVIEWED_RETRY_ATTEMPT = 0
HW1_MANUAL_WAIT_SECONDS = 0
HW1_BROWSER_IMAGES = False
HW1_BROWSER_DISABLE_QUIC = False
# collect() waits for the top-frame HTTP document's loadingFinished and saves
# its real response body. Do not also wait for DOMContentLoaded/deferred assets.
HW1_BROWSER_PAGE_LOAD_STRATEGY = "none"
HW1_BROWSER_COMMAND_TIMEOUT = 60
HW1_BROWSER_SCRIPT_TIMEOUT = 15
HW1_ATOMIC_WRITE_VERSION = "bounded-replace-win-shared-v2"
HW1_TRANSIENT_RETRIES = 1
HW1_RETRY_DELAY = 30
# 历史快照暂存区（manifest.csv + 快照文件），路线 B 使用
HW1_SNAPSHOT_DIR = str(_TASK2_ROOT / "snapshots")
HW1_BATCH_SIZE = 500
HW1_MAX_ATTEMPTS = 5
# fetching 状态超过该分钟数自动回 pending（断点续跑兜底）
HW1_FETCH_STALE_MINUTES = 120
HW1_BASE_URL = "https://www.amazon.com"
HW1_RESOLVER_VERSION = "t2-r0.1"
HW1_IDENTITY_VERSION = "prime-video-v4"
HW1_ROBOTS_TRANSIENT_RETRIES = 1

# ------------------------------------------------------------------
# 数据库连接（真实值放 .env；不得提交）
# ------------------------------------------------------------------
HW1_DB_DSN = ""
HW1_DB_HOST = "localhost"
HW1_DB_PORT = "5432"
HW1_DB_NAME = "hw1"
HW1_DB_USER = ""
HW1_DB_PASSWORD = ""


# ------------------------------------------------------------------
# 配置叠加层：.env -> yaml 覆盖同名大写默认值
# ------------------------------------------------------------------
def _load_env_file(path: Path) -> None:
    """极简 .env 读取：KEY=VALUE，已存在环境变量优先。"""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip())


def _load_yaml_overrides(path: Path) -> None:
    """yaml 中的大写键覆盖 settings 默认值，例如 DOWNLOAD_DELAY: 1.0。"""
    if not path.exists():
        return
    import yaml  # scrapy 已依赖 PyYAML

    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    for key, value in data.items():
        if isinstance(key, str) and key.isupper() and value is not None:
            globals()[key] = value


_load_env_file(Path(os.getenv("HW1_ENV_FILE") or (_SCRAPY_DIR / ".env")))
_load_yaml_overrides(_SCRAPY_DIR / "config" / "crawl_settings.local.yaml")

# .env 只写入 os.environ；这里把数据库相关配置同步回模块变量
for _key in (
    "HW1_DB_DSN",
    "HW1_DB_HOST",
    "HW1_DB_PORT",
    "HW1_DB_NAME",
    "HW1_DB_USER",
    "HW1_DB_PASSWORD",
):
    _value = os.getenv(_key)
    if _value:
        globals()[_key] = _value
