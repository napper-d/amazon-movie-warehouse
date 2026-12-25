#!/usr/bin/env python3
"""分布式适配器入口（R3）。

协议见 `docs/00_架构与接口.md`。JSON Lines、`engine_ms` 计时与异常包装由
`bench/base_adapter.py` 负责；这里只实现 connect / execute / close。

引擎：Spark 3.5（local 模式 + Hive catalog，嵌入式 Derby metastore）。
表定义见 `warehouse/distributed/ddl/01_create_tables.sql`。

用法：
    python warehouse/distributed/adapter.py --serve
    python warehouse/distributed/adapter.py --once --query B01
"""
from __future__ import annotations

import argparse
import io
import json
import os
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from bench.base_adapter import Adapter as BaseAdapter, serve  # noqa: E402

from warehouse.distributed import hadoop_env  # noqa: E402
from warehouse.distributed.title_search import resolve_title  # noqa: E402

DEFAULT_QUERY_DIR = REPO_ROOT / "warehouse" / "distributed" / "queries"


class Adapter(BaseAdapter):
    engine = "distributed"

    def __init__(self) -> None:
        self.session = None
        self.engine_version = ""
        self._sql_cache: dict[str, str] = {}

    # ------------------------------------------------------------------
    # 会话
    # ------------------------------------------------------------------
    def connect(self) -> None:
        # catalog / metastore / warehouse / JVM 参数统一由 hadoop_env 提供，
        # 与 load/init_tables.py 共用同一份配置，否则装载的表查不到。
        self.session = hadoop_env.spark_builder("movie_dw_distributed").getOrCreate()
        self.session.sparkContext.setLogLevel(
            os.environ.get("SPARK_LOG_LEVEL", "WARN")
        )
        self.engine_version = f"Spark {self.session.version}"
        self._ensure_database()

    def _ensure_database(self) -> None:
        """确保 movie_dw 库存在；表不存在时提示先跑装载。"""
        self.session.sql("CREATE DATABASE IF NOT EXISTS movie_dw")
        self.session.sql("USE movie_dw")

    # ------------------------------------------------------------------
    # 查询
    # ------------------------------------------------------------------
    def _load_sql(self, query_id: str) -> str:
        if query_id not in self._sql_cache:
            path = DEFAULT_QUERY_DIR / f"{query_id}.sql"
            if not path.exists():
                raise FileNotFoundError(
                    f"{query_id} 的 Spark SQL 不存在：{path}"
                )
            self._sql_cache[query_id] = path.read_text(encoding="utf-8")
        return self._sql_cache[query_id]

    def execute(self, query_id: str, params: dict) -> list[dict]:
        if self.session is None:
            raise RuntimeError("适配器尚未连接")

        from bench.catalog import catalog_by_id, resolve_params

        catalog_path = REPO_ROOT / "bench" / "catalog" / "queries.yaml"
        entry = catalog_by_id(catalog_path).get(query_id)
        if entry is None:
            raise ValueError(f"查询目录中没有 {query_id}")

        resolved = resolve_params(entry, params)
        sql = self._load_sql(query_id)
        expected = list(entry.get("output") or [])

        # 跨语言片名查询扩展版：共享解析函数把 keyword 解析成
        # title_term（原英文标题检索）与 alias_key（中文别名精确检索）。
        # 解析结果作为占位符注入 SQL；B05 由此同时覆盖两路命中。
        if "{title_term}" in sql or "{alias_key}" in sql:
            resolved = {**resolved, **resolve_title(resolved.get("keyword"))}

        # Spark SQL 用 {name} 占位，与 SQLite 的 :name 不同。
        # 参数已在 catalog 中做类型校验，这里用字面量安全注入。
        import re
        template = "\n".join(line for line in sql.splitlines() if not line.lstrip().startswith("--"))
        rendered = re.sub(r"\{(\w+)\}", lambda m: _sql_literal(resolved[m[1]]), template)

        df = self.session.sql(rendered)
        columns = list(df.columns)
        if expected and columns != expected:
            raise ValueError(
                f"{query_id} 输出列不一致：SQL 返回 {columns}，查询目录要求 {expected}"
            )

        rows = df.collect()
        return [
            {column: _normalize(row[column]) for column in columns}
            for row in rows
        ]

    def close(self) -> None:
        if self.session is not None:
            try:
                self.session.stop()
            except Exception:  # noqa: BLE001
                pass
            self.session = None


def _sql_literal(value: Any) -> str:
    """把 Python 值转成 Spark SQL 字面量。"""
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    escaped = str(value).replace("\\", "\\\\").replace("'", "\\'")
    return f"'{escaped}'"


def _normalize(value: Any) -> Any:
    """Spark Row 值 → JSON 可序列化值。"""
    import datetime
    import decimal

    if value is None:
        return None
    if isinstance(value, decimal.Decimal):
        return float(value)
    if isinstance(value, (datetime.date, datetime.datetime)):
        return value.isoformat()
    if isinstance(value, (list, tuple)):
        return [_normalize(item) for item in value]
    if isinstance(value, dict):
        return {key: _normalize(item) for key, item in value.items()}
    return value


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
    parser = argparse.ArgumentParser(description="分布式适配器")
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
