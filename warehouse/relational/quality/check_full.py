#!/usr/bin/env python3
"""直接检查 PostgreSQL 全量业务表并生成阶段 1 质量报告。"""
from __future__ import annotations

from datetime import timedelta, timezone
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import psycopg
from psycopg import sql

QUALITY_DIR = Path(__file__).resolve().parent
REPO_ROOT = QUALITY_DIR.parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.config import load_dotenv  # noqa: E402
from scripts.validate_counts import DEFAULT_MANIFEST, expected_counts, load_manifest  # noqa: E402

REPORT_PATH = QUALITY_DIR / "quality_report.json"
REPORT_TIMEZONE = timezone(timedelta(hours=8))

PRIMARY_KEYS = {
    "product": ("asin",),
    "review": ("review_id",),
    "entity": ("entity_id",),
    "entity_product": ("asin",),
    "genre_dim": ("genre_id",),
    "product_genre": ("asin", "genre_id", "source"),
    "entity_genre": ("entity_id", "genre_id", "source"),
    "person": ("person_id",),
    "person_alias": ("person_id", "raw_name"),
    "entity_person": ("entity_id", "person_id", "role"),
}

FOREIGN_KEYS = (
    ("review", "asin", "product", "asin"),
    ("entity", "representative_asin", "product", "asin"),
    ("entity_product", "asin", "product", "asin"),
    ("entity_product", "entity_id", "entity", "entity_id"),
    ("product_genre", "asin", "product", "asin"),
    ("product_genre", "genre_id", "genre_dim", "genre_id"),
    ("entity_genre", "entity_id", "entity", "entity_id"),
    ("entity_genre", "genre_id", "genre_dim", "genre_id"),
    ("person_alias", "person_id", "person", "person_id"),
    ("entity_person", "entity_id", "entity", "entity_id"),
    ("entity_person", "person_id", "person", "person_id"),
)

# 违规谓词以交付包数据使用说明和仓库数据字典为准。
VALUE_RULES = {
    "product": (
        ("v8_class_enum", "v8_class NOT IN ('movie', 'not_applicable', 'non_movie', "
         "'series', 'concert_or_other', 'collection', 'uncertain')", "商品分类应为已定义的七种取值"),
    ),
    "review": (
        ("rating_range", "rating NOT BETWEEN 1 AND 5", "非空评分在 1 至 5 之间"),
        ("review_date_iso", "review_date !~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$' "
         "OR NOT pg_input_is_valid(review_date, 'date')", "非空评论日期是有效的 YYYY-MM-DD"),
        ("helpful_votes_nonnegative", "helpful_yes < 0 OR helpful_total < 0",
         "有用票和总票数非负"),
        ("helpful_yes_le_total", "helpful_yes > helpful_total", "有用票不超过总票数"),
        ("duplicate_count_positive", "duplicate_count < 1", "原始出现次数至少为 1"),
    ),
    "entity": (
        ("entity_size_positive", "size < 1", "作品关联的版本数至少为 1"),
        ("entity_year_conflict_flag", "year_conflict NOT IN (0, 1)", "年份冲突标记取 0 或 1"),
    ),
    "genre_dim": (
        ("genre_status_enum", "status NOT IN ('active', 'inactive')", "类型状态为 active 或 inactive"),
    ),
    "product_genre": (
        ("product_genre_source_enum", "source NOT IN ('imdb', 'amazon')", "商品类型来源为 imdb 或 amazon"),
    ),
    "entity_genre": (
        ("entity_genre_source_enum", "source NOT IN ('imdb', 'amazon')", "作品类型来源为 imdb 或 amazon"),
    ),
    "entity_person": (
        ("role_enum", "role NOT IN ('actor', 'director')", "人物关系角色为 actor 或 director"),
        ("entity_person_sources_enum", "sources NOT IN ('imdb', 'page', 'imdb,page')",
         "人物关系来源为 imdb、page 或 imdb,page"),
    ),
}


def result(check_id, kind, table, failed_rows, *, constraint_validated=None, **details):
    check = {
        "id": check_id,
        "type": kind,
        "table": table,
        "status": "pass" if failed_rows == 0 and constraint_validated is not False else "fail",
        "failed_rows": failed_rows,
        **details,
    }
    if constraint_validated is not None:
        check["constraint_validated"] = constraint_validated
    return check


