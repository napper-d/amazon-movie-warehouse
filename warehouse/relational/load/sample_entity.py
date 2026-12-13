#!/usr/bin/env python3
"""装载 SQLite 抽样库的作品和作品—商品关系。"""
from __future__ import annotations

import argparse
from contextlib import closing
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


def load_entities(sample_db: Path, dsn: str) -> tuple[int, int]:
    ddl = (RELATIONAL_DIR / "ddl" / "001_dim_entity.sql").read_text(encoding="utf-8")
    source_uri = f"{sample_db.as_uri()}?mode=ro"
    with closing(sqlite3.connect(source_uri, uri=True)) as source:
        source.execute("BEGIN")
        expected_entities = source.execute("SELECT COUNT(*) FROM entity").fetchone()[0]
        expected_links = source.execute("SELECT COUNT(*) FROM entity_product").fetchone()[0]
        entities = source.execute("SELECT entity_id, display_title, year, size FROM entity")
        links = source.execute("SELECT asin, entity_id FROM entity_product")
        with psycopg.connect(dsn) as target, target.cursor() as cursor:
            cursor.execute(ddl)
            cursor.execute(
                "TRUNCATE TABLE relational_sample.bridge_entity_product, relational_sample.dim_entity"
            )
            with cursor.copy(
                "COPY relational_sample.dim_entity (entity_id, display_title, year, size) FROM STDIN"
            ) as copy:
                for entity in entities:
                    copy.write_row(entity)

            cursor.execute("ALTER TABLE relational_sample.dim_entity ALTER COLUMN size SET NOT NULL")
            with cursor.copy(
                "COPY relational_sample.bridge_entity_product (asin, entity_id) FROM STDIN"
            ) as copy:
                for link in links:
                    copy.write_row(link)

            cursor.execute("SELECT COUNT(*) FROM relational_sample.dim_entity")
            actual_entities = cursor.fetchone()[0]
            if actual_entities != expected_entities:
                raise RuntimeError(
                    f"作品行数不一致：SQLite {expected_entities}，PostgreSQL {actual_entities}"
                )
            cursor.execute("SELECT COUNT(*) FROM relational_sample.bridge_entity_product")
            actual_links = cursor.fetchone()[0]
            if actual_links != expected_links:
                raise RuntimeError(
                    f"作品—商品关系行数不一致：SQLite {expected_links}，PostgreSQL {actual_links}"
                )
    return actual_entities, actual_links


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
        entity_count, link_count = load_entities(sample_db, dsn)
    except (OSError, RuntimeError, sqlite3.Error, psycopg.Error) as exc:
        print(f"作品维表装载失败：{exc}", file=sys.stderr)
        return 1

    print(f"已装载 relational_sample.dim_entity：{entity_count:,} 行")
    print(f"已装载 relational_sample.bridge_entity_product：{link_count:,} 行")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
