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

DEFAULT_SCHEMA = "relational_full"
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


def render_ddl(text: str, schema: str) -> str:
    """把 DDL 里的默认 schema 前缀换成目标 schema（例如 DataTrust 的 public）。"""
    if schema == DEFAULT_SCHEMA:
        return text
    return text.replace(DEFAULT_SCHEMA, schema)


def copy_table(
    source: sqlite3.Connection, target: psycopg.Cursor, schema: str, table: str
) -> None:
    # LOAD_ORDER contains only fixed business-table names.
    rows = source.execute(f'SELECT * FROM "{table}"')
    columns = sql.SQL(", ").join(sql.Identifier(column[0]) for column in rows.description)
    statement = sql.SQL("COPY {} ({}) FROM STDIN").format(
        sql.Identifier(schema, table), columns
    )
    copied = 0
    while batch := rows.fetchmany(COPY_BATCH_SIZE):
        with target.copy(statement) as copy:
            for row in batch:
                copy.write_row(row)
        copied += len(batch)
        if copied % 200_000 == 0:
            print(f"{table}：已复制 {copied:,} 行", flush=True)


def load_tables(
    source_path: Path,
    dsn: str,
    expected: dict[str, int],
    schema: str = DEFAULT_SCHEMA,
    *,
    derived: bool = False,
) -> dict[str, int]:
    ddl = render_ddl(
        (RELATIONAL_DIR / "ddl" / "002_full_business_tables.sql").read_text(encoding="utf-8"),
        schema,
    )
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
            table_refs = sql.SQL(", ").join(sql.Identifier(schema, table) for table in LOAD_ORDER)
            cursor.execute(sql.SQL("TRUNCATE TABLE {}").format(table_refs))
            for table in LOAD_ORDER:
                print(f"装载 {table}（预期 {expected[table]:,} 行）", flush=True)
                copy_table(source, cursor, schema, table)
                cursor.execute(
                    sql.SQL("SELECT COUNT(*) FROM {}").format(sql.Identifier(schema, table))
                )
                count = cursor.fetchone()[0]
                if count != expected[table]:
                    raise RuntimeError(
                        f"{table} 的 PostgreSQL 行数为 {count:,}，manifest 为 {expected[table]:,}"
                    )
                counts[table] = count
                print(f"{table}：PostgreSQL 行数 {count:,}", flush=True)
            if derived:
                # 首次对齐新库时把物化视图与三张派生汇总表一并建好。
                for script in (
                    "006_b09_person_pairs.sql",
                    "007_b02_movie_review_year.sql",
                    "008_b11_entity_review_score.sql",
                    "010_b08_genre_entity_count.sql",
                ):
                    cursor.execute(
                        render_ddl(
                            (RELATIONAL_DIR / "ddl" / script).read_text(encoding="utf-8"),
                            schema,
                        )
                    )
                    print(f"已应用 {script}", flush=True)
            else:
                cursor.execute(
                    """
                    SELECT 1 FROM pg_matviews
                    WHERE schemaname = %s AND matviewname = 'mv_person_pair'
                    """,
                    (schema,),
                )
                if cursor.fetchone() is not None:
                    cursor.execute(
                        sql.SQL("REFRESH MATERIALIZED VIEW {}").format(
                            sql.Identifier(schema, "mv_person_pair")
                        )
                    )
                    cursor.execute(
                        sql.SQL("ANALYZE {}").format(sql.Identifier(schema, "mv_person_pair"))
                    )
                    print("已刷新 B09 演员合作物化视图", flush=True)
                for table, script, message in (
                    ("movie_review_year", "007_b02_movie_review_year.sql", "已重算 B02 电影评论年度汇总"),
                    ("entity_review_score", "008_b11_entity_review_score.sql", "已重算 B11 作品评分汇总"),
                    ("genre_entity_count", "010_b08_genre_entity_count.sql", "已重算 B08 类型作品数汇总"),
                ):
                    cursor.execute("SELECT to_regclass(%s)", (f"{schema}.{table}",))
                    if cursor.fetchone()[0] is not None:
                        cursor.execute(
                            render_ddl(
                                (RELATIONAL_DIR / "ddl" / script).read_text(encoding="utf-8"),
                                schema,
                            )
                        )
                        print(message, flush=True)
    return counts


def sqlite_counts(source_path: Path, tables: tuple[str, ...]) -> dict[str, int]:
    """按 SQLite 实际行数生成预期值，供抽样库装载使用。"""
    source_uri = f"{source_path.as_uri()}?mode=ro"
    with closing(sqlite3.connect(source_uri, uri=True)) as source:
        return {
            table: source.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
            for table in tables
        }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, help="SQLite 交付包，默认读取 MOVIE_DATA_DB")
    parser.add_argument(
        "--schema",
        help="目标 schema，默认读取 RELATIONAL_SCHEMA，再回退 relational_full",
    )
    parser.add_argument(
        "--allow-sample",
        action="store_true",
        help="允许装载抽样库：跳过 manifest 行数校验，按 SQLite 实际行数验收",
    )
    parser.add_argument(
        "--derived",
        action="store_true",
        help="装载后创建/刷新物化视图与派生汇总表（006/007/008/010）",
    )
    args = parser.parse_args()

    try:
        load_dotenv()
        dsn = os.environ.get("RELATIONAL_DSN")
        if not dsn:
            raise RuntimeError("请设置 PostgreSQL 连接变量 RELATIONAL_DSN")
        schema = args.schema or os.environ.get("RELATIONAL_SCHEMA") or DEFAULT_SCHEMA
        if not (schema.isidentifier() and schema.islower()):
            raise ValueError(f"非法 schema 名称：{schema}")
        source_path = (args.db or get_path("MOVIE_DATA_DB", required=True)).resolve()
        if not source_path.is_file():
            raise FileNotFoundError(f"SQLite 交付包不存在：{source_path}")
        if args.allow_sample:
            expected = sqlite_counts(source_path, LOAD_ORDER)
            dataset_version = "sample"
        else:
            manifest = load_manifest(DEFAULT_MANIFEST)
            expected = expected_counts(manifest)
            dataset_version = manifest["dataset_version"]
            if expected.keys() != set(LOAD_ORDER):
                raise ValueError("manifest 必须包含全部 10 张业务表的行数")
        counts = load_tables(source_path, dsn, expected, schema, derived=args.derived)
    except (OSError, RuntimeError, ValueError, sqlite3.Error, psycopg.Error) as exc:
        print(f"全量装载失败：{exc}", file=sys.stderr)
        return 1

    print(f"已提交 {len(counts)} 张业务表，共 {sum(counts.values()):,} 行（schema={schema}）")
    counts_path = COUNTS_PATH if dataset_version != "sample" else COUNTS_PATH.with_name(
        "counts.sample.json"
    )
    try:
        payload = {
            "engine": "relational",
            "dataset_version": dataset_version,
            "schema": schema,
            "loaded_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "tables": counts,
        }
        counts_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    except OSError as exc:
        print(f"数据库已提交，行数文件写入失败：{exc}", file=sys.stderr)
        return 1
    print(f"PostgreSQL 实测行数：{counts_path.relative_to(REPO_ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
