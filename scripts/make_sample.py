#!/usr/bin/env python3
"""生成可重复的抽样库，供 B01-B14、S01-S03 查询调试使用。

抽样策略：
1. 按 entity.year 分层抽取实体，尽量覆盖每个年份；
2. 带出这些实体的商品、评论、类型、人物与别名；
3. 额外按 v8_class 抽取少量非电影商品，保留 B13 等溯源查询的样本；
4. 复制表结构、显式索引与 metadata，不修改交付包。

用法：
    python scripts/make_sample.py
    python scripts/make_sample.py --entities 3000 --seed 20261202

交付包路径从 MOVIE_DATA_DB 读取；抽样库输出路径可由 SAMPLE_DB 覆盖。
配置方式见仓库根目录 README 的“配置”一节。
"""
from __future__ import annotations

import argparse
import csv
import random
import sqlite3
import sys
from collections import defaultdict
from pathlib import Path

from config import get_path

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = REPO_ROOT / "data" / "sample.sqlite"
DEFAULT_ENTITIES_CSV = REPO_ROOT / "data" / "sample_entities.csv"

TABLES = [
    "product",
    "review",
    "entity",
    "entity_product",
    "genre_dim",
    "product_genre",
    "entity_genre",
    "person",
    "person_alias",
    "entity_person",
    "metadata",
]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="生成电影数据抽样库")
    parser.add_argument(
        "--source",
        type=Path,
        default=None,
        help="交付包 SQLite；默认读取 MOVIE_DATA_DB",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="抽样库输出；默认读取 SAMPLE_DB 或 data/sample.sqlite",
    )
    parser.add_argument(
        "--entities-csv",
        type=Path,
        default=None,
        help="实体清单输出；默认读取 SAMPLE_ENTITIES_CSV",
    )
    parser.add_argument(
        "--entities",
        type=int,
        default=5000,
        help="目标实体数（默认 5000）",
    )
    parser.add_argument(
        "--nonmovie-per-class",
        type=int,
        default=100,
        help="每个非 movie 的 v8_class 额外抽取的商品数（默认 100）",
    )
    parser.add_argument("--seed", type=int, default=20261202)
    return parser.parse_args()


def connect_readonly(path: Path) -> sqlite3.Connection:
    uri = f"{path.resolve().as_uri()}?mode=ro"
    connection = sqlite3.connect(uri, uri=True)
    connection.execute("PRAGMA query_only=ON")
    return connection