def read_constraints(cursor, schema):
    cursor.execute(
        """
        SELECT src.relname::text, c.contype::text, c.convalidated,
               ARRAY(
                   SELECT a.attname::text
                   FROM unnest(c.conkey) WITH ORDINALITY AS k(attnum, ord)
                   JOIN pg_attribute AS a ON a.attrelid = src.oid AND a.attnum = k.attnum
                   ORDER BY k.ord
               ),
               dst_ns.nspname::text, dst.relname::text,
               ARRAY(
                   SELECT a.attname::text
                   FROM unnest(c.confkey) WITH ORDINALITY AS k(attnum, ord)
                   JOIN pg_attribute AS a ON a.attrelid = dst.oid AND a.attnum = k.attnum
                   ORDER BY k.ord
               )
        FROM pg_constraint AS c
        JOIN pg_class AS src ON src.oid = c.conrelid
        JOIN pg_namespace AS src_ns ON src_ns.oid = src.relnamespace
        LEFT JOIN pg_class AS dst ON dst.oid = c.confrelid
        LEFT JOIN pg_namespace AS dst_ns ON dst_ns.oid = dst.relnamespace
        WHERE src_ns.nspname = %s AND c.contype IN ('p', 'f')
        """,
        (schema,),
    )
    primary, foreign = set(), set()
    for table, kind, validated, columns, parent_schema, parent, parent_columns in cursor:
        if validated and kind == "p":
            primary.add((table, tuple(columns)))
        if validated and kind == "f" and parent_schema == schema:
            foreign.add((table, tuple(columns), parent, tuple(parent_columns)))
    return primary, foreign


def scan_table(cursor, schema, table, expected, primary):
    cursor.execute(
        """
        SELECT column_name, is_nullable = 'NO'
        FROM information_schema.columns
        WHERE table_schema = %s AND table_name = %s
        ORDER BY ordinal_position
        """,
        (schema, table),
    )
    columns = cursor.fetchall()
    if not columns:
        raise RuntimeError(f"找不到 PostgreSQL 业务表 {schema}.{table}")

    key = PRIMARY_KEYS[table]
    key_columns = sql.SQL(", ").join(map(sql.Identifier, key))
    key_null = sql.SQL(" OR ").join(
        sql.SQL("{} IS NULL").format(sql.Identifier(name)) for name in key
    )
    measures = [
        sql.SQL("COUNT(*)"),
        sql.SQL("COUNT(*) FILTER (WHERE {})").format(key_null),
        sql.SQL("COUNT(*) FILTER (WHERE NOT ({missing})) - "
                "COUNT(DISTINCT ({key})) FILTER (WHERE NOT ({missing}))").format(
                    missing=key_null, key=key_columns
                ),
    ]
    measures.extend(
        sql.SQL("COUNT(*) FILTER (WHERE {} IS NULL)").format(sql.Identifier(name))
        for name, _ in columns
    )
    rules = VALUE_RULES.get(table, ())
    measures.extend(
        sql.SQL("COUNT(*) FILTER (WHERE {})").format(sql.SQL(predicate))
        for _, predicate, _ in rules
    )
    cursor.execute(
        sql.SQL("SELECT {} FROM {}").format(sql.SQL(", ").join(measures), sql.Identifier(schema, table))
    )
    rows, key_null_rows, duplicates, *metrics = cursor.fetchone()
    validated = (table, key) in primary
    checks = [
        result(f"ROWS_{table}", "row_count", table, abs(rows - expected),
               expected=expected, actual=rows, difference=rows - expected),
        result(f"PK_{table}", "uniqueness", table, key_null_rows + duplicates,
               constraint_validated=validated, columns=list(key),
               null_rows=key_null_rows, duplicate_rows=duplicates),
    ]
    for (name, required), null_rows in zip(columns, metrics[:len(columns)], strict=True):
        checks.append(
            result(f"NULL_{table}_{name}", "completeness", table, null_rows if required else 0,
                   column=name, required=required, null_rows=null_rows,
                   null_rate=round(null_rows / rows, 8) if rows else None)
        )
    for (check_id, _, rule), invalid_rows in zip(rules, metrics[len(columns):], strict=True):
        checks.append(result(check_id, "validity", table, invalid_rows, rule=rule))
    return {"rows": rows, "expected": expected, "status": checks[0]["status"]}, checks


