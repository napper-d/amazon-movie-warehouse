#!/usr/bin/env python3
"""SQLite 参考适配器。

R1 的参考实现，用于验证查询协议、runner 与结果归档；不是 R2 的关系型
数仓实现。按 query_id 从 `bench/catalog/reference/` 加载参考 SQL，并复用
查询目录中的默认参数与输出列。

用法：
    python bench/reference_adapter.py --serve --db data/sample.sqlite
    python bench/reference_adapter.py --once --query B01 --db data/sample.sqlite
"""
from __future__ import annotations

import argparse
import io
import json
import sqlite3
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from bench.base_adapter import Adapter, serve  # noqa: E402
from bench.catalog import catalog_by_id, resolve_params, sql_params  # noqa: E402
from scripts.config import get_path  # noqa: E402

DEFAULT_DB = REPO_ROOT / "data" / "sample.sqlite"
DEFAULT_CATALOG = REPO_ROOT / "bench" / "catalog" / "queries.yaml"


class SQLiteReferenceAdapter(Adapter):
    engine = "sqlite-reference"

    def __init__(self, db_path: Path, catalog_path: Path) -> None:
        self.db_path = db_path
        self.catalog_path = catalog_path
        self.catalog_dir = catalog_path.parent
        self.entries = catalog_by_id(catalog_path)
        self._sql_cache: dict[str, str] = {}
        self.connection: sqlite3.Connection | None = None
        self.engine_version = ""

    def connect(self) -> None:
        if not self.db_path.exists():
            raise FileNotFoundError(f"数据库不存在：{self.db_path}")
        uri = f"{self.db_path.as_uri()}?mode=ro"
        self.connection = sqlite3.connect(uri, uri=True)
        self.connection.row_factory = sqlite3.Row
        self.engine_version = f"SQLite {sqlite3.sqlite_version}"

    def _load_sql(self, query_id: str, entry: dict[str, Any]) -> str:
        if query_id not in self._sql_cache:
            reference = entry.get("reference")
            if not reference:
                raise ValueError(f"{query_id} 没有 reference SQL")
            path = self.catalog_dir / reference
            self._sql_cache[query_id] = path.read_text(encoding="utf-8")
        return self._sql_cache[query_id]

    def execute(self, query_id: str, params: dict) -> list[dict]:
        if self.connection is None:
            raise RuntimeError("适配器尚未连接")
        entry = self.entries.get(query_id)
        if entry is None:
            raise ValueError(f"查询目录中没有 {query_id}")

        resolved = resolve_params(entry, params)
        sql = self._load_sql(query_id, entry)
        cursor = self.connection.execute(sql, sql_params(entry, resolved))
        columns = [description[0] for description in cursor.description or []]
        expected = list(entry.get("output") or columns)
        if columns != expected:
            raise ValueError(
                f"{query_id} 输出列不一致：SQL 返回 {columns}，"
                f"查询目录要求 {expected}"
            )
        return [dict(zip(columns, row)) for row in cursor.fetchall()]

    def close(self) -> None:
        if self.connection is not None:
            self.connection.close()
            self.connection = None


def load_params(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    text = raw.strip()
    if text.startswith("{"):
        return json.loads(text)
    candidate = Path(raw)
    try:
        if candidate.exists():
            return json.loads(candidate.read_text(encoding="utf-8-sig"))
    except OSError:
        pass
    return json.loads(text)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="SQLite 参考适配器")
    parser.add_argument("--serve", action="store_true", help="JSON Lines 常驻模式")
    parser.add_argument("--once", action="store_true", help="执行一次并退出")
    parser.add_argument("--query", help="--once 使用的查询 ID")
    parser.add_argument("--params", help="JSON 字符串或参数 JSON 文件")
    parser.add_argument("--db", type=Path, help="SQLite 数据库；默认读取 SAMPLE_DB")
    parser.add_argument("--catalog", type=Path, default=DEFAULT_CATALOG)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if not args.serve and not args.once:
        print("请指定 --serve 或 --once", file=sys.stderr)
        return 2
    if args.once and not args.query:
        print("--once 需要 --query", file=sys.stderr)
        return 2

    try:
        db_path = (args.db or get_path("SAMPLE_DB", DEFAULT_DB)).resolve()
        adapter = SQLiteReferenceAdapter(db_path, args.catalog.resolve())
        if args.serve:
            serve(adapter)
        else:
            request = {
                "query_id": args.query,
                "params": load_params(args.params),
            }
            serve(
                adapter,
                stdin=io.StringIO(
                    json.dumps(request, ensure_ascii=False) + "\n"
                ),
                stdout=sys.stdout,
            )
    except Exception as exc:  # noqa: BLE001
        print(f"参考适配器失败：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
