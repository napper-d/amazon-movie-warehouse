#!/usr/bin/env python3
"""在抽样库上执行参考 SQL，生成 golden 标准结果。

默认只生成 B01-B04：
    python scripts/generate_golden.py
    python scripts/generate_golden.py --queries B01 B02 B03 B04
    python scripts/generate_golden.py --db data/sample.sqlite

B03 会同时生成默认 month 版本与 quarter 版本。

抽样库路径从 SAMPLE_DB 读取，默认 data/sample.sqlite。
配置方式见仓库根目录 README 的“配置”一节。
"""
from __future__ import annotations

import argparse
import ast
import json
import sqlite3
import sys
from pathlib import Path
from typing import Any

from config import get_path

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = REPO_ROOT / "data" / "sample.sqlite"
DEFAULT_CATALOG = REPO_ROOT / "bench" / "catalog" / "queries.yaml"
DEFAULT_QUERIES = ["B01", "B02", "B03", "B04"]


def split_top_level(text: str) -> list[str]:
    parts: list[str] = []
    buffer: list[str] = []
    depth = 0
    quote: str | None = None
    for char in text:
        if quote:
            buffer.append(char)
            if char == quote:
                quote = None
            continue
        if char in ("'", '"'):
            quote = char
            buffer.append(char)
        elif char in "[{(":
            depth += 1
            buffer.append(char)
        elif char in "]})":
            depth -= 1
            buffer.append(char)
        elif char == "," and depth == 0:
            parts.append("".join(buffer).strip())
            buffer = []
        else:
            buffer.append(char)
    if buffer or text.strip():
        parts.append("".join(buffer).strip())
    return [part for part in parts if part]


def parse_scalar(value: str) -> Any:
    value = value.strip()
    if not value:
        return None
    if value.startswith("[") and value.endswith("]"):
        inner = value[1:-1].strip()
        return [parse_scalar(item) for item in split_top_level(inner)] if inner else []
    if value.startswith("{") and value.endswith("}"):
        result: dict[str, Any] = {}
        for item in split_top_level(value[1:-1]):
            key, _, raw = item.partition(":")
            result[key.strip()] = parse_scalar(raw)
        return result
    if (value.startswith('"') and value.endswith('"')) or (
        value.startswith("'") and value.endswith("'")
    ):
        try:
            return ast.literal_eval(value)
        except (SyntaxError, ValueError):
            return value[1:-1]
    lowered = value.lower()
    if lowered in {"true", "false"}:
        return lowered == "true"
    if lowered in {"null", "none", "~"}:
        return None
    try:
        return int(value)
    except ValueError:
        pass
    try:
        return float(value)
    except ValueError:
        return value


def load_catalog(path: Path) -> list[dict[str, Any]]:
    """解析本项目使用的简单 YAML 子集，避免额外依赖 PyYAML。"""
    entries: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    in_params = False

    for raw in path.read_text(encoding="utf-8").splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        if raw.startswith("- id:"):
            if current is not None:
                entries.append(current)
            current = {
                "id": raw.split(":", 1)[1].strip(),
                "params": {},
                "output": [],
            }
            in_params = False
            continue
        if current is None:
            continue

        indent = len(raw) - len(raw.lstrip(" "))
        line = raw.strip()
        if indent == 2:
            key, _, value = line.partition(":")
            key = key.strip()
            if key == "params":
                in_params = True
            else:
                in_params = False
                current[key] = parse_scalar(value)
        elif indent == 4 and in_params:
            key, _, value = line.partition(":")
            current["params"][key.strip()] = parse_scalar(value)

    if current is not None:
        entries.append(current)
    return entries


def dataset_version() -> str:
    for name in ("manifest.json", "manifest.example.json"):
        path = REPO_ROOT / "data" / name
        if path.exists():
            try:
                return json.loads(path.read_text(encoding="utf-8"))[
                    "dataset_version"
                ]
            except (KeyError, json.JSONDecodeError):
                pass
    return "sample"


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
) -> None:
    payload = {
        "query_id": query_id,
        "dataset_version": dataset_version(),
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
            defaults = {
                key: value["default"]
                for key, value in entry.get("params", {}).items()
                if isinstance(value, dict) and "default" in value
            }

            variants = [(golden, defaults)]
            if query_id == "B03" and entry.get("golden_quarter"):
                quarter = dict(defaults)
                quarter["granularity"] = "quarter"
                variants.append((entry["golden_quarter"], quarter))

            for golden_path, params in variants:
                columns, rows = run_query(connection, sql, params)
                output = catalog_dir / golden_path
                write_golden(output, query_id, params, columns, rows)
                print(
                    f"{query_id} {params} -> {output} "
                    f"({len(rows)} rows)"
                )
    finally:
        connection.close()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
