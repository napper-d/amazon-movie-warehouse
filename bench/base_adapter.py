"""适配器基类。

子类只需实现 connect / execute / close；本模块负责 JSON Lines 协议、
engine_ms 计时与异常包装。
"""
from __future__ import annotations

import json
import sys
import time
import traceback


class Adapter:
    engine = "base"

    def connect(self) -> None:
        """建立连接或会话，只调用一次。"""

    def execute(self, query_id: str, params: dict) -> list[dict]:
        """执行查询，返回对象数组；列名与查询目录一致。"""
        raise NotImplementedError

    def close(self) -> None:
        """释放连接。"""


def _configure_utf8(stream) -> None:
    """确保 JSON Lines 与日志按 UTF-8 输出，避免 Windows 默认代码页乱码。"""
    reconfigure = getattr(stream, "reconfigure", None)
    if reconfigure is None:
        return
    try:
        reconfigure(encoding="utf-8")
    except (OSError, ValueError):
        pass


def serve(adapter: Adapter, stdin=None, stdout=None, stderr=None) -> None:
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    stderr = stderr or sys.stderr
    _configure_utf8(stdout)
    _configure_utf8(stderr)
    adapter.connect()
    try:
        for line in stdin:
            line = line.strip()
            if not line:
                continue
            request = json.loads(line)
            query_id = request.get("query_id")
            started = time.perf_counter()
            try:
                rows = adapter.execute(query_id, request.get("params") or {})
                elapsed = (time.perf_counter() - started) * 1000
                response = {
                    "ok": True,
                    "query_id": query_id,
                    "engine": adapter.engine,
                    "engine_version": getattr(adapter, "engine_version", ""),
                    "rows": rows,
                    "row_count": len(rows),
                    "engine_ms": round(elapsed, 3),
                    "notes": "",
                }
            except Exception as exc:  # noqa: BLE001
                traceback.print_exc(file=stderr)
                response = {
                    "ok": False,
                    "query_id": query_id,
                    "engine": adapter.engine,
                    "engine_version": getattr(adapter, "engine_version", ""),
                    "error": {"code": "QUERY_FAILED", "message": str(exc)},
                }
            stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            stdout.flush()
    finally:
        adapter.close()
