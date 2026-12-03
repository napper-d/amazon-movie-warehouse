#!/usr/bin/env python3
"""校验交付包完整性：大小、SHA-256、quick_check 与行数。

交付包是只读基线。运行抽样、golden 或基准前先执行本脚本，确认文件没有被
误写、截断或替换。

用法：
    python scripts/verify_package.py
    python scripts/verify_package.py --db <path> --manifest data/manifest.json
    python scripts/verify_package.py --write-manifest --dataset-version 20261202

`--write-manifest` 只在明确要更新基线时使用；它会按当前文件重写 manifest。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

from config import get_path

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MANIFEST = REPO_ROOT / "data" / "manifest.json"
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
    parser = argparse.ArgumentParser(description="校验电影数据交付包")
    parser.add_argument(
        "--db",
        type=Path,
        default=None,
        help="交付包 SQLite；默认读取 MOVIE_DATA_DB",
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        default=DEFAULT_MANIFEST,
        help="manifest 路径，默认 data/manifest.json",
    )
    parser.add_argument(
        "--write-manifest",
        action="store_true",
        help="按当前文件重写 manifest（仅在确认更新基线时使用）",
    )
    parser.add_argument(
        "--dataset-version",
        default=None,
        help="写入 manifest 的数据版本；默认沿用已有 manifest",
    )
    parser.add_argument(
        "--skip-hash",
        action="store_true",
        help="跳过 SHA-256，仅检查大小、quick_check 与行数",
    )
    return parser.parse_args()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(8 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def connect_readonly(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
    connection.execute("PRAGMA query_only=ON")
    return connection


def read_counts(connection: sqlite3.Connection, tables: list[str]) -> dict[str, int]:
    return {
        table: connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        for table in tables
    }


def load_manifest(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write_manifest(
    path: Path,
    db_path: Path,
    dataset_version: str,
    size: int,
    digest: str,
    counts: dict[str, int],
    existing: dict | None,
) -> None:
    existing = existing or {}
    manifest = {
        "dataset_version": dataset_version,
        "file": existing.get("file", db_path.name),
        "bytes": size,
        "sha256": digest,
        "generated_at": existing.get("generated_at")
        or datetime.now(timezone.utc).isoformat(),
        "verified_at": datetime.now(timezone.utc).isoformat(),
        "source_versions": existing.get("source_versions", {}),
        "counts": counts,
        "notes": existing.get(
            "notes",
            "交付包只读；禁止对其执行 ANALYZE、VACUUM、CREATE INDEX 等写操作。",
        ),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def main() -> int:
    args = parse_args()
    try:
        db_path = (args.db or get_path("MOVIE_DATA_DB", required=True)).resolve()
    except RuntimeError as exc:
        print(exc, file=sys.stderr)
        return 2

    if not db_path.exists():
        print(f"交付包不存在：{db_path}", file=sys.stderr)
        return 1

    size = db_path.stat().st_size
    digest = None if args.skip_hash else sha256_file(db_path)

    connection = connect_readonly(db_path)
    try:
        quick_check = connection.execute("PRAGMA quick_check").fetchone()[0]
        counts = read_counts(connection, TABLES)
    finally:
        connection.close()

    if args.write_manifest:
        existing = None
        if args.manifest.exists():
            existing = load_manifest(args.manifest)
        dataset_version = (
            args.dataset_version
            or (existing or {}).get("dataset_version")
            or "20261202"
        )
        write_manifest(
            args.manifest,
            db_path,
            dataset_version,
            size,
            digest or "",
            counts,
            existing,
        )
        print(f"已写入 manifest：{args.manifest}")
        print(f"bytes={size}")
        print(f"sha256={digest}")
        return 0

    if not args.manifest.exists():
        print(
            f"manifest 不存在：{args.manifest}\n"
            "首次使用可执行：python scripts/verify_package.py --write-manifest",
            file=sys.stderr,
        )
        return 2

    manifest = load_manifest(args.manifest)
    failures: list[str] = []

    expected_size = manifest.get("bytes")
    if expected_size != size:
        failures.append(f"bytes: manifest={expected_size} actual={size}")

    if not args.skip_hash:
        expected_hash = manifest.get("sha256")
        if expected_hash != digest:
            failures.append(f"sha256: manifest={expected_hash} actual={digest}")

    if quick_check != "ok":
        failures.append(f"quick_check: {quick_check}")

    expected_counts = manifest.get("counts", {})
    for table in TABLES:
        expected = expected_counts.get(table)
        actual = counts[table]
        if expected is not None and expected != actual:
            failures.append(f"counts.{table}: manifest={expected} actual={actual}")

    print(f"file={db_path}")
    print(f"bytes={size}")
    if digest:
        print(f"sha256={digest}")
    print(f"quick_check={quick_check}")
    for table in TABLES:
        print(f"  {table}: {counts[table]}")

    if failures:
        print("\n校验失败：", file=sys.stderr)
        for failure in failures:
            print(f"  - {failure}", file=sys.stderr)
        return 1

    print("\n校验通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
