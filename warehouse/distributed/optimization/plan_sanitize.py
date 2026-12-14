"""执行计划脱敏工具。

Spark 的 FileScan 节点会把物理文件路径打进执行计划，例如：

    Location: InMemoryFileIndex(1 paths)[file:/C:/dev/amazon-movie-warehouse/...]

直接把计划写进仓库会泄露开发者的本机目录结构。本模块把这类路径统一
替换成占位符，保留可读性，不改变任何测量数据。

设计要点：
  1. 先处理 `file:/...` / `file:///...` 这类 URI，避免盘符正则从
     `file:` 的字母 `e` 处误匹配（会留下 `fil` 残片）；
  2. 盘符正则加负向后顾，要求前面不是字母数字，防止从单词中间切；
  3. 兜底替换任何残留的盘符路径。
"""
from __future__ import annotations

import re
from pathlib import Path

# file: URI（含 file:///），整体吞掉，直到遇到分隔符
_FILE_URI = re.compile(r"file:/{1,3}[^\s,\]\"]*")

# 盘符路径：要求前面不是字母/数字/下划线，避免匹配 "file:/C:/..." 的 e:/
_DRIVE_PATH = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z]:[/\\][^\s,\]\"]*")

# UNC 路径：\\server\share\...
_UNC_PATH = re.compile(r"\\\\[^\s,\]\"]+")


def sanitize_text(
    text: str,
    *,
    data_root: Path | None = None,
    repo_root: Path | None = None,
) -> str:
    """把文本里的本机路径替换成占位符。

    data_root / repo_root 给定时，会先把它们替换成有意义的占位符
    （<DATA_ROOT> / <REPO_ROOT>），其余路径统一为 <LOCAL_PATH>。
    """
    result = text

    if data_root is not None:
        root = Path(data_root).as_posix()
        result = result.replace(f"file:///{root}", "<DATA_ROOT>")
        result = result.replace(root, "<DATA_ROOT>")

    if repo_root is not None:
        root = Path(repo_root).as_posix()
        result = result.replace(f"file:///{root}", "<REPO_ROOT>")
        result = result.replace(root, "<REPO_ROOT>")

    # 剩余的 file: URI（例如指向 <LOCAL_PATH> 之外的绝对路径）
    result = _FILE_URI.sub("<DATA_PATH>", result)

    # 剩余盘符路径
    result = _DRIVE_PATH.sub("<LOCAL_PATH>", result)

    # UNC 路径
    result = _UNC_PATH.sub("<LOCAL_PATH>", result)

    return result


def find_absolute_paths(text: str) -> list[str]:
    """列出文本中残留的绝对路径，用于自检。"""
    found: list[str] = []
    for pattern in (_FILE_URI, _DRIVE_PATH, _UNC_PATH):
        found.extend(match.group(0) for match in pattern.finditer(text))
    return found
