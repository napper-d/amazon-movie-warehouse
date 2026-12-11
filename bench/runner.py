#!/usr/bin/env python3
"""基准 runner：启动适配器，预热、正式运行、计时并归档结果。

当前先支持单查询、单引擎闭环，例如：

    python bench/runner.py --query B01 --engine sqlite-reference \
        --adapter bench/reference_adapter.py --db data/sample.sqlite \
        --dataset-version 20261202-sample \
        --golden bench/catalog/golden/B01.json

后续可以在同一套流程上扩展为多查询、多引擎。
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import platform
import queue
import sqlite3
import statistics
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from bench.catalog import catalog_by_id, resolve_params  # noqa: E402
from bench.compare import check_golden, result_hash  # noqa: E402
from scripts.config import get_path  # noqa: E402

DEFAULT_DB = REPO_ROOT / "data" / "sample.sqlite"
DEFAULT_CATALOG = REPO_ROOT / "bench" / "catalog" / "queries.yaml"
DEFAULT_ADAPTER = REPO_ROOT / "bench" / "reference_adapter.py"
DEFAULT_RESULTS_DIR = REPO_ROOT / "bench" / "results"
SUMMARY_FIELDS = [
    "engine",
    "query_id",
    "median_ms",
    "min_ms",
    "max_ms",
    "rows",
    "status",
]


class RunnerError(RuntimeError):
    pass


class AdapterProcess:
    """用 JSON Lines 与常驻适配器通信。"""

    def __init__(self, command: list[str], timeout: float) -> None:
        self.command = command
        self.timeout = timeout
        self._lines: queue.Queue[str | None] = queue.Queue()
        self._stderr: deque[str] = deque(maxlen=200)
        self.process = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )
        threading.Thread(target=self._read_stdout, daemon=True).start()
        threading.Thread(target=self._read_stderr, daemon=True).start()

    def _read_stdout(self) -> None:
        assert self.process.stdout is not None
        try:
            for line in self.process.stdout:
                self._lines.put(line)
        finally:
            self._lines.put(None)

    def _read_stderr(self) -> None:
        assert self.process.stderr is not None
        for line in self.process.stderr:
            self._stderr.append(line.rstrip())

    def stderr_tail(self, limit: int = 20) -> str:
        return "\n".join(list(self._stderr)[-limit:])

    def request(
        self, payload: dict[str, Any], timeout: float | None = None
    ) -> dict[str, Any]:
        if self.process.poll() is not None:
            raise RunnerError(
                "适配器已退出。\n" + self.stderr_tail()
            )
        assert self.process.stdin is not None
        try:
            self.process.stdin.write(
                json.dumps(payload, ensure_ascii=False) + "\n"
            )
            self.process.stdin.flush()
        except (BrokenPipeError, OSError, ValueError) as exc:
            raise RunnerError(
                f"写入适配器失败：{exc}\n{self.stderr_tail()}"
            ) from exc

        wait = timeout if timeout is not None else self.timeout
        try:
            line = self._lines.get(timeout=wait)
        except queue.Empty:
            self.terminate()
            raise RunnerError(f"适配器 {wait:.0f} 秒未响应") from None
        if line is None:
            self.terminate()
            raise RunnerError(
                "适配器提前退出。\n" + self.stderr_tail()
            )
        try:
            return json.loads(line)
        except json.JSONDecodeError as exc:
            raise RunnerError(
                f"适配器返回非 JSON：{line[:200]!r}"
            ) from exc

    def terminate(self) -> None:
        if self.process.poll() is None:
            self.process.kill()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass

    def close(self) -> None:
        if self.process.poll() is None:
            try:
                assert self.process.stdin is not None
                self.process.stdin.close()
            except (OSError, ValueError):
                pass
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.terminate()


def display_path(path: Path) -> str:
    """结果中只记录仓库内相对路径，避免泄露本机目录。"""
    try:
        return path.resolve().relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return path.name


def source_dataset_version() -> str:
    for name in ("manifest.json", "manifest.example.json"):
        path = REPO_ROOT / "data" / name
        if path.exists():
            try:
                return json.loads(path.read_text(encoding="utf-8"))[
                    "dataset_version"
                ]
            except (KeyError, json.JSONDecodeError):
                pass
    return "unknown"


def load_params(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    text = raw.strip()
    if text.startswith("{"):
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise RunnerError(f"--params 不是合法 JSON：{exc}") from exc
    candidate = Path(raw)
    try:
        if candidate.exists():
            return json.loads(candidate.read_text(encoding="utf-8-sig"))
    except OSError:
        pass
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise RunnerError(f"--params 不是合法 JSON：{exc}") from exc


def machine_info() -> dict[str, Any]:
    return {
        "cpu": platform.processor() or platform.machine(),
        "cpu_count": os.cpu_count(),
        "ram_gb": None,
        "os": platform.platform(),
        "python": platform.python_version(),
        "sqlite": sqlite3.sqlite_version,
    }


def timed_request(
    adapter: AdapterProcess,
    query_id: str,
    params: dict[str, Any],
    timeout: float,
) -> tuple[dict[str, Any], float]:
    started = time.perf_counter()
    response = adapter.request(
        {"query_id": query_id, "params": params}, timeout=timeout
    )
    wall_ms = (time.perf_counter() - started) * 1000
    if not response.get("ok"):
        error = response.get("error") or {}
        raise RunnerError(
            f"{query_id} 查询失败："
            f"{error.get('code', 'UNKNOWN')} {error.get('message', '')}"
        )
    return response, wall_ms


def validate_rows(
    rows: list[dict[str, Any]], columns: list[str]
) -> None:
    expected = set(columns)
    for index, row in enumerate(rows):
        if set(row) != expected:
            missing = sorted(expected - set(row))
            extra = sorted(set(row) - expected)
            raise RunnerError(
                f"第 {index + 1} 行列名不一致："
                f"缺少 {missing or '无'}，多出 {extra or '无'}"
            )


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def update_summary(path: Path, row: dict[str, Any]) -> None:
    rows: list[dict[str, Any]] = []
    if path.exists():
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            for existing in csv.DictReader(handle):
                if (
                    existing.get("engine") == row["engine"]
                    and existing.get("query_id") == row["query_id"]
                ):
                    continue
                rows.append(existing)
    rows.append(row)
    rows.sort(key=lambda item: (item["engine"], item["query_id"]))

    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=SUMMARY_FIELDS)
        writer.writeheader()
        writer.writerows(rows)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="基准 runner")
    parser.add_argument("--query", required=True, help="查询 ID，例如 B01")
    parser.add_argument("--engine", default="sqlite-reference")
    parser.add_argument("--adapter", type=Path, default=DEFAULT_ADAPTER)
    source_option = parser.add_mutually_exclusive_group()
    source_option.add_argument(
        "--db",
        type=Path,
        default=None,
        help="传给适配器的 SQLite 路径；默认读取 SAMPLE_DB",
    )
    source_option.add_argument(
        "--source-db",
        type=Path,
        help="仅记录数据来源 SQLite 路径，供 PostgreSQL 等独立引擎使用",
    )
    parser.add_argument(
        "--adapter-arg",
        action="append",
        default=None,
        help="额外适配器参数，可重复",
    )
    parser.add_argument("--catalog", type=Path, default=DEFAULT_CATALOG)
    parser.add_argument("--params", help="JSON 字符串或参数 JSON 文件")
    parser.add_argument("--dataset-version", help="结果目录使用的数据版本标签")
    parser.add_argument("--golden", type=Path, help="指定 golden 文件")
    parser.add_argument("--no-golden", action="store_true")
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--warmup", type=int, default=1)
    parser.add_argument("--timeout", type=float, default=600.0)
    parser.add_argument("--tolerance", type=float, default=1e-6)
    parser.add_argument("--results-dir", type=Path, default=DEFAULT_RESULTS_DIR)
    return parser.parse_args()


def run(args: argparse.Namespace) -> int:
    if args.runs < 1:
        raise RunnerError("--runs 必须至少为 1")
    if args.warmup < 0:
        raise RunnerError("--warmup 不能为负数")
    if args.timeout <= 0:
        raise RunnerError("--timeout 必须大于 0")

    catalog_path = args.catalog.resolve()
    if not catalog_path.exists():
        raise RunnerError(f"查询目录不存在：{catalog_path}")
    entries = catalog_by_id(catalog_path)
    entry = entries.get(args.query)
    if entry is None:
        raise RunnerError(f"查询目录中没有 {args.query}")

    params = resolve_params(entry, load_params(args.params))
    columns = list(entry.get("output") or [])
    if not columns:
        raise RunnerError(f"{args.query} 缺少 output 列定义")

    db_path = (args.db or args.source_db or get_path("SAMPLE_DB", DEFAULT_DB)).resolve()
    if not db_path.exists():
        raise RunnerError(f"数据库不存在：{db_path}")

    source_version = source_dataset_version()
    if args.dataset_version:
        dataset_version = args.dataset_version
    elif "sample" in db_path.name.lower():
        dataset_version = f"{source_version}-sample"
    else:
        dataset_version = source_version
    scope = "sample" if dataset_version.endswith("-sample") else "full"

    golden_path: Path | None = None
    if not args.no_golden:
        if args.golden:
            golden_path = args.golden.resolve()
        elif entry.get("golden"):
            golden_path = (catalog_path.parent / entry["golden"]).resolve()
        if golden_path is not None and not golden_path.exists():
            raise RunnerError(f"golden 不存在：{golden_path}")

    adapter_path = args.adapter.resolve()
    if not adapter_path.exists():
        raise RunnerError(f"适配器不存在：{adapter_path}")

    command = [sys.executable, str(adapter_path), "--serve"]
    if args.db is not None:
        command.extend(["--db", str(db_path)])
    command.extend(args.adapter_arg or [])

    try:
        adapter = AdapterProcess(command, args.timeout)
    except OSError as exc:
        raise RunnerError(f"启动适配器失败：{exc}") from exc
    try:
        for index in range(args.warmup):
            timed_request(adapter, args.query, params, args.timeout)
            print(f"预热 {index + 1}/{args.warmup} 完成", file=sys.stderr)

        runs: list[dict[str, Any]] = []
        engine_version = ""
        for index in range(1, args.runs + 1):
            response, wall_ms = timed_request(
                adapter, args.query, params, args.timeout
            )
            rows = response.get("rows") or []
            validate_rows(rows, columns)
            row_count = response.get("row_count", len(rows))
            if row_count != len(rows):
                raise RunnerError(
                    f"{args.query} row_count={row_count} 与实际 {len(rows)} 不一致"
                )
            engine_ms = response.get("engine_ms")
            if not isinstance(engine_ms, (int, float)):
                raise RunnerError(f"{args.query} 响应缺少 engine_ms")
            engine_version = response.get("engine_version") or engine_version
            runs.append(
                {
                    "run": index,
                    "engine_ms": round(float(engine_ms), 3),
                    "wall_ms": round(wall_ms, 3),
                    "rows": len(rows),
                    "result_hash": result_hash(rows, columns),
                }
            )
            print(
                f"运行 {index}/{args.runs}: "
                f"engine_ms={engine_ms:.3f} wall_ms={wall_ms:.3f}",
                file=sys.stderr,
            )

        if not runs:
            raise RunnerError("没有正式运行结果")
        hashes = {item["result_hash"] for item in runs}
        consistent = len(hashes) == 1
        result_rows = runs[0]["rows"]

        golden_result: dict[str, Any] | None = None
        golden_match: bool | None = None
        if golden_path is not None:
            # 重新执行一次会污染计时，因此直接用最后一次 rows 与 golden 对比。
            golden_result = check_golden(
                rows,
                columns,
                golden_path,
                tolerance=args.tolerance,
            )
            golden_match = bool(golden_result["equal"])

        if not consistent:
            status = "inconsistent"
        elif golden_result is not None and not golden_result["equal"]:
            status = "golden_mismatch"
        else:
            status = "ok"

        engine_ms_values = [item["engine_ms"] for item in runs]
        wall_values = [item["wall_ms"] for item in runs]
        summary = {
            "median_ms": round(statistics.median(engine_ms_values), 3),
            "min_ms": round(min(engine_ms_values), 3),
            "max_ms": round(max(engine_ms_values), 3),
            "rows": result_rows,
            "status": status,
            "consistent": consistent,
            "result_hash": runs[0]["result_hash"],
            "golden_match": golden_match,
        }
        payload = {
            "dataset_version": dataset_version,
            "source_dataset_version": source_version,
            "dataset_scope": scope,
            "source_db": display_path(db_path),
            "engine": args.engine,
            "engine_version": engine_version,
            "query_id": args.query,
            "params": params,
            "runs": runs,
            "summary": summary,
            "wall_summary": {
                "median_ms": round(statistics.median(wall_values), 3),
                "min_ms": round(min(wall_values), 3),
                "max_ms": round(max(wall_values), 3),
            },
            "golden": (
                {
                    "path": display_path(golden_path),
                    "match": golden_result["equal"],
                    "row_count": golden_result.get("golden_row_count"),
                    "result_hash": golden_result.get("result_hash"),
                    "golden_hash": golden_result.get("golden_hash"),
                    "message": golden_result.get("message"),
                }
                if golden_result is not None and golden_path is not None
                else None
            ),
            "machine": machine_info(),
            "cache": "warm",
            "notes": "sample database smoke run" if scope == "sample" else "",
        }

        results_dir = args.results_dir.resolve()
        result_path = (
            results_dir / dataset_version / args.engine / f"{args.query}.json"
        )
        summary_path = results_dir / dataset_version / "summary.csv"
        write_json(result_path, payload)
        update_summary(
            summary_path,
            {
                "engine": args.engine,
                "query_id": args.query,
                "median_ms": f"{summary['median_ms']:.3f}",
                "min_ms": f"{summary['min_ms']:.3f}",
                "max_ms": f"{summary['max_ms']:.3f}",
                "rows": summary["rows"],
                "status": status,
            },
        )

        print(f"{args.engine} {args.query}: {status}")
        print(
            f"  rows={summary['rows']} "
            f"engine_ms median={summary['median_ms']:.3f} "
            f"min={summary['min_ms']:.3f} max={summary['max_ms']:.3f}"
        )
        if golden_result is not None:
            print(
                f"  golden={'match' if golden_match else 'mismatch'} "
                f"({golden_result.get('message', '')})"
            )
        print(f"  结果：{result_path}")
        print(f"  汇总：{summary_path}")
        return 0 if status == "ok" else 1
    finally:
        adapter.close()


def main() -> int:
    args = parse_args()
    try:
        return run(args)
    except (RunnerError, ValueError, OSError) as exc:
        print(f"runner 失败：{exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("已中断", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
