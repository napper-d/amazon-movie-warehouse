#!/usr/bin/env python3
"""装载跨语言片名查询扩展版（extended/full 9169）的 title_lookup.csv。

只向已装载全量业务表的 PostgreSQL 库新增一张 title_lookup_9169 表，
不重装原来的 10 张业务表。步骤：
  1. 校验 CSV 的 SHA-256、表头、行数、键数、实体数和一词多作品键数；
  2. 在目标 schema 建表（联合主键 + entity_id 外键）；
  3. 在一个事务内清空旧映射并 COPY 全部行，重复装载同一版后总量不变；
  4. 回读校验行数、主键、孤儿数，并逐行核对表内容与 CSV 一致；
  5. 从表导出 pairs.csv（normalized_title, entity_id，含表头、全部映射），
     供 9169 工具包 check.py --pairs 核对。

用法：
    python warehouse/relational/load/load_title_lookup.py --lookup D:/data/title_lookup.csv
    python warehouse/relational/load/load_title_lookup.py --lookup ... --check-only
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import os
import sys
from collections import Counter
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.config import load_dotenv  # noqa: E402

TITLE_LOOKUP_SHA256 = "41acd7fa680aa815c2803bb4b0c4a2735945343169996b59b291be5f7e4a3f96"
FIELDS = ["normalized_title", "entity_id", "alias_title", "tconst", "source"]
EXPECTED_ROWS = 14299
EXPECTED_KEYS = 14057
EXPECTED_ENTITIES = 9169
EXPECTED_AMBIGUOUS_KEYS = 224
EXPECTED_BASE_ENTITIES = 109402
DEFAULT_SCHEMA = "relational_full"
TABLE_NAME = "title_lookup_9169"
DDL_FILE = REPO_ROOT / "warehouse" / "relational" / "ddl" / "012_title_lookup_9169.sql"
DEFAULT_PAIRS = REPO_ROOT / "data" / "title_lookup_pairs.csv"
DEFAULT_LOOKUP_CANDIDATES = (
    REPO_ROOT / "data" / "title_lookup.csv",
    REPO_ROOT / "title_search_9169" / "title_lookup.csv",
    REPO_ROOT / "title_search_9169" / "extended" / "full" / "title_lookup.csv",
)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def resolve_lookup_path(raw: str | None) -> Path:
    if raw:
        return Path(raw).expanduser().resolve()
    env = os.environ.get("TITLE_LOOKUP_CSV")
    if env:
        return Path(env).expanduser().resolve()
    for candidate in DEFAULT_LOOKUP_CANDIDATES:
        if candidate.exists():
            return candidate.resolve()
    return DEFAULT_LOOKUP_CANDIDATES[0]


def render_schema(text: str, schema: str) -> str:
    """把 DDL 里的默认 schema 前缀换成目标 schema（例如 public）。"""
    if schema == DEFAULT_SCHEMA:
        return text
    return text.replace(DEFAULT_SCHEMA, schema)


def read_lookup(path: Path) -> tuple[dict, list[tuple[str, ...]]]:
    """在进入 PostgreSQL 前先用标准库核对文件版本和映射结构。"""
    if not path.is_file():
        raise FileNotFoundError(
            f"title_lookup.csv 不存在：{path}\n"
            "请向 R1 获取 9169 扩展版成品表，或按工具包说明第 6 节本地生成。"
        )

    digest = sha256_file(path)
    if digest != TITLE_LOOKUP_SHA256:
        raise ValueError(
            "title_lookup.csv 与 9169 扩展版不一致，不能导入。\n"
            f"  期望 SHA-256：{TITLE_LOOKUP_SHA256}\n"
            f"  实际 SHA-256：{digest}\n"
            "请核对版本、范围和文件编码（不要用 Excel 另存）。"
        )

    raw = path.read_bytes()
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8"), newline=""))
    if reader.fieldnames != FIELDS:
        raise ValueError(
            f"title_lookup.csv 列名或顺序有误：{reader.fieldnames}，期望 {FIELDS}"
        )

    rows: list[tuple[str, ...]] = []
    pairs: list[tuple[str, str]] = []
    for index, row in enumerate(reader, start=2):
        if None in row:
            raise ValueError(f"第 {index} 行列数多于表头")
        for column in FIELDS:
            if row.get(column) is None:
                raise ValueError(f"第 {index} 行缺少列 {column}")
        key = row["normalized_title"]
        entity_id = row["entity_id"]
        if not key or not entity_id:
            raise ValueError(f"第 {index} 行有空键：{key!r}, {entity_id!r}")
        pairs.append((key, entity_id))
        rows.append(tuple(row[column] for column in FIELDS))

    if len(rows) != EXPECTED_ROWS:
        raise ValueError(f"title_lookup.csv 行数 {len(rows)}，期望 {EXPECTED_ROWS}")
    if len(set(pairs)) != len(pairs):
        raise ValueError("title_lookup.csv 存在重复的 (normalized_title, entity_id)")

    key_frequency = Counter(key for key, _ in pairs)
    ambiguous_keys = sum(1 for count in key_frequency.values() if count > 1)
    distinct_keys = len(key_frequency)
    distinct_entities = len({entity_id for _, entity_id in pairs})

    if distinct_keys != EXPECTED_KEYS:
        raise ValueError(f"不同 normalized_title = {distinct_keys}，期望 {EXPECTED_KEYS}")
    if distinct_entities != EXPECTED_ENTITIES:
        raise ValueError(f"不同 entity_id = {distinct_entities}，期望 {EXPECTED_ENTITIES}")
    if ambiguous_keys != EXPECTED_AMBIGUOUS_KEYS:
        raise ValueError(
            f"关联多个作品的检索键 = {ambiguous_keys}，期望 {EXPECTED_AMBIGUOUS_KEYS}"
        )

    info = {
        "path": str(path),
        "sha256": digest,
        "rows": len(rows),
        "distinct_keys": distinct_keys,
        "distinct_entities": distinct_entities,
        "ambiguous_keys": ambiguous_keys,
    }
    return info, rows


def _table(schema: str):
    from psycopg import sql

    return sql.Identifier(schema, TABLE_NAME)


def inspect_table(cursor, schema: str) -> dict:
    """回读目标表并核对行数、主键、外键孤儿与覆盖计数。"""
    from psycopg import sql

    table = _table(schema)
    entity = sql.Identifier(schema, "entity")

    cursor.execute(
        sql.SQL(
            "SELECT COUNT(*), COUNT(DISTINCT normalized_title), COUNT(DISTINCT entity_id) FROM {}"
        ).format(table)
    )
    rows, keys, entities = cursor.fetchone()
    cursor.execute(
        sql.SQL(
            "SELECT COUNT(*) FROM (SELECT normalized_title FROM {} GROUP BY normalized_title HAVING COUNT(*) > 1) AS a"
        ).format(table)
    )
    ambiguous_keys = cursor.fetchone()[0]
    cursor.execute(
        sql.SQL(
            "SELECT COUNT(*) FROM (SELECT normalized_title, entity_id FROM {} GROUP BY normalized_title, entity_id HAVING COUNT(*) > 1) AS a"
        ).format(table)
    )
    duplicate_pairs = cursor.fetchone()[0]
    cursor.execute(
        sql.SQL(
            "SELECT COUNT(*) FROM {} AS a LEFT JOIN {} AS e ON e.entity_id = a.entity_id WHERE e.entity_id IS NULL"
        ).format(table, entity)
    )
    orphans = cursor.fetchone()[0]

    counts = {
        "rows": rows,
        "distinct_keys": keys,
        "distinct_entities": entities,
        "ambiguous_keys": ambiguous_keys,
        "duplicate_pairs": duplicate_pairs,
        "orphans": orphans,
    }
    expected = {
        "rows": EXPECTED_ROWS,
        "distinct_keys": EXPECTED_KEYS,
        "distinct_entities": EXPECTED_ENTITIES,
        "ambiguous_keys": EXPECTED_AMBIGUOUS_KEYS,
        "duplicate_pairs": 0,
        "orphans": 0,
    }
    if counts != expected:
        raise ValueError(f"装载结果计数异常：实际 {counts}，期望 {expected}")
    return counts


def read_back_rows(cursor, schema: str) -> list[tuple[str, ...]]:
    from psycopg import sql

    columns = sql.SQL(", ").join(sql.Identifier(column) for column in FIELDS)
    cursor.execute(
        sql.SQL("SELECT {} FROM {} ORDER BY normalized_title, entity_id").format(
            columns, _table(schema)
        )
    )
    return [tuple(row) for row in cursor.fetchall()]


def export_pairs(cursor, schema: str, pairs_path: Path) -> int:
    pairs_path.parent.mkdir(parents=True, exist_ok=True)
    from psycopg import sql

    cursor.execute(
        sql.SQL(
            "SELECT normalized_title, entity_id FROM {} ORDER BY normalized_title, entity_id"
        ).format(_table(schema))
    )
    count = 0
    with pairs_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["normalized_title", "entity_id"])
        for normalized_title, entity_id in cursor:
            writer.writerow([normalized_title, entity_id])
            count += 1
    if count != EXPECTED_ROWS:
        raise ValueError(f"导出的 pairs 行数 {count}，期望 {EXPECTED_ROWS}")
    return count


def load_rows(connection, schema: str, rows: list[tuple[str, ...]]) -> dict:
    """在事务内建表、替换映射并回读核对；返回计数。"""
    from psycopg import sql

    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT to_regclass(%s)",
            (f"{schema}.entity",),
        )
        if cursor.fetchone()[0] is None:
            raise ValueError(f"目标 schema 缺少 entity 表：{schema}.entity；请先装载全量业务表")
        cursor.execute(
            sql.SQL("SELECT COUNT(*) FROM {}").format(sql.Identifier(schema, "entity"))
        )
        base_entities = cursor.fetchone()[0]
        if base_entities != EXPECTED_BASE_ENTITIES:
            raise ValueError(
                f"{schema}.entity 有 {base_entities} 行，期望 {EXPECTED_BASE_ENTITIES}；"
                "请确认目标是 20261202 全量库，而不是抽样库"
            )

        ddl = render_schema(DDL_FILE.read_text(encoding="utf-8"), schema)
        cursor.execute(ddl)
        cursor.execute(
            """
            SELECT column_name FROM information_schema.columns
            WHERE table_schema = %s AND table_name = %s
            ORDER BY ordinal_position
            """,
            (schema, TABLE_NAME),
        )
        columns = [row[0] for row in cursor.fetchall()]
        if columns != FIELDS:
            raise ValueError(f"目标表列名 {columns} 与期望 {FIELDS} 不一致，请先核对旧表结构")

        cursor.execute(sql.SQL("TRUNCATE TABLE {}").format(_table(schema)))
        copy_statement = sql.SQL("COPY {} ({}) FROM STDIN").format(
            _table(schema),
            sql.SQL(", ").join(sql.Identifier(column) for column in FIELDS),
        )
        with cursor.copy(copy_statement) as copy:
            for row in rows:
                copy.write_row(row)

        counts = inspect_table(cursor, schema)
        loaded_rows = read_back_rows(cursor, schema)
        if sorted(loaded_rows) != sorted(rows):
            raise ValueError("装载内容与 CSV 不一致（回读逐行比较失败）")
    return counts


def main() -> int:
    parser = argparse.ArgumentParser(description="装载 9169 扩展版 title_lookup.csv 到 PostgreSQL")
    parser.add_argument(
        "--lookup",
        default=None,
        help="title_lookup.csv 路径；默认读取 TITLE_LOOKUP_CSV、data/title_lookup.csv 或工具包目录",
    )
    parser.add_argument(
        "--pairs-out",
        type=Path,
        default=None,
        help="导出的 pairs.csv 路径，默认 data/title_lookup_pairs.csv",
    )
    parser.add_argument(
        "--schema",
        help="目标 schema，默认读取 RELATIONAL_SCHEMA，再回退 relational_full",
    )
    parser.add_argument(
        "--check-only",
        action="store_true",
        help="不写入，只核对已有 title_lookup_9169 表并导出 pairs.csv",
    )
    args = parser.parse_args()

    try:
        load_dotenv()
        lookup_path = resolve_lookup_path(args.lookup)
        info, rows = read_lookup(lookup_path)
        print("title_lookup.csv 校验通过")
        print(f"  SHA-256       : {info['sha256']}")
        print(f"  映射行数      : {info['rows']}")
        print(f"  不同检索键    : {info['distinct_keys']}")
        print(f"  不同 entity_id: {info['distinct_entities']}")
        print(f"  一词多作品键  : {info['ambiguous_keys']}")

        dsn = os.environ.get("RELATIONAL_DSN")
        if not dsn:
            raise RuntimeError("请设置 PostgreSQL 连接变量 RELATIONAL_DSN（可写在 .env）")
        schema = args.schema or os.environ.get("RELATIONAL_SCHEMA") or DEFAULT_SCHEMA
        if not (schema.isidentifier() and schema.islower()):
            raise ValueError(f"非法 schema 名称：{schema}")
        pairs_path = (args.pairs_out or DEFAULT_PAIRS).expanduser().resolve()

        import psycopg

        connection = psycopg.connect(dsn)
        try:
            if args.check_only:
                with connection.cursor() as cursor:
                    counts = inspect_table(cursor, schema)
                print("已有 title_lookup_9169 表核对通过（check-only，未写入）")
            else:
                with connection.transaction():
                    counts = load_rows(connection, schema, rows)
                print("装载校验通过")
            with connection.cursor() as cursor:
                exported = export_pairs(cursor, schema, pairs_path)
        finally:
            connection.close()

        print(f"  {schema}.{TABLE_NAME}: {counts['rows']} 行")
        print(f"  pairs.csv: {pairs_path}（{exported} 行）")
    except Exception as exc:  # noqa: BLE001
        print(f"装载失败：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
