#!/usr/bin/env python3
"""UI 实时桥接：把前端的查询请求转发给各引擎适配器。

只监听回环地址，不对外暴露。协议与 `bench/base_adapter.py` 一致，
每个引擎保持一个常驻适配器子进程，避免每次点击都冷启动。

用法：
    python ui/server.py
    python ui/server.py --port 8787

环境变量：
    UI_BRIDGE_PORT          监听端口，默认 8787
    DATASET_VERSION         展示用数据版本，未配置时显示未知批次
    DISTRIBUTED_ADAPTER_CMD 分布式适配器命令（例如 docker exec -i 容器名 ...），
                            未设置时分布式引擎显示“未连接”
"""
from __future__ import annotations

import argparse
import json
import os
import queue
import shlex
import socket
import sqlite3
from contextlib import closing
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from bench.catalog import catalog_by_id  # noqa: E402
from scripts.config import load_dotenv, get_path  # noqa: E402

load_dotenv()

if os.environ.get("UI_POSTGRES_HOST"):
    from psycopg.conninfo import make_conninfo
    os.environ["RELATIONAL_DSN"] = make_conninfo(
        os.environ["RELATIONAL_DSN"], host=os.environ["UI_POSTGRES_HOST"], port=5432
    )

CATALOG = catalog_by_id(REPO_ROOT / "bench/catalog/queries.yaml")
UI_ENGINES = ("relational", "distributed", "graph")
DATASET_VERSION = os.environ.get("DATASET_VERSION", "未知批次")
REQUEST_TIMEOUT = float(os.environ.get("UI_BRIDGE_TIMEOUT", "180"))


def _stderr_tail(lines: list[str], limit: int = 6) -> str:
    return "\n".join(line for line in lines[-limit:] if line.strip())


class AdapterCrashed(RuntimeError):
    """适配器进程退出或超时。"""


class AdapterProcess:
    """一个常驻的 JSON Lines 适配器子进程。"""

    def __init__(self, key: str, argv: list[str]):
        self.key = key
        self.argv = argv
        self.proc: subprocess.Popen[str] | None = None
        self.lines: queue.Queue[str | None] = queue.Queue()
        self.stderr_lines: list[str] = []
        self.lock = threading.Lock()
        self.engine_version = ""

    # -- 生命周期 -----------------------------------------------------
    def _start(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            return
        self.lines = queue.Queue()
        self.stderr_lines = []
        try:
            self.proc = subprocess.Popen(
                self.argv,
                cwd=str(REPO_ROOT),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
            )
        except OSError as exc:
            raise AdapterCrashed(f"无法启动适配器：{exc}") from exc

        proc = self.proc
        lines = self.lines
        stderr_lines = self.stderr_lines

        def read_stdout() -> None:
            assert proc.stdout is not None
            for line in proc.stdout:
                lines.put(line)
            lines.put(None)

        def read_stderr() -> None:
            assert proc.stderr is not None
            for line in proc.stderr:
                stderr_lines.append(line.rstrip())
                del stderr_lines[:-40]

        threading.Thread(target=read_stdout, daemon=True).start()
        threading.Thread(target=read_stderr, daemon=True).start()

    def stop(self) -> None:
        proc = self.proc
        self.proc = None
        if proc is None:
            return
        try:
            if proc.stdin is not None:
                proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()

    # -- 请求 ---------------------------------------------------------
    def request(self, payload: dict[str, Any], timeout: float = REQUEST_TIMEOUT) -> dict[str, Any]:
        if payload.get("query_id") == "D04" and payload.get("params", {}).get("deep") is True:
            timeout = max(timeout, 360)
        with self.lock:
            self._start()
            assert self.proc is not None and self.proc.stdin is not None
            try:
                self.proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
                self.proc.stdin.flush()
            except (BrokenPipeError, OSError) as exc:
                self.stop()
                raise AdapterCrashed(f"适配器写入失败：{exc}") from exc

            try:
                line = self.lines.get(timeout=timeout)
            except queue.Empty:
                self.stop()
                raise AdapterCrashed(f"适配器 {timeout:.0f}s 内无响应，已重启") from None

            if line is None:
                tail = _stderr_tail(self.stderr_lines)
                self.stop()
                raise AdapterCrashed(f"适配器已退出。{tail}".strip())

            try:
                response = json.loads(line)
            except json.JSONDecodeError as exc:
                self.stop()
                raise AdapterCrashed(f"适配器返回非 JSON：{line[:200]}") from exc

            if response.get("engine_version"):
                self.engine_version = str(response["engine_version"])
            return response


# -- 健康检查 ---------------------------------------------------------
def _parse_dsn(dsn: str) -> tuple[str, int]:
    if "://" in dsn:
        parsed = urlparse(dsn)
        return parsed.hostname or "127.0.0.1", parsed.port or 5432
    parts = dict(item.split("=", 1) for item in dsn.split() if "=" in item)
    return parts.get("host", "127.0.0.1"), int(parts.get("port", "5432"))


def _tcp_ok(host: str, port: int, timeout: float = 1.5) -> tuple[bool, str]:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True, f"{host}:{port} 可达"
    except OSError as exc:
        return False, f"{host}:{port} 不可达（{exc.__class__.__name__}）"


def engine_health() -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}

    dsn = os.environ.get("RELATIONAL_DSN", "")
    if dsn:
        host, port = _parse_dsn(dsn)
        ok, detail = _tcp_ok(host, port)
        result["relational"] = {"status": "connected" if ok else "not_connected", "detail": detail}
    else:
        result["relational"] = {"status": "not_connected", "detail": "缺少 RELATIONAL_DSN"}

    uri = os.environ.get("NEO4J_URI", "")
    if uri:
        parsed = urlparse(uri)
        ok, detail = _tcp_ok(parsed.hostname or "127.0.0.1", parsed.port or 7687)
        result["graph"] = {"status": "connected" if ok else "not_connected", "detail": detail}
    else:
        result["graph"] = {"status": "not_connected", "detail": "缺少 NEO4J_URI"}

    if os.environ.get("DISTRIBUTED_ADAPTER_CMD"):
        result["distributed"] = {
            "status": "configured",
            "detail": "已配置外部适配器命令，首次运行会启动",
        }
    else:
        result["distributed"] = {
            "status": "not_connected",
            "detail": "未配置 DISTRIBUTED_ADAPTER_CMD",
        }
    return result


