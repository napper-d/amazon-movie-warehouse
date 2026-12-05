#!/usr/bin/env python3
"""在抽样库上执行参考 SQL，生成 golden 标准结果。

默认生成全部已实现的查询（B01-B14、S01-S03）：
    python scripts/generate_golden.py
    python scripts/generate_golden.py --queries B01 B06 B07
    python scripts/generate_golden.py --db data/sample.sqlite

B03 会同时生成默认 month 版本与 quarter 版本；
B14 会同时生成默认关键词版本与 golden_series 变体（多实体排序）。

抽样库路径从 SAMPLE_DB 读取，默认 data/sample.sqlite。
配置方式见仓库根目录 README 的“配置”一节。
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from bench.catalog import default_params, load_catalog  # noqa: E402
from scripts.config import get_path  # noqa: E402

DEFAULT_DB = REPO_ROOT / "data" / "sample.sqlite"
DEFAULT_CATALOG = REPO_ROOT / "bench" / "catalog" / "queries.yaml"
DEFAULT_QUERIES = [
    "B01",
    "B02",
    "B03",
    "B04",
    "B05",
    "B06",
    "B07",
    "B08",
    "B09",
    "B10",
    "B11",
    "B12",
    "B13",
    "B14",
    "S01",
    "S02",
    "S03",
]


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


def display_path(path: Path) -> str:
    """golden 中只记录仓库内相对路径，避免泄露本机目录。"""
    try:
        return path.resolve().relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return path.name


def golden_dataset_version() -> str:
    return f"{source_dataset_version()}-sample"


def run_query(
    connection: sqlite3.Connection,
    sql: str,
    params: dict[str, Any],
) -> tuple[list[str], list[dict[str, Any]]]:
    cursor = connection.execute(sql, params)
    columns = [description[0] for description in cursor.description or []]
    rows = [dict(zip(columns, row)) for row in cursor.fetchall()]
    return columns, rows


def write_golden(
    path: Path,
    query_id: str,
    params: dict[str, Any],
    columns: list[str],
    rows: list[dict[str, Any]],
    db_path: Path,
) -> None:
    payload = {
        "query_id": query_id,
        "dataset_version": golden_dataset_version(),
        "source_dataset_version": source_dataset_version(),
        "dataset_scope": "sample",
        "source_db": display_path(db_path),
        "params": params,
        "columns": columns,
        "row_count": len(rows),
        "rows": rows,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="生成 golden 标准结果")
    parser.add_argument(
        "--db",
        type=Path,
        default=None,
        help="抽样库；默认读取 SAMPLE_DB 或 data/sample.sqlite",
    )
    parser.add_argument("--catalog", type=Path, default=DEFAULT_CATALOG)
    parser.add_argument(
        "--queries",
        nargs="+",
        default=DEFAULT_QUERIES,
        help="要生成的查询 ID，默认 B01 B02 B03 B04",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    db_path = (args.db or get_path("SAMPLE_DB", DEFAULT_DB)).resolve()
    if not db_path.exists():
        print(f"抽样库不存在：{db_path}", file=sys.stderr)
        print("先运行：python scripts/make_sample.py", file=sys.stderr)
        return 1

    entries = {entry["id"]: entry for entry in load_catalog(args.catalog)}
    catalog_dir = args.catalog.parent
    connection = sqlite3.connect(
        f"{db_path.as_uri()}?mode=ro",
        uri=True,
    )
    connection.execute("PRAGMA query_only=ON")

    try:
        for query_id in args.queries:
            entry = entries.get(query_id)
            if entry is None:
                print(f"查询目录中没有 {query_id}", file=sys.stderr)
                return 1
            reference = entry.get("reference")
            golden = entry.get("golden")
            if not reference or not golden:
                print(f"{query_id} 缺少 reference 或 golden", file=sys.stderr)
                return 1

            sql = (catalog_dir / reference).read_text(encoding="utf-8")
            defaults = default_params(entry)

            variants = [(golden, defaults)]
            if query_id == "B03" and entry.get("golden_quarter"):
                quarter = dict(defaults)
                quarter["granularity"] = "quarter"
                variants.append((entry["golden_quarter"], quarter))
            if query_id == "B14" and entry.get("golden_series"):
                series = dict(defaults)
                series["keyword"] = entry.get("golden_series_keyword", defaults["keyword"])
                variants.append((entry["golden_series"], series))

            for golden_path, params in variants:
                columns, rows = run_query(connection, sql, params)
                output = catalog_dir / golden_path
                write_golden(output, query_id, params, columns, rows, db_path)
                print(
                    f"{query_id} {params} -> {output} "
                    f"({len(rows)} rows)"
                )
    finally:
        connection.close()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
