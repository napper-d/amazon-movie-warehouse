#!/usr/bin/env python3
"""将完整 SQLite 交付包的 10 张业务表装入 PostgreSQL。"""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime
import json
import os
from pathlib import Path
import sqlite3
import sys

import psycopg
from psycopg import sql

RELATIONAL_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = RELATIONAL_DIR.parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.config import get_path, load_dotenv  # noqa: E402
from scripts.validate_counts import DEFAULT_MANIFEST, expected_counts, load_manifest  # noqa: E402

SCHEMA = "relational_full"
LOAD_ORDER = (
    "genre_dim",
    "product",
    "entity",
    "person",
    "review",
    "entity_product",
    "product_genre",
    "entity_genre",
    "person_alias",
    "entity_person",
)
COPY_BATCH_SIZE = 10_000
COUNTS_PATH = RELATIONAL_DIR / "quality" / "counts.json"


def copy_table(source: sqlite3.Connection, target: psycopg.Cursor, table: str) -> None:
    # LOAD_ORDER contains only fixed business-table names.
    rows = source.execute(f'SELECT * FROM "{table}"')
    columns = sql.SQL(", ").join(sql.Identifier(column[0]) for column in rows.description)
    statement = sql.SQL("COPY {} ({}) FROM STDIN").format(
        sql.Identifier(SCHEMA, table), columns
    )
    copied = 0
    while batch := rows.fetchmany(COPY_BATCH_SIZE):
        with target.copy(statement) as copy:
            for row in batch:
                copy.write_row(row)
        copied += len(batch)
        if copied % 200_000 == 0:
            print(f"{table}：已复制 {copied:,} 行", flush=True)


def load_tables(source_path: Path, dsn: str, expected: dict[str, int]) -> dict[str, int]:
    ddl = (RELATIONAL_DIR / "ddl" / "002_full_business_tables.sql").read_text(encoding="utf-8")
    counts = {}
    source_uri = f"{source_path.as_uri()}?mode=ro"
    with closing(sqlite3.connect(source_uri, uri=True)) as source:
        source.execute("BEGIN")
        for table in LOAD_ORDER:
            source_count = source.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
            if source_count != expected[table]:
                raise ValueError(
                    f"{table} 的 SQLite 行数为 {source_count:,}，"
                    f"manifest 为 {expected[table]:,}。请使用完整交付包"
                )

        with psycopg.connect(dsn) as target, target.cursor() as cursor:
            cursor.execute(ddl)
            table_refs = sql.SQL(", ").join(sql.Identifier(SCHEMA, table) for table in LOAD_ORDER)
            cursor.execute(sql.SQL("TRUNCATE TABLE {}").format(table_refs))
            for table in LOAD_ORDER:
                print(f"装载 {table}（预期 {expected[table]:,} 行）", flush=True)
                copy_table(source, cursor, table)
                cursor.execute(
                    sql.SQL("SELECT COUNT(*) FROM {}").format(sql.Identifier(SCHEMA, table))
                )
                count = cursor.fetchone()[0]
                if count != expected[table]:
                    raise RuntimeError(
                        f"{table} 的 PostgreSQL 行数为 {count:,}，manifest 为 {expected[table]:,}"
                    )
                counts[table] = count
                print(f"{table}：PostgreSQL 行数 {count:,}", flush=True)
            cursor.execute("""
                SELECT 1 FROM pg_matviews
                WHERE schemaname = 'relational_full' AND matviewname = 'mv_person_pair'
            """)
            if cursor.fetchone() is not None:
                cursor.execute("REFRESH MATERIALIZED VIEW relational_full.mv_person_pair")
                cursor.execute("ANALYZE relational_full.mv_person_pair")
                print("已刷新 B09 演员合作物化视图", flush=True)
            for table, script, message in (
                ("movie_review_year", "007_b02_movie_review_year.sql", "已重算 B02 电影评论年度汇总"),
                ("entity_review_score", "008_b11_entity_review_score.sql", "已重算 B11 作品评分汇总"),
                ("genre_entity_count", "010_b08_genre_entity_count.sql", "已重算 B08 类型作品数汇总"),
            ):
                cursor.execute("SELECT to_regclass(%s)", (f"{SCHEMA}.{table}",))
                if cursor.fetchone()[0] is not None:
                    cursor.execute((RELATIONAL_DIR / "ddl" / script).read_text(encoding="utf-8"))
                    print(message, flush=True)
    return counts


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, help="SQLite 交付包，默认读取 MOVIE_DATA_DB")
    args = parser.parse_args()

    try:
        load_dotenv()
        dsn = os.environ.get("RELATIONAL_DSN")
        if not dsn:
            raise RuntimeError("请设置 PostgreSQL 连接变量 RELATIONAL_DSN")
        source_path = (args.db or get_path("MOVIE_DATA_DB", required=True)).resolve()
        if not source_path.is_file():
            raise FileNotFoundError(f"SQLite 交付包不存在：{source_path}")
        manifest = load_manifest(DEFAULT_MANIFEST)
        expected = expected_counts(manifest)
        if expected.keys() != set(LOAD_ORDER):
            raise ValueError("manifest 必须包含全部 10 张业务表的行数")
        counts = load_tables(source_path, dsn, expected)
    except (OSError, RuntimeError, ValueError, sqlite3.Error, psycopg.Error) as exc:
        print(f"全量装载失败：{exc}", file=sys.stderr)
        return 1

    print(f"已提交 {len(counts)} 张业务表，共 {sum(counts.values()):,} 行")
    try:
        payload = {
            "engine": "relational",
            "dataset_version": manifest["dataset_version"],
            "loaded_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "tables": counts,
        }
        COUNTS_PATH.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    except OSError as exc:
        print(f"数据库已提交，行数文件写入失败：{exc}", file=sys.stderr)
        return 1
    print(f"PostgreSQL 实测行数：{COUNTS_PATH.relative_to(REPO_ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
