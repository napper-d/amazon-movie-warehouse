"""ASIN → 候选产品页 URL 构造。

作业说明官方示例链接格式为 amazon.com/dp/<ASIN>。路线 B（Wayback 等历史快照）
启用后，只需在这里补一个 snapshot 前缀函数，URL 逻辑其他部分不变。
"""

from urllib.parse import quote, urlparse


def build_candidate_url(asin: str, base_url: str) -> str:
    return f"{base_url.rstrip('/')}/dp/{quote(asin.strip().upper())}/"


def base_host(base_url: str) -> str:
    """从 base_url 提取主机名，给 spider 的 allowed_domains 用。"""
    return urlparse(base_url).netloc.lower() or "amazon.com"