# -- 适配器注册 -------------------------------------------------------
def build_adapters() -> dict[str, AdapterProcess]:
    python = sys.executable
    relational_scope = os.environ.get("RELATIONAL_SCOPE", "sample")
    adapters = {
        "relational": AdapterProcess(
            "relational",
            [
                python,
                str(REPO_ROOT / "warehouse/relational/adapter.py"),
                "--serve",
                "--scope",
                relational_scope,
            ],
        ),
        "graph": AdapterProcess(
            "graph", [python, str(REPO_ROOT / "warehouse/graph/adapter.py"), "--serve"]
        ),
    }
    distributed_cmd = os.environ.get("DISTRIBUTED_ADAPTER_CMD", "").strip()
    if distributed_cmd:
        adapters["distributed"] = AdapterProcess("distributed", shlex.split(distributed_cmd))
    return adapters


ADAPTERS = build_adapters()


def run_query(query_id: str, params: dict[str, Any], engines: list[str]) -> dict[str, Any]:
    entry = CATALOG.get(query_id)
    if entry is None:
        raise KeyError(f"未知查询 {query_id}")

    stores = set(entry.get("stores") or [])
    if query_id == "S01" and str(params.get("entity_id", "")).strip().startswith("tt"):
        params = {"tconst": params["entity_id"].strip(), "entity_id": None}
    if any(key in params and not 1 <= int(params[key]) <= 1000 for key in ("top_n", "limit")):
        raise ValueError("返回条数应为 1 到 1000")
    if params.get("granularity", "month") not in (["month", "quarter", "weekday"] if query_id == "T01" else ["month", "quarter"]):
        raise ValueError("无效的时间粒度")
    if not 0 <= float(params.get("min_rating", 0)) <= 5 or not 0 <= float(params.get("min_positive", 0)) <= 100:
        raise ValueError("均分应在 0 到 5 之间，好评率应在 0 到 100 之间")
    if any(float(params.get(key, 0)) < 0 for key in ("min_versions", "min_reviews", "min_collaborations")):
        raise ValueError("数量不能为负数")
    if int(params.get("year_from", 0)) > int(params.get("year_to", 9999)):
        raise ValueError("起始年份不能晚于结束年份")
    if not all(isinstance(e, str) and e in UI_ENGINES for e in engines) or len(engines) > 3:
        raise ValueError("引擎参数无效")

    def run_one(engine: str) -> tuple[str, dict[str, Any]]:
        if engine not in UI_ENGINES:
            return engine, {"status": "unsupported", "reason": "未知引擎"}
        if engine not in stores:
            return engine, {
                "status": "unsupported",
                "reason": f"{query_id} 不在 {engine} 的契约范围内",
            }
        adapter = ADAPTERS.get(engine)
        if adapter is None:
            return engine, {
                "status": "not_connected",
                "reason": "分布式适配器未配置（设置 DISTRIBUTED_ADAPTER_CMD）",
            }

        started = time.perf_counter()
        try:
            response = adapter.request({"query_id": query_id, "params": params})
        except AdapterCrashed as exc:
            return engine, {"status": "error", "reason": str(exc)}
        wall_ms = round((time.perf_counter() - started) * 1000, 3)

        if not response.get("ok"):
            error = response.get("error") or {}
            return engine, {
                "status": "error",
                "reason": error.get("message") or "查询失败",
            }

        return engine, {
            "status": "ok",
            "rows": response.get("rows") or [],
            "row_count": response.get("row_count", len(response.get("rows") or [])),
            "engine_ms": response.get("engine_ms"),
            "wall_ms": wall_ms,
            "engine_version": response.get("engine_version", ""),
        }

    results: dict[str, dict[str, Any]] = {}
    if len(engines) <= 1:
        for engine in engines:
            key, value = run_one(engine)
            results[key] = value
    else:
        # 三个引擎互不依赖，并行执行，界面等待时间取决于最慢的引擎。
        with ThreadPoolExecutor(max_workers=len(engines)) as pool:
            for key, value in pool.map(run_one, engines):
                results[key] = value

    return {
        "query_id": query_id,
        "dataset_version": DATASET_VERSION,
        "engines": results,
    }


