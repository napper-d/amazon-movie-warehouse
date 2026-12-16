"""从 crawl.crawl_queue 导出待办批次 ASIN 文件（供 spider -a asins_file=... 使用）。

用法（在 task2_page_collection/scrapy/ 目录、已激活 .venv 时）：
  python -m amazon_pages.utils.batch_export --strategy random --limit 50 --out amazon_pages/batches/phase2_50.txt
  python -m amazon_pages.utils.batch_export --strategy oldest --limit 500 --out amazon_pages/batches/phase4_batch1.txt
  python -m amazon_pages.utils.batch_export --query "SELECT product_id FROM crawl.crawl_queue WHERE crawl_status='pending' ORDER BY random() LIMIT 20" --out ...

数据库连接读 .env / 环境变量（HW1_DB_*），与 settings.py 相同。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from amazon_pages.utils import db


def _build_dsn_without_scrapy() -> str:
    """不经过 Scrapy settings 的简易 DSN 组装（读环境变量 / .env）。"""
    import os

    env_file = Path(__file__).resolve().parents[4] / "scrapy" / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            os.environ.setdefault(key.strip(), value.strip())

    dsn = os.environ.get("HW1_DB_DSN", "").strip()
    if dsn:
        return dsn
    user = os.environ.get("HW1_DB_USER", "").strip()
    dbname = os.environ.get("HW1_DB_NAME", "").strip()
    if not (user and dbname):
        sys.exit("缺少 HW1_DB_* 配置：复制 task2_page_collection/scrapy/.env.example 为 .env")
    password = os.environ.get("HW1_DB_PASSWORD", "")
    host = os.environ.get("HW1_DB_HOST", "localhost")
    port = os.environ.get("HW1_DB_PORT", "5432")
    from urllib.parse import quote_plus

    return (
        f"postgresql://{quote_plus(user)}:{quote_plus(password)}@{host}:{port}/{dbname}"
    )


_STRATEGY_SQL = {
    "random": "SELECT product_id FROM crawl.crawl_queue WHERE crawl_status = 'pending' ORDER BY random() LIMIT %s",
    "oldest": "SELECT product_id FROM crawl.crawl_queue WHERE crawl_status = 'pending' ORDER BY first_seen_at ASC LIMIT %s",
}


def main() -> None:
    parser = argparse.ArgumentParser(description="导出待办 ASIN 批次文件")
    parser.add_argument("--strategy", choices=sorted(_STRATEGY_SQL), default="random")
    parser.add_argument("--limit", type=int, default=500)
    parser.add_argument("--query", help="自定义 SQL（必须返回单列 product_id）")
    parser.add_argument("--out", required=True, help="输出 txt 文件路径")
    args = parser.parse_args()

    dsn = _build_dsn_without_scrapy()
    if args.query:
        sql, params = args.query, None
    else:
        sql, params = _STRATEGY_SQL[args.strategy], (args.limit,)

    # 直接用 psycopg 短连接（无需常驻 pool）
    with db.psycopg.connect(dsn) as conn:
        rows = conn.execute(sql, params).fetchall()
    asins = [r[0] for r in rows]

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(asins) + ("\n" if asins else ""), encoding="utf-8")
    print(f"导出 {len(asins)} 个 ASIN -> {out_path}")


if __name__ == "__main__":
    main()
