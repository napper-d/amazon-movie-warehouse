"""流式 SHA-256 计算：响应体、文件均可；DB 侧存 digest 二进制（bytea）。"""

import hashlib
from collections.abc import Iterator
from pathlib import Path

CHUNK_SIZE = 1 << 20  # 1 MiB


def sha256_bytes(data: bytes) -> bytes:
    """完整响应体的 digest（bytes，对应 page_evidence.content_sha256 bytea）。"""
    return hashlib.sha256(data).digest()


def sha256_steps(chunks: Iterator[bytes]) -> bytes:
    """流式 digest：逐块喂入，边成长边算，避免把大文件整读进内存。"""
    h = hashlib.sha256()
    for chunk in chunks:
        h.update(chunk)
    return h.digest()


def sha256_file(path: Path) -> bytes:
    with path.open("rb") as fh:
        return sha256_steps(iter(lambda: fh.read(CHUNK_SIZE), b""))


def sha256_hex(data: bytes) -> str:
    """16 进制字符串，用于日志与报告；入库用 sha256_bytes。"""
    return hashlib.sha256(data).hexdigest()
