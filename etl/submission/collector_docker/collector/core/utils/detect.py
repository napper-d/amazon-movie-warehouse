"""HTTP 200 响应的页面种类判定。

作业说明任务 2 明确要求："HTTP 200 的验证页或错误页不得标记为产品页面采集成功"。
这里用特征字符串做启发式识别，属于雏形阶段；阶段 2 的小批量测试中有真实
验证页 / 错误页样本后，应扩充并升版 marker 列表（同时更新 resolver_version）。
"""

from __future__ import annotations

# 人机验证 / 限流拦截页特征（小写匹配）
_CAPTCHA_MARKERS = (
    b"/errors_page/validatecaptcha",
    b"captcha-delivery",
    b"awswaf",
    b"enter the characters you see below",
    b"type the characters you see below",
    b"robot check",
)

# 商品不可访问 / 错误页特征（小写匹配）
_ERROR_MARKERS = (
    b"this title isn't available",
    b"sorry! we couldn't find that page",
)


def classify(response) -> tuple[str, str]:
    """返回 (page_kind, marker)。

    page_kind 取值：
      product       正常产品页面（可信）
      captcha       人机验证 / 拦截页
      error         错误页（如商品下架提示）
      redirect_out  重定向后页面不含目标 ASIN（跨页迹象）
    marker 是命中的特征文本，用于 last_error / notes 记录。
    """
    result = inspect(response)
    return result["page_kind"], result["reason"]


def inspect(response) -> dict:
    # Reuse the acquisition-only identity checks already exercised by local imports.
    from collector.core.utils.snapshot import inspect_local_html
    result = inspect_local_html(bytes(response.body), str(response.meta.get("asin", "")), response.status,
                                final_url=response.url)
    browser = response.meta.get("browser_capture", {})
    if browser.get("main_document_finished") is False and result["page_kind"] not in ("blocked", "login"):
        result.update(outcome="timeout", queue_status="timeout_error", reason="main_document_not_completed")
    return result
