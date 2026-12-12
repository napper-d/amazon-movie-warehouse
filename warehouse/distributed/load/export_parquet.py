#!/usr/bin/env python3
"""SQLite 交付包 → Parquet 导出（H2）。

把 10 张业务表从交付包导出为 Parquet，供 Spark 外部表读取。
字段与类型已按交付包真实 schema（PRAGMA table_info）核对。

分区设计（与 ddl/01_create_tables.sql 一致）：
    review  -> review_year=YYYY/review_month=M/   （由 review_date 派生）
    product -> v8_class=<class>/

设计原则：
1. 交付包只读（mode=ro），任何写操作都不会落回源库；
2. 可重复执行：目标目录存在时先清理；
3. 类型转换在导出时完成（DATE、BIGINT、DOUBLE），Spark 侧不再二次转换；
4. 空值统一为 Parquet NULL。

内存控制：review.body 是大文本，默认分块导出，避免一次性读进内存。

用法：
    python warehouse/distributed/load/export_parquet.py
    python warehouse/distributed/load/export_parquet.py --tables review
    python warehouse/distributed/load/export_parquet.py --limit 100000   # 小样本调试
"""
from __future__ import annotations

import argparse
import shutil
import sqlite3
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from warehouse.distributed import hadoop_env  # noqa: E402

# 与 init_tables.py / adapter.py 使用同一套目录约定：
#   parquet 根 = <DISTRIBUTED_WAREHOUSE>/movie_dw.db
# 这样切换全量/抽样只需改一个环境变量。
DEFAULT_OUTPUT = hadoop_env.warehouse_dir() / "movie_dw.db"

# 导出顺序：维表 → 桥表 → 事实表
TABLES = [
    "genre_dim",
    "product",
    "entity",
    "entity_product",
    "product_genre",
    "entity_genre",
    "person",
    "person_alias",
    "entity_person",
    "review",
]

# 分区表：分区列 -> 分区目录
PARTITIONS = {
    "review": ["review_year", "review_month"],
    "product": ["v8_class"],
}

# 分桶表：Spark 侧写 Parquet 时按这些键分桶
BUCKETED = {
    "person": "person_id",
    "person_alias": "person_id",
    "entity_person": "entity_id",
}

# 类型覆盖：SQLite 声明类型与目标不一致的列
# review_date 是 TEXT 'YYYY-MM-DD'，Spark 侧用 DATE
DATE_COLUMNS = {"review": {"review_date"}}
BIGINT_COLUMNS = {"review": {"review_id"}}

# 大表分块，避免 body 全文一次性进内存
CHUNKED = {"review"}
CHUNK_SIZE = 100_000


def connect_readonly(path: Path) -> sqlite3.Connection:
    uri = f"{path.resolve().as_uri()}?mode=ro"
    connection = sqlite3.connect(uri, uri=True)
    connection.execute("PRAGMA query_only=ON")
    return connection


def table_columns(connection: sqlite3.Connection, table: str) -> list[str]:
    rows = connection.execute(f"PRAGMA table_info({table})").fetchall()
    return [row[1] for row in rows]


def select_sql(table: str, columns: list[str]) -> str:
    """生成带分区列派生的 SELECT。"""
    quoted = ", ".join(f'"{name}"' for name in columns)
    if table == "review":
        return (
            f"SELECT {quoted}, "
            f"CAST(strftime('%Y', review_date) AS INTEGER) AS review_year, "
            f"CAST(strftime('%m', review_date) AS INTEGER) AS review_month "
            f"FROM review"
        )
    return f"SELECT {quoted} FROM {table}"


# SQLite 声明类型 → Parquet 类型。空表或全 NULL 列无法靠推断，必须显式声明。
_SQLITE_TYPE_MAP = {
    "TEXT": "string",
    "INTEGER": "int64",
    "REAL": "double",
    "BLOB": "binary",
}


def _arrow_type_for(sqlite_type: str):
    """把 SQLite 声明类型映射成 pyarrow 类型；未知类型回退 string。"""
    import pyarrow as pa

    upper = (sqlite_type or "").upper()
    for key, target in _SQLITE_TYPE_MAP.items():
        if key in upper:
            return {"string": pa.string(), "int64": pa.int64(),
                    "double": pa.float64(), "binary": pa.binary()}[target]
    return pa.string()


