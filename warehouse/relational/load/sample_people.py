#!/usr/bin/env python3
"""装载抽样人物和作品—人物关系。"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import sqlite3
import sys

import psycopg

RELATIONAL_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = RELATIONAL_DIR.parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.config import get_path, load_dotenv  # noqa: E402
from warehouse.relational.load.sample_tables import load_sample_tables  # noqa: E402

TABLES = (
    ("person", "dim_person", ("person_id", "name", "name_key")),
    ("entity_person", "bridge_entity_person", ("entity_id", "person_id", "role", "sources", "ordering")),
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, help="SQLite 抽样库，默认读取 SAMPLE_DB")
    args = parser.parse_args()

    try:
        load_dotenv()
        dsn = os.environ.get("RELATIONAL_DSN")
        if not dsn:
            raise RuntimeError("请设置 PostgreSQL 连接变量 RELATIONAL_DSN")
        sample_db = (args.db or get_path("SAMPLE_DB", REPO_ROOT / "data/sample.sqlite")).resolve()
        if not sample_db.is_file():
            raise FileNotFoundError(f"抽样库不存在：{sample_db}，请先运行 scripts/make_sample.py")
        counts = load_sample_tables(
            sample_db, dsn, RELATIONAL_DIR / "ddl/004_sample_people.sql", TABLES
        )
    except (OSError, RuntimeError, sqlite3.Error, psycopg.Error) as exc:
        print(f"抽样人物与关系装载失败：{exc}", file=sys.stderr)
        return 1

    for table, count in counts.items():
        print(f"已装载 relational_sample.{table}：{count:,} 行")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
