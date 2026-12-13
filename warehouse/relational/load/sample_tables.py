"""在同一事务内装载抽样数仓中的一组表。"""
from __future__ import annotations

from contextlib import closing
from pathlib import Path
import sqlite3

import psycopg
from psycopg import sql

TableSpec = tuple[str, str, tuple[str, ...]]
SCHEMA = "relational_sample"


def load_sample_tables(
    sample_db: Path, dsn: str, ddl_path: Path, tables: tuple[TableSpec, ...]
) -> dict[str, int]:
    ddl = ddl_path.read_text(encoding="utf-8")
    relations = [sql.Identifier(SCHEMA, target) for _, target, _ in tables]
    counts = {}
    source_uri = f"{sample_db.as_uri()}?mode=ro"
    with closing(sqlite3.connect(source_uri, uri=True)) as source:
        source.execute("BEGIN")
        with psycopg.connect(dsn) as target, target.cursor() as cursor:
            cursor.execute(ddl)
            cursor.execute(sql.SQL("TRUNCATE TABLE {}").format(sql.SQL(", ").join(relations)))
            for (source_table, target_table, columns), relation in zip(tables, relations, strict=True):
                expected = source.execute(f'SELECT COUNT(*) FROM "{source_table}"').fetchone()[0]
                rows = source.execute(f'SELECT {", ".join(columns)} FROM "{source_table}"')
                destination_columns = sql.SQL(", ").join(map(sql.Identifier, columns))
                statement = sql.SQL("COPY {} ({}) FROM STDIN").format(relation, destination_columns)
                with cursor.copy(statement) as copy:
                    for row in rows:
                        copy.write_row(row)
                cursor.execute(sql.SQL("SELECT COUNT(*) FROM {}").format(relation))
                actual = cursor.fetchone()[0]
                if actual != expected:
                    raise RuntimeError(
                        f"{target_table} 行数不一致：SQLite {expected}，PostgreSQL {actual}"
                    )
                counts[target_table] = actual
    return counts
