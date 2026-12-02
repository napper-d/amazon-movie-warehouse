"""分布式适配器入口。

协议见 docs/00_架构与接口.md。实现 connect / execute / close 后由
bench/base_adapter.py 驱动。
"""
from __future__ import annotations

import argparse


class Adapter:
    engine = "distributed"

    def connect(self) -> None:
        """建立连接或会话，只调用一次。"""

    def execute(self, query_id: str, params: dict) -> list[dict]:
        """执行查询并返回对象数组；列名与查询目录一致。"""
        raise NotImplementedError

    def close(self) -> None:
        """释放连接。"""


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--query")
    parser.add_argument("--params")
    parser.parse_args()
    raise SystemExit("适配器尚未实现：见 README 与 docs/00_架构与接口.md")


if __name__ == "__main__":
    main()
