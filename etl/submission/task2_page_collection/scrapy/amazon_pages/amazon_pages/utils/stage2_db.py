"""Local stage-2 database inspection; never prints connection settings."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import psycopg

from amazon_pages import settings
from amazon_pages.utils.db import build_dsn

ROOT = Path(__file__).resolve().parents[4]


def connect(**kwargs):
    return psycopg.connect(build_dsn(vars(settings)), connect_timeout=8, **kwargs)


def baseline(conn, target="B00005JPS8"):
    counts = conn.execute("SELECT (SELECT count(*) FROM crawl.crawl_queue),"
                          "(SELECT count(*) FROM crawl.crawl_attempts),"
                          "(SELECT count(*) FROM crawl.page_evidence),"
                          "(SELECT count(*) FROM crawl.page_fields)").fetchone()
    digest = hashlib.sha256()
    with conn.cursor(name="stage2_queue_fingerprint") as cursor:
        cursor.execute("SELECT row_to_json(q)::text FROM crawl.crawl_queue q "
                       "WHERE product_id<>%s ORDER BY product_id", (target,))
        for row in cursor:
            digest.update(row[0].encode("utf-8") + b"\n")
    attempts = conn.execute("SELECT row_to_json(a) FROM crawl.crawl_attempts a "
                            "ORDER BY attempt_id").fetchall()
    staging = conn.execute("SELECT relname,pg_relation_filenode(relid),"
                           "pg_total_relation_size(relid),n_tup_ins,n_tup_upd,n_tup_del "
                           "FROM pg_stat_user_tables WHERE schemaname='staging' ORDER BY relname").fetchall()
    return {"counts": dict(zip(("queue", "attempts", "evidence", "fields"), counts)),
            "other_queue_sha256": digest.hexdigest(),
            "target": conn.execute("SELECT row_to_json(q) FROM crawl.crawl_queue q WHERE product_id=%s", (target,)).fetchone()[0],
            "attempts": [r[0] for r in attempts], "staging_storage_and_write_stats": staging,
            "columns": conn.execute("SELECT table_name,column_name,is_nullable,data_type "
                                    "FROM information_schema.columns WHERE table_schema='crawl' "
                                    "ORDER BY table_name,ordinal_position").fetchall(),
            "indexes": conn.execute("SELECT tablename,indexname,indexdef FROM pg_indexes "
                                    "WHERE schemaname='crawl' ORDER BY tablename,indexname").fetchall(),
            "constraints": conn.execute("SELECT c.relname,p.conname,pg_get_constraintdef(p.oid) "
                                        "FROM pg_constraint p JOIN pg_class c ON c.oid=p.conrelid "
                                        "JOIN pg_namespace n ON n.oid=c.relnamespace "
                                        "WHERE n.nspname='crawl' ORDER BY c.relname,p.conname").fetchall()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "output/stage2/before.json")
    args = parser.parse_args()
    try:
        with connect(options="-c default_transaction_read_only=on -c statement_timeout=60000") as conn:
            data = baseline(conn)
            data["role"] = conn.execute("SELECT rolcreatedb,rolsuper FROM pg_roles WHERE rolname=current_user").fetchone()
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")
        print(json.dumps({"baseline_saved": True, "counts": data["counts"], "can_create_database": data["role"][0]}))
    except Exception as exc:
        print(json.dumps({"failed": type(exc).__name__}))
        raise SystemExit(1)


if __name__ == "__main__":
    main()