def select_entities(
    source: sqlite3.Connection, target: int, seed: int
) -> tuple[list[str], dict[str, int | None]]:
    rows = list(source.execute("SELECT entity_id, year FROM entity"))
    by_year: dict[int | None, list[str]] = defaultdict(list)
    year_of: dict[str, int | None] = {}
    for entity_id, year in rows:
        by_year[year].append(entity_id)
        year_of[entity_id] = year

    rng = random.Random(seed)
    years = sorted(year for year in by_year if year is not None)
    per_year = max(1, target // max(1, len(years)))

    selected: list[str] = []
    for year in years:
        candidates = by_year[year][:]
        rng.shuffle(candidates)
        selected.extend(candidates[:per_year])

    # 少量缺年份实体，保证 S01 等查询能遇到空值。
    null_candidates = by_year[None][:]
    rng.shuffle(null_candidates)
    selected.extend(null_candidates[: max(10, target // 100)])

    selected_set = set(selected)
    remaining = [
        entity_id
        for entity_id, year in rows
        if year is not None and entity_id not in selected_set
    ]
    rng.shuffle(remaining)
    need = max(0, target - len(selected_set))
    selected.extend(remaining[:need])

    if len(selected) < target:
        selected_set = set(selected)
        remaining_null = [
            entity_id
            for entity_id, year in rows
            if year is None and entity_id not in selected_set
        ]
        rng.shuffle(remaining_null)
        selected.extend(remaining_null[: target - len(selected)])

    if len(selected) > target:
        rng.shuffle(selected)
        selected = selected[:target]

    return selected, year_of


def create_schema(source: sqlite3.Connection, target: sqlite3.Connection) -> None:
    placeholders = ",".join("?" for _ in TABLES)
    ddl_rows = source.execute(
        f"SELECT sql FROM sqlite_master "
        f"WHERE type='table' AND name IN ({placeholders}) AND sql IS NOT NULL",
        TABLES,
    )
    for (ddl,) in ddl_rows:
        target.execute(ddl)


def copy_selected_data(
    source: sqlite3.Connection,
    source_path: Path,
    target: sqlite3.Connection,
    selected_entities: list[str],
    nonmovie_per_class: int,
    rng: random.Random,
) -> None:
    target.execute(
        "CREATE TEMP TABLE selected_entities(entity_id TEXT PRIMARY KEY)"
    )
    target.executemany(
        "INSERT INTO temp.selected_entities(entity_id) VALUES (?)",
        [(entity_id,) for entity_id in selected_entities],
    )

    # 只读挂载源库，避免任何写操作落回交付包。
    target.execute(
        "ATTACH DATABASE ? AS src",
        (f"{source_path.as_uri()}?mode=ro",),
    )

    statements = [
        "INSERT INTO main.entity SELECT * FROM src.entity "
        "WHERE entity_id IN (SELECT entity_id FROM temp.selected_entities)",
        "INSERT INTO main.entity_product SELECT * FROM src.entity_product "
        "WHERE entity_id IN (SELECT entity_id FROM temp.selected_entities)",
        "INSERT INTO main.product SELECT * FROM src.product "
        "WHERE asin IN (SELECT asin FROM main.entity_product)",
        "INSERT INTO main.review SELECT * FROM src.review "
        "WHERE asin IN (SELECT asin FROM main.product)",
        "INSERT INTO main.genre_dim SELECT * FROM src.genre_dim",
        "INSERT INTO main.entity_genre SELECT * FROM src.entity_genre "
        "WHERE entity_id IN (SELECT entity_id FROM temp.selected_entities)",
        "INSERT INTO main.entity_person SELECT * FROM src.entity_person "
        "WHERE entity_id IN (SELECT entity_id FROM temp.selected_entities)",
        "INSERT INTO main.person SELECT * FROM src.person "
        "WHERE person_id IN (SELECT person_id FROM main.entity_person)",
        "INSERT INTO main.person_alias SELECT * FROM src.person_alias "
        "WHERE person_id IN (SELECT person_id FROM main.entity_person)",
        "INSERT INTO main.product_genre SELECT * FROM src.product_genre "
        "WHERE asin IN (SELECT asin FROM main.product)",
        "INSERT INTO main.metadata SELECT * FROM src.metadata",
    ]
    for statement in statements:
        target.execute(statement)

    # 额外保留非电影商品与评论，避免抽样库只剩 movie。
    classes = [
        row[0]
        for row in source.execute(
            "SELECT DISTINCT v8_class FROM product "
            "WHERE v8_class <> 'movie' ORDER BY v8_class"
        )
    ]
    extra_asins: list[str] = []
    for v8_class in classes:
        candidates = [
            row[0]
            for row in source.execute(
                "SELECT asin FROM product WHERE v8_class = ?", (v8_class,)
            )
        ]
        rng.shuffle(candidates)
        extra_asins.extend(candidates[:nonmovie_per_class])

    target.execute("CREATE TEMP TABLE extra_products(asin TEXT PRIMARY KEY)")
    target.executemany(
        "INSERT INTO temp.extra_products(asin) VALUES (?)",
        [(asin,) for asin in extra_asins],
    )
    target.execute(
        "INSERT INTO main.product SELECT * FROM src.product "
        "WHERE asin IN (SELECT asin FROM temp.extra_products)"
    )
    target.execute(
        "INSERT INTO main.review SELECT * FROM src.review "
        "WHERE asin IN (SELECT asin FROM temp.extra_products)"
    )
    target.execute(
        "INSERT INTO main.product_genre SELECT * FROM src.product_genre "
        "WHERE asin IN (SELECT asin FROM temp.extra_products)"
    )


def create_indexes(source: sqlite3.Connection, target: sqlite3.Connection) -> None:
    for (ddl,) in source.execute(
        "SELECT sql FROM sqlite_master "
        "WHERE type='index' AND sql IS NOT NULL ORDER BY name"
    ):
        target.execute(ddl)


def main() -> int:
    args = parse_args()
    try:
        source_path = (
            args.source or get_path("MOVIE_DATA_DB", required=True)
        ).resolve()
        output_path = (
            args.output or get_path("SAMPLE_DB", DEFAULT_OUTPUT)
        ).resolve()
        entities_csv = (
            args.entities_csv
            or get_path("SAMPLE_ENTITIES_CSV", DEFAULT_ENTITIES_CSV)
        ).resolve()
    except RuntimeError as exc:
        print(exc, file=sys.stderr)
        return 2

    if not source_path.exists():
        print(f"交付包不存在：{source_path}", file=sys.stderr)
        return 1
    if output_path == source_path:
        print("输出不能覆盖交付包", file=sys.stderr)
        return 1
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if output_path.exists():
        output_path.unlink()

    source = connect_readonly(source_path)
    # 以 URI 打开目标库，使 ATTACH 也按 URI 解释，从而能只读挂载源库。
    target = sqlite3.connect(f"{output_path.as_uri()}?mode=rwc", uri=True)
    target.execute("PRAGMA journal_mode=OFF")
    target.execute("PRAGMA synchronous=OFF")
    target.execute("PRAGMA temp_store=MEMORY")

    try:
        create_schema(source, target)
        selected, year_of = select_entities(source, args.entities, args.seed)
        rng = random.Random(args.seed + 1)
        copy_selected_data(
            source,
            source_path,
            target,
            selected,
            args.nonmovie_per_class,
            rng,
        )
        create_indexes(source, target)
        # 只分析目标库；裸 ANALYZE 会分析所有 ATTACH 的库，包括只读源库。
        target.execute("ANALYZE main")
        target.commit()

        entities_csv.parent.mkdir(parents=True, exist_ok=True)
        with entities_csv.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(["entity_id", "year"])
            for entity_id in sorted(selected):
                writer.writerow([entity_id, year_of[entity_id]])

        print(f"抽样库：{output_path}")
        print(f"实体清单：{entities_csv}")
        print(f"实体数：{len(selected)}")
        for table in TABLES:
            count = target.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            print(f"  {table}: {count}")
    finally:
        target.close()
        source.close()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
