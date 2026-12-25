#!/usr/bin/env python3
"""建表并装载 Parquet（H3）。

流程：
    1. 启动 SparkSession（Hive catalog + 嵌入式 Derby，配置见 hadoop_env.spark_builder）
    2. 执行 ddl/01_create_tables.sql
    3. 分区表显式注册分区（ADD PARTITION）
    4. 统计行数，写 warehouse/distributed/quality/counts.json
    5. ANALYZE TABLE 收集统计信息（CBO 依赖）

关于 catalog：
    装载脚本与 adapter.py 必须共用 hadoop_env.spark_builder，使用相同的
    catalog、metastore 与 warehouse 目录，否则适配器查不到这里建的表。

前提：先跑 export_parquet.py 生成 Parquet。

用法：
    python warehouse/distributed/load/init_tables.py
    python warehouse/distributed/load/init_tables.py --skip-analyze
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from warehouse.distributed import hadoop_env  # noqa: E402

DISTRIBUTED = REPO_ROOT / "warehouse" / "distributed"
DDL_DIR = DISTRIBUTED / "ddl"
QUALITY_DIR = DISTRIBUTED / "quality"


def data_root() -> Path:
    """Parquet 根目录（各表在其下的子目录里）。

    默认 warehouse/distributed/data；可用 DISTRIBUTED_WAREHOUSE 覆盖，
    以便在全量与抽样两套数据之间切换而不互相污染。
    必须与 hadoop_env.warehouse_dir() 保持一致，否则 metastore 与
    Parquet 位置对不上。
    """
    return hadoop_env.warehouse_dir()


def parquet_root() -> Path:
    return data_root() / "movie_dw.db"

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

PARTITIONED = ["product", "review"]


def build_session():
    # 与 warehouse/distributed/adapter.py 共用同一份 catalog/metastore 配置，
    # 否则这里建的表查询端看不到。
    return hadoop_env.spark_builder("movie_dw_init").getOrCreate()


def split_statements(text: str) -> list[str]:
    """按分号拆分 SQL，忽略行注释与引号内的分号。"""
    cleaned = "\n".join(
        line for line in text.splitlines() if not line.strip().startswith("--")
    )
    statements: list[str] = []
    buffer: list[str] = []
    in_quote = False
    for char in cleaned:
        if char == "'":
            in_quote = not in_quote
            buffer.append(char)
        elif char == ";" and not in_quote:
            statement = "".join(buffer).strip()
            if statement:
                statements.append(statement)
            buffer = []
        else:
            buffer.append(char)
    tail = "".join(buffer).strip()
    if tail:
        statements.append(tail)
    return statements


def run_ddl(spark) -> None:
    # 把 __DATA_ROOT__ 换成 Parquet 根目录的 file:// URI，
    # 避免在 DDL 里硬编码本机绝对路径。
    root = parquet_root().resolve().as_posix()
    total = 0
    for path in sorted(DDL_DIR.glob("*.sql")):
        text = path.read_text(encoding="utf-8").replace(
            "__DATA_ROOT__", f"file:///{root}"
        )
        statements = split_statements(text)
        for statement in statements:
            spark.sql(statement)
        total += len(statements)
        print(f"  {path.name}: {len(statements)} 条语句")
    print(f"DDL 执行完成，共 {total} 条语句")


def discover_partitions(table: str) -> list[tuple]:
    """扫描 Parquet 目录，返回分区值元组列表。"""
    base = parquet_root() / table
    if not base.exists():
        return []

    partitions: set[tuple] = set()
    for path in base.rglob("*.parquet"):
        parts = path.relative_to(base).parts[:-1]
        values = []
        for part in parts:
            if "=" not in part:
                continue
            _, _, raw = part.partition("=")
            values.append(raw)
        if values:
            partitions.add(tuple(values))
    return sorted(partitions)


def register_partitions(spark, table: str) -> int:
    """显式 ADD PARTITION。

    Parquet 目录是 pyarrow 按 hive 风格写的（col=value/），但 DDL 建的是
    外部表，Spark 不会自动发现已有分区。这里扫描目录后逐条注册。
    不用 MSCK REPAIR TABLE：它要求分区目录符合 Hive 的路径约定，
    且在某些 catalog 实现下行为不一致，显式注册更可控。
    """
    partitions = discover_partitions(table)
    if not partitions:
        return 0

    # 分区列类型：product.v8_class 是 STRING；review 两个都是 INT
    if table == "product":
        specs = [f"v8_class='{p[0]}'" for p in partitions]
    else:
        specs = [f"review_year={p[0]}, review_month={p[1]}" for p in partitions]

    for spec in specs:
        spark.sql(f"ALTER TABLE movie_dw.{table} ADD PARTITION ({spec})")
    return len(specs)


def collect_counts(spark) -> dict[str, int]:
    counts = {}
    for table in TABLES:
        try:
            row = spark.sql(f"SELECT COUNT(*) AS n FROM movie_dw.{table}").first()
            counts[table] = int(row["n"])
        except Exception as exc:  # noqa: BLE001
            print(f"  {table}: 统计失败 {type(exc).__name__}: {exc}")
    return counts


def analyze(spark) -> None:
    for table in TABLES:
        try:
            spark.sql(f"ANALYZE TABLE movie_dw.{table} COMPUTE STATISTICS")
        except Exception as exc:  # noqa: BLE001
            print(f"  {table}: ANALYZE 失败 {type(exc).__name__}")
    print("统计信息已收集")


def drop_all_tables(spark) -> None:
    """删除 movie_dw 下全部表，用于 DDL 变更后重建。

    CREATE EXTERNAL TABLE IF NOT EXISTS 不会更新已存在表的元数据，
    表定义改了（例如去掉分桶）必须显式 DROP 再建。
    只删元数据，Parquet 文件保留在磁盘上。
    """
    spark.sql("CREATE DATABASE IF NOT EXISTS movie_dw")
    names = [
        row["tableName"]
        for row in spark.sql("SHOW TABLES IN movie_dw").collect()
    ]
    for name in names:
        spark.sql(f"DROP TABLE IF EXISTS movie_dw.{name}")
    print(f"已删除 {len(names)} 张表（Parquet 文件保留）")


def main() -> int:
    parser = argparse.ArgumentParser(description="建表并装载 Parquet")
    parser.add_argument("--skip-analyze", action="store_true", help="跳过 ANALYZE")
    parser.add_argument(
        "--recreate",
        action="store_true",
        help="先删除已有表再重建（DDL 变更后使用）",
    )
    args = parser.parse_args()

    if not sorted(DDL_DIR.glob("*.sql")):
        print(f"DDL 不存在：{DDL_DIR}", file=sys.stderr)
        return 1
    if not parquet_root().exists():
        print(
            f"Parquet 数据不存在：{parquet_root()}\n"
            "请先运行：\n"
            "  python warehouse/distributed/load/export_parquet.py",
            file=sys.stderr,
        )
        return 1

    spark = build_session()
    spark.sparkContext.setLogLevel(os.environ.get("SPARK_LOG_LEVEL", "ERROR"))
    print(f"Spark {spark.version}")

    try:
        if args.recreate:
            drop_all_tables(spark)

        run_ddl(spark)

        print("\n分区注册：")
        for table in PARTITIONED:
            count = register_partitions(spark, table)
            print(f"  {table}: {count} 个分区")

        if not args.skip_analyze:
            print("\n收集统计信息：")
            analyze(spark)

        print("\n行数统计：")
        counts = collect_counts(spark)
        for table in TABLES:
            print(f"  {table:<16} {counts.get(table, 0):>10,}")

        QUALITY_DIR.mkdir(parents=True, exist_ok=True)
        payload = {
            "engine": "distributed",
            "loaded_at": datetime.now(timezone.utc).astimezone().isoformat(),
            "tables": counts,
        }
        (QUALITY_DIR / "counts.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        print(f"\n已写入 {(QUALITY_DIR / 'counts.json').relative_to(REPO_ROOT).as_posix()}")
    finally:
        spark.stop()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