def to_arrow(
    table: str,
    column_names: list[str],
    rows: list[tuple],
    column_types: dict[str, str] | None = None,
):
    """SQLite 行 → pyarrow Table。

    类型来源优先级：
      1. DATE_COLUMNS / BIGINT_COLUMNS 覆盖（review_date、review_id）；
      2. PRAGMA table_info 的声明类型；
      3. 回退 string。

    显式声明类型是必须的：全 NULL 的列（如 genre_dim.parent_id）交给
    pa.array 推断会得到 null 类型，Spark 按 STRING 读时列类型不匹配。
    """
    import datetime

    import pyarrow as pa

    column_types = column_types or {}
    date_cols = DATE_COLUMNS.get(table, set())
    bigint_cols = BIGINT_COLUMNS.get(table, set())

    arrays = []
    for index, name in enumerate(column_names):
        values = [row[index] for row in rows]
        if name in date_cols:
            # 'YYYY-MM-DD' -> date32；非法值/空值转 NULL
            parsed = []
            for value in values:
                if value is None:
                    parsed.append(None)
                    continue
                try:
                    parsed.append(datetime.date.fromisoformat(str(value)[:10]))
                except ValueError:
                    parsed.append(None)
            arrays.append(pa.array(parsed, type=pa.date32()))
        elif name in bigint_cols:
            arrays.append(pa.array(values, type=pa.int64()))
        else:
            target_type = _arrow_type_for(column_types.get(name, ""))
            # SQLite 是动态类型：声明 REAL 的列可能存了整数，声明 INTEGER 的列
            # 也可能存了浮点。pyarrow 的严格类型检查会报
            # "Expected bytes, got a 'int' object"，这里先按目标类型归一化。
            if pa.types.is_floating(target_type):
                values = [None if v is None else float(v) for v in values]
            elif pa.types.is_integer(target_type):
                values = [None if v is None else int(v) for v in values]
            elif pa.types.is_string(target_type):
                values = [None if v is None else str(v) for v in values]
            arrays.append(pa.array(values, type=target_type))

    return pa.Table.from_arrays(arrays, names=column_names)


def write_partitioned(table_name: str, table, target: Path) -> None:
    import pyarrow.parquet as pq

    partition_cols = PARTITIONS[table_name]
    pq.write_to_dataset(
        table,
        root_path=str(target),
        partition_cols=partition_cols,
        compression="snappy",
    )


def export_table(
    connection: sqlite3.Connection,
    table: str,
    output_root: Path,
    limit: int | None,
) -> int:
    import pyarrow.parquet as pq

    target = output_root / table
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True, exist_ok=True)

    columns = table_columns(connection, table)
    column_types = {
        row[1]: (row[2] or "")
        for row in connection.execute(f"PRAGMA table_info({table})").fetchall()
    }
    sql = select_sql(table, columns)
    if limit:
        sql = f"{sql} LIMIT {int(limit)}"

    cursor = connection.execute(sql)
    all_columns = [description[0] for description in cursor.description]

    if table in CHUNKED and not limit:
        # 分块：每块写一个 part 文件，分区目录由 pyarrow 自动创建
        total = 0
        part = 0
        while True:
            rows = cursor.fetchmany(CHUNK_SIZE)
            if not rows:
                break
            arrow_table = to_arrow(table, all_columns, rows, column_types)
            part += 1
            pq.write_to_dataset(
                arrow_table,
                root_path=str(target),
                partition_cols=PARTITIONS[table],
                compression="snappy",
            )
            total += len(rows)
            print(f"    {table}: 已导出 {total:,} 行", end="\r")
        print()
    else:
        rows = cursor.fetchall()
        if not rows:
            print(f"  {table}: 0 行")
            return 0
        arrow_table = to_arrow(table, all_columns, rows, column_types)
        total = len(rows)

        if table in PARTITIONS:
            write_partitioned(table, arrow_table, target)
        else:
            pq.write_table(
                arrow_table,
                target / "part-00000.parquet",
                compression="snappy",
            )

    size_mb = sum(
        f.stat().st_size for f in target.rglob("*.parquet")
    ) / 1024 / 1024
    print(
        f"  {table}: {total:,} 行 → "
        f"{target.relative_to(REPO_ROOT).as_posix()} ({size_mb:.1f} MB)"
    )
    return total


def main() -> int:
    parser = argparse.ArgumentParser(description="SQLite → Parquet 导出")
    parser.add_argument(
        "--source", type=Path, default=None, help="交付包 SQLite；默认读 MOVIE_DATA_DB"
    )
    parser.add_argument(
        "--output", type=Path, default=DEFAULT_OUTPUT, help="Parquet 输出根目录"
    )
    parser.add_argument("--tables", nargs="*", help="只导出指定表，默认全部")
    parser.add_argument("--limit", type=int, default=None, help="每表行数上限（调试用）")
    args = parser.parse_args()

    from scripts.config import get_path

    try:
        source = (args.source or get_path("MOVIE_DATA_DB", required=True)).resolve()
    except RuntimeError as exc:
        print(exc, file=sys.stderr)
        return 2

    if not source.exists():
        print(f"交付包不存在：{source}", file=sys.stderr)
        return 1

    try:
        import pyarrow  # noqa: F401
    except ImportError:
        print("缺少 pyarrow，请先：pip install pyarrow", file=sys.stderr)
        return 1

    tables = args.tables or TABLES
    unknown = sorted(set(tables) - set(TABLES))
    if unknown:
        print(f"未知表：{', '.join(unknown)}", file=sys.stderr)
        return 2

    output_root = args.output.resolve()
    output_root.mkdir(parents=True, exist_ok=True)

    print(f"源：{source}")
    print(f"输出：{output_root}")
    print()

    connection = connect_readonly(source)
    try:
        total = 0
        for table in tables:
            total += export_table(connection, table, output_root, args.limit)
    finally:
        connection.close()

    print()
    print(f"导出完成，共 {total:,} 行")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
