#!/usr/bin/env python3
"""生成分布式数仓质量报告（H6）。

检查项对齐 docs/05_数据治理.md：
    行数     表行数与 manifest 一致
    主键     唯一性
    外键     孤儿数
    空值     关键字段空值率
    值域     取值范围
    分区     分区覆盖

输出 warehouse/distributed/quality/quality_report.json，schema 见 docs/05。

用法：
    python warehouse/distributed/quality/check_quality.py
    python warehouse/distributed/quality/check_quality.py --skip-expensive
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from warehouse.distributed import hadoop_env  # noqa: E402

DISTRIBUTED = REPO_ROOT / "warehouse" / "distributed"
QUALITY_DIR = DISTRIBUTED / "quality"
MANIFEST = REPO_ROOT / "data" / "manifest.json"

TABLES = [
    "genre_dim",
    "product",
    "review",
    "entity",
    "entity_product",
    "product_genre",
    "entity_genre",
    "person",
    "person_alias",
    "entity_person",
]

# 主键：表 -> 键列（复合键用列表）
PRIMARY_KEYS = {
    "genre_dim": ["genre_id"],
    "product": ["asin"],
    "review": ["review_id"],
    "entity": ["entity_id"],
    "entity_product": ["asin"],
    "product_genre": ["asin", "genre_id", "source"],
    "entity_genre": ["entity_id", "genre_id", "source"],
    "person": ["person_id"],
    "person_alias": ["person_id", "raw_name"],
    "entity_person": ["entity_id", "person_id", "role"],
}

# 外键：(检查名, 子表, 子列, 父表, 父列)
FOREIGN_KEYS = [
    ("FK_review_asin", "review", "asin", "product", "asin"),
    ("FK_entity_product_entity", "entity_product", "entity_id", "entity", "entity_id"),
    ("FK_entity_product_product", "entity_product", "asin", "product", "asin"),
    ("FK_product_genre_asin", "product_genre", "asin", "product", "asin"),
    ("FK_product_genre_genre", "product_genre", "genre_id", "genre_dim", "genre_id"),
    ("FK_entity_genre_entity", "entity_genre", "entity_id", "entity", "entity_id"),
    ("FK_entity_genre_genre", "entity_genre", "genre_id", "genre_dim", "genre_id"),
    ("FK_entity_person_entity", "entity_person", "entity_id", "entity", "entity_id"),
    ("FK_entity_person_person", "entity_person", "person_id", "person", "person_id"),
    ("FK_person_alias_person", "person_alias", "person_id", "person", "person_id"),
]

# 空值检查：(检查名, 表, 列)
NULL_CHECKS = [
    ("null_review_rating", "review", "rating"),
    ("null_review_date", "review", "review_date"),
    ("null_entity_year", "entity", "year"),
    ("null_entity_tconst", "entity", "tconst"),
    ("null_person_name", "person", "name"),
    ("null_entity_person_ordering", "entity_person", "ordering"),
]

# 值域检查：(检查名, 表, 列, 条件 SQL)
RANGE_CHECKS = [
    ("range_rating_1_5", "review", "rating", "rating IS NOT NULL AND (rating < 1 OR rating > 5)"),
    ("range_entity_year", "entity", "year", "year IS NOT NULL AND (year < 1800 OR year > 2030)"),
    (
        "range_entity_person_role",
        "entity_person",
        "role",
        "role NOT IN ('director', 'actor')",
    ),
]

# 分区覆盖检查：(表, 期望分区数下限)
PARTITION_EXPECTATIONS = {"product": 1, "review": 1}


def build_session():
    return hadoop_env.spark_builder("movie_dw_quality").getOrCreate()


def check_rows(spark, manifest_counts: dict[str, int]) -> dict[str, dict]:
    """行数检查。"""
    tables = {}
    for table in TABLES:
        actual = int(spark.sql(f"SELECT COUNT(*) AS n FROM movie_dw.{table}").first()["n"])
        expected = manifest_counts.get(table)
        tables[table] = {
            "rows": actual,
            "expected": expected,
            "status": "pass" if expected is None or actual == expected else "fail",
        }
    return tables


def check_primary_keys(spark, skip_expensive: bool) -> list[dict]:
    results = []
    for table, keys in PRIMARY_KEYS.items():
        if skip_expensive and table in ("review", "entity_person", "person_alias"):
            continue
        key_sql = ", ".join(keys)
        dup = int(
            spark.sql(
                f"""
                SELECT COUNT(*) AS n FROM (
                  SELECT {key_sql}, COUNT(*) AS c
                  FROM movie_dw.{table}
                  GROUP BY {key_sql}
                  HAVING COUNT(*) > 1
                )
                """
            ).first()["n"]
        )
        results.append(
            {
                "id": f"PK_{table}",
                "type": "uniqueness",
                "table": table,
                "columns": keys,
                "failed_rows": dup,
                "status": "pass" if dup == 0 else "fail",
            }
        )
    return results


def check_foreign_keys(spark, skip_expensive: bool) -> list[dict]:
    results = []
    for name, child, child_col, parent, parent_col in FOREIGN_KEYS:
        if skip_expensive and child == "review":
            continue
        orphans = int(
            spark.sql(
                f"""
                SELECT COUNT(*) AS n
                FROM movie_dw.{child} AS c
                LEFT ANTI JOIN movie_dw.{parent} AS p
                  ON c.{child_col} = p.{parent_col}
                """
            ).first()["n"]
        )
        results.append(
            {
                "id": name,
                "type": "referential_integrity",
                "table": child,
                "column": child_col,
                "references": f"{parent}.{parent_col}",
                "failed_rows": orphans,
                "status": "pass" if orphans == 0 else "fail",
            }
        )
    return results


def check_nulls(spark) -> list[dict]:
    results = []
    for name, table, column in NULL_CHECKS:
        row = spark.sql(
            f"""
            SELECT
              COUNT(*) AS total,
              COUNT(*) FILTER (WHERE {column} IS NULL) AS nulls
            FROM movie_dw.{table}
            """
        ).first()
        total, nulls = int(row["total"]), int(row["nulls"])
        rate = round(nulls / total, 6) if total else 0.0
        results.append(
            {
                "id": name,
                "type": "null_rate",
                "table": table,
                "column": column,
                "null_rows": nulls,
                "null_rate": rate,
                "status": "info",
            }
        )
    return results


def check_ranges(spark) -> list[dict]:
    results = []
    for name, table, column, condition in RANGE_CHECKS:
        failed = int(
            spark.sql(
                f"SELECT COUNT(*) AS n FROM movie_dw.{table} WHERE {condition}"
            ).first()["n"]
        )
        results.append(
            {
                "id": name,
                "type": "validity",
                "table": table,
                "column": column,
                "failed_rows": failed,
                "status": "pass" if failed == 0 else "fail",
            }
        )
    return results


def check_partitions(spark) -> list[dict]:
    results = []
    for table, minimum in PARTITION_EXPECTATIONS.items():
        partitions = spark.sql(f"SHOW PARTITIONS movie_dw.{table}").collect()
        count = len(partitions)
        results.append(
            {
                "id": f"PARTITION_{table}",
                "type": "partition_coverage",
                "table": table,
                "partitions": count,
                "expected_min": minimum,
                "status": "pass" if count >= minimum else "fail",
            }
        )
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description="生成分布式数仓质量报告")
    parser.add_argument(
        "--skip-expensive",
        action="store_true",
        help="跳过 review / entity_person / person_alias 的逐行检查",
    )
    args = parser.parse_args()

    if not MANIFEST.exists():
        print(f"manifest 不存在：{MANIFEST}", file=sys.stderr)
        return 1
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    manifest_counts = {k: int(v) for k, v in manifest.get("counts", {}).items()}

    spark = build_session()
    spark.sparkContext.setLogLevel(os.environ.get("SPARK_LOG_LEVEL", "ERROR"))
    print(f"Spark {spark.version}")

    try:
        print("行数检查...")
        tables = check_rows(spark, manifest_counts)

        print("主键检查...")
        pk_checks = check_primary_keys(spark, args.skip_expensive)

        print("外键检查...")
        fk_checks = check_foreign_keys(spark, args.skip_expensive)

        print("空值检查...")
        null_checks = check_nulls(spark)

        print("值域检查...")
        range_checks = check_ranges(spark)

        print("分区覆盖检查...")
        partition_checks = check_partitions(spark)
    finally:
        spark.stop()

    table_checks = [
        {
            "id": f"ROWS_{table}",
            "type": "row_count",
            "table": table,
            "failed_rows": (
                None
                if info["expected"] is None
                else abs(info["rows"] - info["expected"])
            ),
            "status": info["status"],
        }
        for table, info in tables.items()
    ]

    checks = table_checks + pk_checks + fk_checks + null_checks + range_checks + partition_checks
    graded = [c for c in checks if c["status"] in ("pass", "fail")]
    passed = sum(1 for c in graded if c["status"] == "pass")

    report = {
        "engine": "distributed",
        "engine_version": f"Spark {os.environ.get('SPARK_VERSION', '3.5.10')}",
        "dataset_scope": (
            "sample" if "sample" in hadoop_env.warehouse_dir().name.lower() else "full"
        ),
        "dataset_version": manifest.get("dataset_version"),
        "loaded_at": datetime.now(timezone.utc).astimezone().isoformat(),
        "tables": tables,
        "checks": checks,
        "summary": {
            "total": len(graded),
            "passed": passed,
            "failed": len(graded) - passed,
            "informational": len(checks) - len(graded),
        },
    }

    QUALITY_DIR.mkdir(parents=True, exist_ok=True)
    out = QUALITY_DIR / "quality_report.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print()
    print(f"{'check':<40} {'status':<8} failed")
    print("-" * 60)
    for check in checks:
        failed = check.get("failed_rows", check.get("partitions", "-"))
        print(f"{check['id']:<40} {check['status']:<8} {failed}")

    print()
    print(f"总计 {report['summary']['total']} 项："
          f"通过 {passed}，失败 {report['summary']['failed']}")
    print(f"已写入 {out.relative_to(REPO_ROOT).as_posix()}")
    return 0 if report["summary"]["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