def source_info():
    """Read package metadata only. Never substitute it for engine query results."""
    try:
        path = get_path("MOVIE_DATA_DB")
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            metadata = dict(db.execute("SELECT * FROM metadata"))
            genres = [{"value": key, "label": name} for key, name in
                      db.execute("SELECT genre_id, name_zh FROM genre_dim ORDER BY genre_id")]
            return {"genres": genres, "metadata": {
                k: metadata.get(k) for k in ("source_rows", "review_rows", "review_identity",
                    "generated_at", "product_classification", "movie_graph", "review_clean")
            }}
    except (KeyError, sqlite3.Error, OSError, ValueError):
        return {"genres": [], "metadata": {}}


class Handler(SimpleHTTPRequestHandler):
    server_version = "MovieDWBridge/1.0"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(REPO_ROOT / "ui/dist"), **kwargs)

    def list_directory(self, path):
        self.send_error(404)

    def do_HEAD(self):
        if os.environ.get("UI_SERVE_DIST") == "1":
            return super().do_HEAD()
        self.send_error(404)

    def log_message(self, fmt: str, *args: Any) -> None:
        sys.stderr.write("[bridge] " + fmt % args + "\n")

    def _send(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/api/health":
            self._send(
                200,
                {
                    "ok": True,
                    "dataset_version": DATASET_VERSION,
                    "engines": engine_health(),
                    "source": source_info(),
                    "core": [q for q, e in CATALOG.items() if e.get("tier") == "core"],
                    "adapters": {
                        key: {
                            "running": proc.proc is not None and proc.proc.poll() is None,
                            "engine_version": proc.engine_version,
                        }
                        for key, proc in ADAPTERS.items()
                    },
                },
            )
            return
        if self.path.startswith("/api/templates/"):
            qid = self.path.split("/")[-1]
            if qid not in CATALOG:
                self._send(404, {"error": "未知查询"})
                return
            templates = {}
            for engine in UI_ENGINES:
                ext = ".cypher" if engine == "graph" else ".sql"
                folder = REPO_ROOT / "warehouse" / engine / "queries"
                for path in sorted(folder.glob(qid + "*" + ext)):
                    templates[engine + path.stem[len(qid):]] = path.read_text(encoding="utf-8")
            self._send(200, templates)
            return
        if self.path == "/api/catalog":
            self._send(
                200,
                {
                    "queries": [
                        {
                            "id": entry["id"],
                            "title": entry.get("title", ""),
                            "stores": entry.get("stores") or [],
                            "tier": entry.get("tier", ""),
                        }
                        for entry in CATALOG.values()
                    ]
                },
            )
            return
        if os.environ.get("UI_SERVE_DIST") == "1" and not self.path.startswith("/api/"):
            return super().do_GET()
        self._send(404, {"ok": False, "error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        if self.path != "/api/run":
            self._send(404, {"ok": False, "error": "not found"})
            return
        length = int(self.headers.get("Content-Length", "0"))
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            self._send(400, {"ok": False, "error": "请求体不是 JSON"})
            return

        query_id = str(body.get("query_id", ""))
        params = body.get("params") or {}
        engines = body.get("engines") or list(UI_ENGINES)
        if not isinstance(params, dict) or not isinstance(engines, list):
            self._send(400, {"ok": False, "error": "params/engines 类型错误"})
            return

        try:
            payload = run_query(query_id, params, engines)
        except (ValueError, TypeError) as exc:
            self._send(400, {"error": str(exc)})
            return
        except KeyError as exc:
            self._send(404, {"ok": False, "error": str(exc)})
            return
        except Exception as exc:  # noqa: BLE001
            self._send(500, {"ok": False, "error": f"{exc.__class__.__name__}: {exc}"})
            return
        self._send(200, payload)


def main() -> int:
    parser = argparse.ArgumentParser(description="UI 实时桥接服务")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=int(os.environ.get("UI_BRIDGE_PORT", "8787")))
    args = parser.parse_args()

    load_dotenv()
    global DATASET_VERSION
    DATASET_VERSION = os.environ.get("DATASET_VERSION", DATASET_VERSION)

    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"[bridge] listening on http://{args.host}:{args.port}", file=sys.stderr)
    print(f"[bridge] dataset={DATASET_VERSION} adapters={sorted(ADAPTERS)}", file=sys.stderr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        for proc in ADAPTERS.values():
            proc.stop()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
