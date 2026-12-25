#!/usr/bin/env python3
"""关系型适配器入口。

协议见 `docs/00_架构与接口.md`。R2 只需实现 `connect` / `execute` / `close`；
JSON Lines、`engine_ms` 计时与异常包装由 `bench/base_adapter.py` 负责。

用法：
    python warehouse/relational/adapter.py --serve
    python warehouse/relational/adapter.py --once --query B01
"""
from __future__ import annotations

import argparse
import io
import json
import os
import sys
from pathlib import Path
from typing import Any

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

RELATIONAL_DIR = Path(__file__).resolve().parent
REPO_ROOT = RELATIONAL_DIR.parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from bench.base_adapter import Adapter as BaseAdapter, serve  # noqa: E402
from bench.catalog import catalog_by_id, resolve_params  # noqa: E402
from scripts.config import load_dotenv  # noqa: E402
from warehouse.relational.title_search import resolve_title  # noqa: E402


CORE_QUERIES = ("B01", "B02", "B05", "B06", "B07", "B08", "B09", "B11")
SAMPLE_QUERIES = ("B12", "B13", "B14", "B03", "B04", "B10", "S01", "S02", "S03", "G03", "A01", "T01", "D01", "D02", "D03", "D04", "R01", "P01")
DEFAULT_SCHEMA = "relational_full"
SAMPLE_TABLES = {
    "entity": "dim_entity",
    "product": "dim_product",
    "review": "fact_review",
    "entity_product": "bridge_entity_product",
    "entity_person": "bridge_entity_person",
    "entity_genre": "bridge_entity_genre",
    "person": "dim_person",
    "genre_dim": "dim_genre",
}


