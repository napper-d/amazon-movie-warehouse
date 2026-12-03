#!/usr/bin/env python3
"""分布式适配器入口。

协议见 `docs/00_架构与接口.md`。R3 只需实现 `connect` / `execute` / `close`；
JSON Lines、`engine_ms` 计时与异常包装由 `bench/base_adapter.py` 负责。

用法：
    python warehouse/distributed/adapter.py --serve
    python warehouse/distributed/adapter.py --once --query B01
"""
from __future__ import annotations

import argparse
import io
import json
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from bench.base_adapter import Adapter as BaseAdapter, serve  # noqa: E402


class Adapter(BaseAdapter):
    engine = "distributed"

    def connect(self) -> None:
        """TODO(R3)：建立 Hive/Spark 会话，保存到 self.session。"""
        # 示例：self.session = SparkSession.builder.enableHiveSupport().getOrCreate()
        pass

    def execute(self, query_id: str, params: dict) -> list[dict]:
        """TODO(R3)：按 query_id 执行 Spark SQL，返回列名与查询目录一致的 dict 列表。"""
        raise NotImplementedError(
            f"R3 尚未实现 {query_id}：请在 warehouse/distributed/adapter.py "
            "的 execute() 中执行 Spark SQL"
        )

    def close(self) -> None:
        """TODO(R3)：释放会话。"""
        pass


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
