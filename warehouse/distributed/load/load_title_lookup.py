#!/usr/bin/env python3
"""装载跨语言片名查询扩展版（extended/full 9169）的 title_lookup.csv。

步骤：
  1. 校验 CSV 的 SHA-256、行数、键数、实体数和一词多作品键数；
  2. 用 Spark 显式 CSV 选项读入并写出 Parquet：
       <DISTRIBUTED_WAREHOUSE>/movie_dw.db/title_lookup_9169/
  3. 按 ddl/02_title_lookup_9169.sql 建立外部表 movie_dw.title_lookup_9169；
  4. 校验装载结果（行数、主键、与 entity 的孤儿数为 0）；
  5. 导出 pairs.csv（normalized_title, entity_id）供 9169 工具包 check.py 核对。

导入表与导出的 pairs.csv 不要提交到公开仓库；脚本默认把 CSV 放在 data/ 下，
该目录的 *.csv 已被 .gitignore 忽略。

用法：
    python warehouse/distributed/load/load_title_lookup.py --csv D:/data/title_lookup.csv
    python warehouse/distributed/load/load_title_lookup.py --csv ... --pairs-out data/title_lookup_pairs.csv
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import os
import sys
from collections import Counter
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from warehouse.distributed import hadoop_env  # noqa: E402
from warehouse.distributed.load.init_tables import split_statements  # noqa: E402

TITLE_LOOKUP_SHA256 = "41acd7fa680aa815c2803bb4b0c4a2735945343169996b59b291be5f7e4a3f96"
HEADER = ["normalized_title", "entity_id", "alias_title", "tconst", "source"]
EXPECTED_ROWS = 14299
EXPECTED_KEYS = 14057
EXPECTED_ENTITIES = 9169
EXPECTED_AMBIGUOUS_KEYS = 224
TABLE_NAME = "movie_dw.title_lookup_9169"
DDL_FILE = REPO_ROOT / "warehouse" / "distributed" / "ddl" / "02_title_lookup_9169.sql"
DEFAULT_PAIRS = REPO_ROOT / "data" / "title_lookup_pairs.csv"
DEFAULT_CSV_CANDIDATES = (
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


def resolve_csv_path(raw: str | None) -> Path:
    if raw:
        return Path(raw).expanduser().resolve()
    env = os.environ.get("TITLE_LOOKUP_CSV")
    if env:
        return Path(env).expanduser().resolve()
    for candidate in DEFAULT_CSV_CANDIDATES:
        if candidate.exists():
            return candidate.resolve()
    return DEFAULT_CSV_CANDIDATES[0]


def validate_csv(path: Path) -> dict:
    """在进入 Spark 前先用标准库核对文件版本和映射计数。"""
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

    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames != HEADER:
            raise ValueError(
                f"title_lookup.csv 列名或顺序有误：{reader.fieldnames}，期望 {HEADER}"
            )
        rows = list(reader)

    if len(rows) != EXPECTED_ROWS:
        raise ValueError(f"title_lookup.csv 行数 {len(rows)}，期望 {EXPECTED_ROWS}")

    pairs: list[tuple[str, str]] = []
    for index, row in enumerate(rows, start=2):
        if None in row:
            raise ValueError(f"第 {index} 行列数多于表头")
        for column in HEADER:
            if row.get(column) is None:
                raise ValueError(f"第 {index} 行缺少列 {column}")
        key = row["normalized_title"]
        entity_id = row["entity_id"]
        if not key or not entity_id:
            raise ValueError(f"第 {index} 行有空键：{key!r}, {entity_id!r}")
        pairs.append((key, entity_id))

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

    return {
        "path": path,
        "sha256": digest,
        "rows": len(pairs),
        "distinct_keys": distinct_keys,
        "distinct_entities": distinct_entities,
        "ambiguous_keys": ambiguous_keys,
    }


def create_table(spark) -> None:
    root = (hadoop_env.warehouse_dir() / "movie_dw.db").resolve().as_posix()
    text = DDL_FILE.read_text(encoding="utf-8").replace(
        "__DATA_ROOT__", f"file:///{root}"
    )
    spark.sql("CREATE DATABASE IF NOT EXISTS movie_dw")
    for statement in split_statements(text):
        spark.sql(statement)


def export_pairs(loaded, pairs_path: Path) -> int:
    pairs_path.parent.mkdir(parents=True, exist_ok=True)
    rows = loaded.select("normalized_title", "entity_id").orderBy(
        "normalized_title", "entity_id"
    ).toLocalIterator()
    count = 0
    with pairs_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["normalized_title", "entity_id"])
        for row in rows:
            writer.writerow([row["normalized_title"], row["entity_id"]])
            count += 1
    return count


def main() -> int:
    parser = argparse.ArgumentParser(description="装载 9169 扩展版 title_lookup.csv")
    parser.add_argument(
        "--csv",
        default=None,
        help="title_lookup.csv 路径；默认读取 TITLE_LOOKUP_CSV、data/title_lookup.csv 或工具包目录",
    )
    parser.add_argument(
        "--pairs-out",
        type=Path,
        default=None,
        help="导出的 pairs.csv 路径，默认 data/title_lookup_pairs.csv",
    )
    args = parser.parse_args()

    csv_path = resolve_csv_path(args.csv)
    try:
        info = validate_csv(csv_path)
    except (OSError, ValueError, csv.Error) as exc:
        print(f"title_lookup.csv 校验失败：{exc}", file=sys.stderr)
        return 1

    print("title_lookup.csv 校验通过")
    print(f"  SHA-256       : {info['sha256']}")
    print(f"  映射行数      : {info['rows']}")
    print(f"  不同检索键    : {info['distinct_keys']}")
    print(f"  不同 entity_id: {info['distinct_entities']}")
    print(f"  一词多作品键  : {info['ambiguous_keys']}")

    pairs_path = (args.pairs_out or DEFAULT_PAIRS).expanduser().resolve()
    target = hadoop_env.warehouse_dir() / "movie_dw.db" / "title_lookup_9169"

    spark = hadoop_env.spark_builder("movie_dw_title_lookup_load").getOrCreate()
    spark.sparkContext.setLogLevel(os.environ.get("SPARK_LOG_LEVEL", "ERROR"))
    print(f"Spark {spark.version}")
    print(f"目标目录：{target}")

    try:
        df = (
            spark.read.option("header", True)
            .option("inferSchema", False)
            .option("encoding", "UTF-8")
            .option("mode", "FAILFAST")
            .option("quote", '"')
            .option("escape", '"')
            .csv(csv_path.resolve().as_uri())
        )
        if df.columns != HEADER:
            raise ValueError(f"Spark 读到的列名 {df.columns} 与期望 {HEADER} 不一致")
        if df.count() != EXPECTED_ROWS:
            raise ValueError(f"Spark 读到 {df.count()} 行，期望 {EXPECTED_ROWS}")

        df.write.format("parquet").mode("overwrite").save(target.as_posix())
        create_table(spark)
        spark.sql(f"REFRESH TABLE {TABLE_NAME}")

        loaded = spark.table(TABLE_NAME)
        loaded_count = loaded.count()
        if loaded_count != EXPECTED_ROWS:
            raise ValueError(f"装载后行数 {loaded_count}，期望 {EXPECTED_ROWS}")

        pairs_count = loaded.select("normalized_title", "entity_id").distinct().count()
        if pairs_count != EXPECTED_ROWS:
            raise ValueError(f"装载后去重组合数 {pairs_count}，期望 {EXPECTED_ROWS}")

        entity_count = loaded.select("entity_id").distinct().count()
        if entity_count != EXPECTED_ENTITIES:
            raise ValueError(f"装载后不同 entity_id {entity_count}，期望 {EXPECTED_ENTITIES}")

        orphans = loaded.join(
            spark.table("movie_dw.entity"), "entity_id", "left_anti"
        ).count()
        if orphans != 0:
            raise ValueError(f"有 {orphans} 条映射在 movie_dw.entity 中找不到实体")

        missing = loaded.select(HEADER).exceptAll(df.select(HEADER)).count()
        extra = df.select(HEADER).exceptAll(loaded.select(HEADER)).count()
        if missing or extra:
            raise ValueError(f"装载内容与 CSV 不一致：缺少 {missing} 行，多出 {extra} 行")

        exported = export_pairs(loaded, pairs_path)
        if exported != EXPECTED_ROWS:
            raise ValueError(f"导出的 pairs 行数 {exported}，期望 {EXPECTED_ROWS}")

        print("装载校验通过")
        print(f"  {TABLE_NAME}: {loaded_count} 行")
        print(f"  pairs.csv: {pairs_path}（{exported} 行）")
    finally:
        spark.stop()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