class Adapter(BaseAdapter):
    engine = "relational"

    def __init__(self, scope: str = "sample", *, base_tables: bool = False) -> None:
        if scope not in ("sample", "full"):
            raise ValueError(f"未知数据范围：{scope}")
        load_dotenv()
        self.scope = scope
        self.base_tables = base_tables
        self.entries = catalog_by_id(REPO_ROOT / "bench/catalog/queries.yaml")
        # 全量数据默认落在 relational_full；需要时可通过 RELATIONAL_SCHEMA 指向 public。
        self.schema = (
            os.environ.get("RELATIONAL_SCHEMA") or DEFAULT_SCHEMA
            if scope == "full"
            else f"relational_{scope}"
        )
        schema = self.schema
        tables = {
            canonical: sql.Identifier(schema, sample if scope == "sample" else canonical)
            for canonical, sample in SAMPLE_TABLES.items()
        }
        if scope == "full":
            tables["title_lookup"] = sql.Identifier(schema, "title_lookup_9169")
        else:
            # 9169 扩展表只覆盖全量库；抽样库旧 golden 不装别名表，
            # 用空关系让同一份 B05/B14 在抽样范围保持原有标题检索行为。
            tables["title_lookup"] = sql.SQL(
                "(SELECT NULL::text AS normalized_title, NULL::text AS entity_id WHERE false)"
            )
        query_ids = CORE_QUERIES + SAMPLE_QUERIES
        self.queries = {}
        for query_id in query_ids:
            statement = (RELATIONAL_DIR / "queries" / f"{query_id}.sql").read_text(encoding="utf-8")
            self.queries[query_id] = sql.SQL(statement).format(**tables)
        self.summary_queries = {}
        self.b09_materialized = {}
        self.connection = None

    def connect(self) -> None:
        dsn = os.environ.get("RELATIONAL_DSN")
        if not dsn:
            raise RuntimeError("请设置 PostgreSQL 连接变量 RELATIONAL_DSN")
        self.connection = psycopg.connect(dsn, autocommit=True, row_factory=dict_row)
        with self.connection.cursor() as cursor:
            cursor.execute("SHOW server_version")
            self.engine_version = f"PostgreSQL {cursor.fetchone()['server_version']}"
            if self.scope == "full" and not self.base_tables:
                cursor.execute(
                    """
                    SELECT
                        to_regclass(%(schema)s || '.movie_review_year') IS NOT NULL AS annual_reviews_ready,
                        to_regclass(%(schema)s || '.entity_review_score') IS NOT NULL AS entity_scores_ready,
                        to_regclass(%(schema)s || '.genre_entity_count') IS NOT NULL AS genre_counts_ready,
                        EXISTS (
                            SELECT 1 FROM pg_matviews
                            WHERE schemaname = %(schema)s AND matviewname = 'mv_person_pair'
                              AND ispopulated
                        ) AS person_pairs_ready
                    """,
                    {"schema": self.schema},
                )
                derived = cursor.fetchone()
                for query_id, ready in (
                    ("B02", derived["annual_reviews_ready"]),
                    ("B05", derived["entity_scores_ready"]),
                    ("B08", derived["genre_counts_ready"]),
                    ("B11", derived["entity_scores_ready"]),
                ):
                    if ready:
                        self.summary_queries[query_id] = self.render_schema(
                            (
                                RELATIONAL_DIR / "queries" / f"{query_id}_summary.sql"
                            ).read_text(encoding="utf-8")
                        )
                if derived["person_pairs_ready"]:
                    template = sql.SQL(
                        self.render_schema(
                            (RELATIONAL_DIR / "queries/B09_materialized.sql").read_text(
                                encoding="utf-8"
                            )
                        )
                    )
                    self.b09_materialized = {
                        True: template.format(count_column=sql.Identifier("imdb_collaboration_count")),
                        False: template.format(count_column=sql.Identifier("collaboration_count")),
                    }

    def render_schema(self, text: str) -> str:
        """把查询文件里的默认 schema 前缀换成实际 schema。"""
        if self.schema == DEFAULT_SCHEMA:
            return text
        return text.replace(DEFAULT_SCHEMA, self.schema)

    def query_statement(self, query_id: str, params: dict) -> str | sql.Composable:
        """根据已解析的参数选择实际执行的 SQL。"""
        statement = self.queries.get(query_id)
        if statement is None:
            raise ValueError(f"关系型适配器在 {self.scope} 范围尚未实现 {query_id}")
        if query_id == "B09" and self.b09_materialized and params["genre_id"] is None:
            statement = self.b09_materialized[params["strict"]]
        return self.summary_queries.get(query_id, statement)

    def execute(self, query_id: str, params: dict) -> list[dict]:
        if self.connection is None:
            raise RuntimeError("适配器尚未连接 PostgreSQL")
        entry = self.entries.get(query_id)
        if entry is None:
            raise ValueError(f"查询目录中没有 {query_id}")
        resolved = resolve_params(entry, params)
        # 9169 跨语言片名查询：共享解析函数把原始 keyword 解析为
        # title_term（原标题子串匹配）与 alias_key（中文别名精确匹配）。
        if query_id in ("B05", "B14"):
            resolved = {**resolved, **resolve_title(resolved["keyword"])}
        statement = self.query_statement(query_id, resolved)
        with self.connection.cursor() as cursor:
            cursor.execute(statement, resolved)
            return cursor.fetchall()

    def close(self) -> None:
        if self.connection is not None:
            self.connection.close()
            self.connection = None
        self.summary_queries.clear()
        self.b09_materialized.clear()


def load_params(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    text = raw.strip()
    if text.startswith("{"):
        return json.loads(text)
    candidate = Path(raw)
    try:
        if candidate.exists():
            return json.loads(candidate.read_text(encoding="utf-8-sig"))
    except OSError:
        pass
    return json.loads(text)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="关系型适配器")
    parser.add_argument("--serve", action="store_true", help="JSON Lines 常驻模式")
    parser.add_argument("--once", action="store_true", help="执行一次并退出")
    parser.add_argument("--query", help="--once 使用的查询 ID")
    parser.add_argument("--params", help="JSON 字符串或参数 JSON 文件")
    parser.add_argument("--scope", choices=("sample", "full"), default="sample", help="PostgreSQL 数据范围")
    parser.add_argument("--base-tables", action="store_true", help="全量复测时绕过汇总表和物化视图")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if not args.serve and not args.once:
        print("请指定 --serve 或 --once", file=sys.stderr)
        return 2
    if args.once and not args.query:
        print("--once 需要 --query", file=sys.stderr)
        return 2

    try:
        adapter = Adapter(args.scope, base_tables=args.base_tables)
        if args.serve:
            serve(adapter)
        else:
            request = {"query_id": args.query, "params": load_params(args.params)}
            serve(adapter, stdin=io.StringIO(json.dumps(request, ensure_ascii=False) + "\n"))
    except (OSError, RuntimeError, ValueError, psycopg.Error) as exc:
        print(f"关系型适配器失败：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
