#!/usr/bin/env python3
"""图适配器入口。

连接 Neo4j 并按共享目录校验参数。
JSON Lines、`engine_ms` 计时与异常包装由 `bench/base_adapter.py` 负责。

用法：
    python warehouse/graph/adapter.py --serve
    python warehouse/graph/adapter.py --once --query B01
"""
from __future__ import annotations

import argparse
import io
import os
import json
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from bench.base_adapter import Adapter as BaseAdapter, serve  # noqa: E402


from neo4j import GraphDatabase
from bench.catalog import catalog_by_id, resolve_params
from scripts.config import load_dotenv
from warehouse.graph.title_search import resolve_title, title_key

GRAPH = Path(__file__).resolve().parent
CATALOG = catalog_by_id(REPO_ROOT / "bench/catalog/queries.yaml")
# Graph-only extension. Keep the shared S02 contract and golden unchanged.
CATALOG["G03"] = {**CATALOG["S02"], "id": "G03", "title": "类型内三人演员组合",
                  "output": ["person1_id", "person1_name", "person2_id", "person2_name",
                             "person3_id", "person3_name", "entity_count", "review_count"]}
QUERIES = {p.stem: p.read_text(encoding="utf-8") for p in (GRAPH / "queries").glob("*.cypher")}


def prepare(query_id, overrides):
    if query_id not in CATALOG or query_id not in QUERIES:
        raise ValueError(f"图库不支持 {query_id}")
    params = resolve_params(CATALOG[query_id], overrides)
    # The extended workbench adds B14 to graph and serializes the ASIN pairs
    # returned by Cypher. The original catalog has no graph B14 implementation.
    if query_id == "B14" and "graph" in CATALOG[query_id]["stores"]:
        terms = resolve_title(params["keyword"])
        terms["title_term"] = title_key(terms["title_term"])
        return QUERIES["B14_titles"], terms
    # The shared runner injects the default entity_id even for a tconst-only request.
    if query_id == "S01":
        for key in ("entity_id", "tconst"):
            params[key] = (params[key] or "").strip() or None
        if params["tconst"]:
            params["entity_id"] = None
    if query_id == "B05":
        params.update(resolve_title(params.pop("keyword")))
        params["title_term"] = title_key(params["title_term"])
        # SQLite LIMIT -1 means unlimited. Neo4j requires a nonnegative limit.
        if params["limit"] < 0:
            params["limit"] = 2**63 - 1
    if query_id in ("B06", "B07"):
        name = params["person_name"]
        params["key"] = title_key(name) if name is not None else None
    if query_id in ("B09", "B10") and (
        params.get("genre_id") is not None or params["min_collaborations"] < 2
    ):
        query_id += "_live"
    return QUERIES[query_id], params


class Adapter(BaseAdapter):
    engine = "graph"

    def connect(self):
        load_dotenv()
        self.driver = GraphDatabase.driver(
            os.getenv("NEO4J_URI", "bolt://127.0.0.1:7687"),
            auth=(os.getenv("NEO4J_USER", "neo4j"), os.environ["NEO4J_PASSWORD"]),
        )
        self.engine_version = self.driver.get_server_info().agent
        self.session = self.driver.session(database=os.getenv("NEO4J_DATABASE", "neo4j"))

    def execute(self, query_id, params):
        cypher, values = prepare(query_id, params)
        rows = self.session.run(cypher, values).data()
        if query_id == "S01":
            for row in rows:
                for key in ("genres", "directors", "cast"):
                    row[key] = json.dumps(row[key], ensure_ascii=False, separators=(",", ":"))
        return rows

    def close(self):
        self.session.close()
        self.driver.close()


def load_params(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    text = raw.strip()
    if text.startswith("{"):
        return json.loads(text)
    candidate = Path(raw)
    if candidate.exists():
        return json.loads(candidate.read_text(encoding="utf-8-sig"))
    return json.loads(text)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="图适配器")
    parser.add_argument("--db", help="runner 记录的源库路径，图查询只经 Bolt 执行")
    parser.add_argument("--serve", action="store_true", help="JSON Lines 常驻模式")
    parser.add_argument("--once", action="store_true", help="执行一次并退出")
    parser.add_argument("--query", help="--once 使用的查询 ID")
    parser.add_argument("--params", help="JSON 字符串或参数 JSON 文件")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if not args.serve and not args.once:
        print("请指定 --serve 或 --once", file=sys.stderr)
        return 2
    if args.once and not args.query:
        print("--once 需要 --query", file=sys.stderr)
        return 2

    adapter = Adapter()
    if args.serve:
        serve(adapter)
        return 0

    request = {
        "query_id": args.query,
        "params": load_params(args.params),
    }
    serve(
        adapter,
        stdin=io.StringIO(json.dumps(request, ensure_ascii=False) + "\n"),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
