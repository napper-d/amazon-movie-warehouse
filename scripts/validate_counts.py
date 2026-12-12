#!/usr/bin/env python3
"""对照 manifest 校验各库装载行数。

各库在装载完成后输出 `warehouse/<store>/quality/counts.json`，格式可以是：

    {"product": 253059, "review": 1916021, ...}

也可以直接复用质量报告 `quality_report.json` 的 `tables` 结构：

    {"tables": {"product": {"rows": 253059}, ...}}

脚本逐表对比 `data/manifest.json` 的 `counts`，任何一张表缺失或不一致都会
返回非零退出码。

用法：
    python scripts/validate_counts.py --engine relational
    python scripts/validate_counts.py --engine graph --counts path/to/counts.json
    python scripts/validate_counts.py --db data/sample.sqlite   # 直接查 SQLite

`--db` 只用于本地抽样库或 SQLite 参考实现；三库正式校验请用 counts.json。
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MANIFEST = REPO_ROOT / "data" / "manifest.json"
DEFAULT_WAREHOUSE = REPO_ROOT / "warehouse"
TABLES = [
    "product",
    "review",
    "entity",
    "entity_product",
    "genre_dim",
    "product_genre",
    "entity_genre",
    "person",
    "person_alias",
    "entity_person",
]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="对照 manifest 校验装载行数")
    parser.add_argument(
        "--engine",
        default="relational",
        help="存储名，用于定位 warehouse/<engine>/quality/counts.json",
    )
    parser.add_argument(
        "--counts",
        type=Path,
        default=None,
        help="counts.json 或 quality_report.json；默认读取 warehouse/<engine>/quality/counts.json",
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=None,
        help="直接查询 SQLite 数据库（仅用于抽样库或参考实现）",
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        default=DEFAULT_MANIFEST,
        help="manifest 路径，默认 data/manifest.json",
    )
    return parser.parse_args()


def load_manifest(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise FileNotFoundError(
            f"manifest 不存在：{path}\n"
            "先运行：python scripts/verify_package.py --write-manifest"
        )
    return json.loads(path.read_text(encoding="utf-8-sig"))


def expected_counts(manifest: dict[str, Any]) -> dict[str, int]:
    counts = manifest.get("counts")
    if not isinstance(counts, dict) or not counts:
        raise ValueError("manifest 缺少 counts")
    return {table: int(counts[table]) for table in TABLES if table in counts}


def read_counts_json(path: Path) -> dict[str, int]:
    payload = json.loads(path.read_text(encoding="utf-8-sig"))
    tables = payload.get("tables", payload)
    if not isinstance(tables, dict):
        raise ValueError(f"{path} 不是合法的 counts 结构")

    counts: dict[str, int] = {}
    for table in TABLES:
        value = tables.get(table)
        if isinstance(value, dict):
            value = value.get("rows")
        if isinstance(value, int):
            counts[table] = value
    return counts


def read_counts_sqlite(path: Path) -> dict[str, int]:
    connection = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    connection.execute("PRAGMA query_only=ON")
    try:
        counts: dict[str, int] = {}
        for table in TABLES:
            try:
                counts[table] = connection.execute(
                    f"SELECT COUNT(*) FROM {table}"
                ).fetchone()[0]
            except sqlite3.OperationalError:
                continue
        return counts
    finally:
        connection.close()


def format_status(actual: int | None, expected: int) -> tuple[str, str]:
    if actual is None:
        return "-", "missing"
    diff = actual - expected
    return f"{diff:+d}" if diff else "0", "pass" if diff == 0 else "fail"


def main() -> int:
    args = parse_args()
    try:
        manifest = load_manifest(args.manifest)
        expected = expected_counts(manifest)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(exc, file=sys.stderr)
        return 2

    if args.db is not None:
        if not args.db.exists():
            print(f"数据库不存在：{args.db}", file=sys.stderr)
            return 1
        actual = read_counts_sqlite(args.db)
        source = str(args.db)
    else:
        counts_path = args.counts or (
            DEFAULT_WAREHOUSE / args.engine / "quality" / "counts.json"
        )
        if counts_path.exists() and "example" in counts_path.name:
            print(
                f"警告：{counts_path.name} 是模板文件，不是本库的运行结果；"
                "请让装载脚本生成 counts.json 后再提交。",
                file=sys.stderr,
            )
        if not counts_path.exists():
            print(
                f"行数文件不存在：{counts_path}\n"
                "装载完成后请输出 counts.json，格式见 scripts/README.md。",
                file=sys.stderr,
            )
            return 1
        try:
            actual = read_counts_json(counts_path)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            print(exc, file=sys.stderr)
            return 2
        source = str(counts_path)

    failures = 0
    print(f"manifest: {args.manifest}")
    print(f"source:   {source}")
    print(f"engine:   {args.engine}")
    print()
    print(f"{'table':<16} {'expected':>12} {'actual':>12} {'diff':>8}  status")
    print("-" * 60)
    for table in TABLES:
        expected_value = expected.get(table)
        if expected_value is None:
            print(f"{table:<16} {'-':>12} {'-':>12} {'-':>8}  no-baseline")
            continue
        actual_value = actual.get(table)
        diff_text, status = format_status(actual_value, expected_value)
        if status != "pass":
            failures += 1
        actual_text = "-" if actual_value is None else str(actual_value)
        print(
            f"{table:<16} {expected_value:>12} {actual_text:>12} "
            f"{diff_text:>8}  {status}"
        )

    print()
    if failures:
        print(f"校验失败：{failures} 张表缺失或行数不一致", file=sys.stderr)
        return 1
    print("校验通过：10 张业务表行数与 manifest 一致")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