def scan_foreign_keys(cursor, schema, foreign):
    checks = []
    for table, column, parent, parent_column in FOREIGN_KEYS:
        cursor.execute(
            sql.SQL(
                """
                SELECT COUNT(*) FROM {child} AS c
                WHERE c.{column} IS NOT NULL AND NOT EXISTS (
                    SELECT 1 FROM {parent} AS p WHERE p.{parent_column} = c.{column}
                )
                """
            ).format(
                child=sql.Identifier(schema, table), column=sql.Identifier(column),
                parent=sql.Identifier(schema, parent), parent_column=sql.Identifier(parent_column),
            )
        )
        orphans = cursor.fetchone()[0]
        validated = (table, (column,), parent, (parent_column,)) in foreign
        checks.append(
            result(f"FK_{table}_{column}", "referential_integrity", table, orphans,
                   constraint_validated=validated,
                   column=column, references=f"{parent}.{parent_column}", orphan_rows=orphans)
        )
    return checks


def build_report(dsn, manifest, expected):
    schema = os.environ.get("RELATIONAL_SCHEMA") or "relational_full"
    tables, checks = {}, []
    with psycopg.connect(dsn) as connection, connection.cursor() as cursor:
        cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        cursor.execute("SELECT current_database(), current_setting('server_version'), transaction_timestamp()")
        database, engine_version, checked_at = cursor.fetchone()
        primary, foreign = read_constraints(cursor, schema)
        for table, expected_rows in expected.items():
            tables[table], table_checks = scan_table(cursor, schema, table, expected_rows, primary)
            checks.extend(table_checks)
        checks.extend(scan_foreign_keys(cursor, schema, foreign))

    counts_path = QUALITY_DIR / "counts.json"
    loaded_at = None
    if counts_path.is_file():
        counts = json.loads(counts_path.read_bytes())
        if counts.get("dataset_version") == manifest["dataset_version"] and counts.get("schema") == schema:
            loaded_at = counts.get("loaded_at")
    passed = sum(check["status"] == "pass" for check in checks)
    return {
        "engine": "relational",
        "engine_version": f"PostgreSQL {engine_version}",
        "database": database,
        "schema": schema,
        "dataset_scope": "full",
        "dataset_version": manifest["dataset_version"],
        "loaded_at": loaded_at,
        "loaded_at_source": "counts.json / loaded_at" if loaded_at else None,
        "checked_at": checked_at.astimezone(REPORT_TIMEZONE).isoformat(timespec="seconds"),
        "tables": tables,
        "checks": checks,
        "summary": {"total": len(checks), "passed": passed, "failed": len(checks) - passed},
    }


def main() -> int:
    try:
        load_dotenv()
        dsn = os.environ.get("RELATIONAL_DSN")
        if not dsn:
            raise RuntimeError("请设置 PostgreSQL 连接变量 RELATIONAL_DSN")
        manifest = load_manifest(DEFAULT_MANIFEST)
        expected = expected_counts(manifest)
        if expected.keys() != PRIMARY_KEYS.keys():
            raise ValueError("manifest 必须包含全部 10 张业务表的行数")
        report = build_report(dsn, manifest, expected)
        with TemporaryDirectory(dir=REPORT_PATH.parent) as directory:
            temporary = Path(directory) / REPORT_PATH.name
            temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            temporary.replace(REPORT_PATH)
    except (KeyError, OSError, RuntimeError, ValueError, psycopg.Error) as exc:
        print(f"数据质量检查执行失败：{exc}", file=sys.stderr)
        return 2

    summary = report["summary"]
    print(f"检查 {summary['total']} 项，通过 {summary['passed']} 项，失败 {summary['failed']} 项")
    for check in report["checks"]:
        if check["status"] == "fail":
            print(f"  {check['id']}：违规行数 {check['failed_rows']:,}")
    print(f"报告：{REPORT_PATH}")
    return int(summary["failed"] > 0)


if __name__ == "__main__":
    raise SystemExit(main())
