#!/usr/bin/env python3
"""分布式数仓优化对比实验（H5）。

五组实验，每组给出优化前后的耗时与执行计划关键差异：

  1. 分区裁剪     B02 按年过滤 vs 不带年份条件
  2. 广播 join    B08 小表 join 默认阈值 vs 强制广播 / 禁用广播
  3. 分桶 join    建分桶版 person/person_alias，对比 join 是否免 shuffle
  4. CBO          B05 三表 join 开/关 CBO
  5. 文件合并     review 分区小文件合并前后扫描 task 数

每组跑 warmup 1 次 + 正式 N 次，报告 median/min/max，
并记录执行计划里是否出现 BroadcastHashJoin / SortMergeJoin / Exchange。

用法：
    python warehouse/distributed/optimization/run_experiments.py
    python warehouse/distributed/optimization/run_experiments.py --only 1,2
    python warehouse/distributed/optimization/run_experiments.py --runs 5 --out optimization/report.json
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from warehouse.distributed import hadoop_env  # noqa: E402
from warehouse.distributed.optimization.plan_sanitize import sanitize_text  # noqa: E402

OPT_DIR = REPO_ROOT / "warehouse" / "distributed" / "optimization"
DEFAULT_OUT = OPT_DIR / "experiment_report.json"


def timed(spark, sql: str, runs: int, warmup: int = 1) -> dict:
    """执行 SQL，返回耗时统计与执行计划摘要。"""
    for _ in range(warmup):
        spark.sql(sql).collect()

    times = []
    plan = ""
    for _ in range(runs):
        started = time.perf_counter()
        df = spark.sql(sql)
        rows = df.collect()
        elapsed = (time.perf_counter() - started) * 1000
        times.append(elapsed)
        if not plan:
            plan = df._jdf.queryExecution().executedPlan().toString()

    return {
        "median_ms": round(statistics.median(times), 3),
        "min_ms": round(min(times), 3),
        "max_ms": round(max(times), 3),
        "runs": [round(t, 3) for t in times],
        "row_count": len(rows),
        "plan_markers": plan_markers(plan),
        "plan_excerpt": plan_excerpt(plan),
    }


def plan_markers(plan: str) -> list[str]:
    """提取执行计划里的关键节点。"""
    markers = []
    for token in (
        "BroadcastHashJoin",
        "SortMergeJoin",
        "ShuffledHashJoin",
        "BroadcastNestedLoopJoin",
        "Exchange",
        "HashAggregate",
        "ColumnarToRow",
        "Scan parquet",
        "FileScan",
    ):
        count = plan.count(token)
        if count:
            markers.append(f"{token}x{count}")
    return markers


def sanitize_plan(plan: str) -> str:
    """把执行计划里的本机绝对路径替换成占位符。

    Spark 的 FileScan 节点会打印物理文件路径，直接写入报告会把
    开发者的本机目录结构带进仓库。脱敏规则见 plan_sanitize 模块。
    """
    return sanitize_text(
        plan,
        data_root=hadoop_env.warehouse_dir(),
        repo_root=REPO_ROOT,
    )


def plan_excerpt(plan: str, lines: int = 18) -> list[str]:
    """取执行计划前若干行，用于报告附录（已脱敏）。"""
    return [sanitize_plan(line).rstrip() for line in plan.splitlines()[:lines]]


# ---------------------------------------------------------------------
# 实验 1：分区裁剪
# ---------------------------------------------------------------------
def exp_partition_pruning(spark, runs: int) -> dict:
    """B02 变体：用分区列 review_year 过滤，对比全部分区扫描。

    关键：review 的分区列是 review_year / review_month。
    必须直接比较分区列才能触发裁剪；写成 YEAR(review_date) 是函数调用，
    Catalyst 无法下推，执行计划仍是全部 182 个分区（首次实验已证实）。
    """
    base = """
        SELECT COUNT(*) AS n, ROUND(AVG(r.rating), 3) AS avg_rating
        FROM movie_dw.review AS r
        JOIN movie_dw.product AS p ON p.asin = r.asin
        WHERE p.v8_class = 'movie'
          AND r.review_date IS NOT NULL
    """
    with_pruning = base + " AND r.review_year = 2010"
    no_pruning = base

    before = timed(spark, no_pruning, runs)
    after = timed(spark, with_pruning, runs)

    partitions = spark.sql("SHOW PARTITIONS movie_dw.review").count()
    scanned_all = scanned_partitions(spark, no_pruning)
    scanned_one = scanned_partitions(spark, with_pruning)
    return {
        "name": "分区裁剪",
        "query": "B02 变体：某一年 vs 全部年份的评论聚合（用分区列过滤）",
        "baseline": {"label": "不带分区条件（全部分区）", **before},
        "optimized": {"label": "review_year = 2010（单年分区）", **after},
        "extra": {
            "total_partitions": partitions,
            "partitions_scanned_baseline": scanned_all,
            "partitions_scanned_optimized": scanned_one,
        },
    }


def scanned_partitions(spark, sql: str) -> int:
    """从执行计划里数出 FileScan 引用的分区路径数。"""
    df = spark.sql(sql)
    plan = df._jdf.queryExecution().optimizedPlan().toString()
    return plan.count("PartitionFilters")


# ---------------------------------------------------------------------
# 实验 2：广播 join
# ---------------------------------------------------------------------
def exp_broadcast_join(spark, runs: int) -> dict:
    """B08 的 entity_genre join genre_dim，对比广播与 shuffle。

    注意：两次测量必须保持 AQE 状态一致，否则 shuffle 分区数不同，
    耗时差异会被混淆。这里全程保持 AQE 开启，只切换广播阈值。
    """
    sql = """
        SELECT eg.genre_id, g.name_zh, COUNT(DISTINCT eg.entity_id) AS entity_count
        FROM movie_dw.entity_genre AS eg
        JOIN movie_dw.genre_dim AS g ON g.genre_id = eg.genre_id
        WHERE eg.source = 'imdb'
        GROUP BY eg.genre_id, g.name_zh
        ORDER BY entity_count DESC
    """

    spark.conf.set("spark.sql.adaptive.enabled", "true")
    spark.conf.set("spark.sql.adaptive.coalescePartitions.enabled", "true")

    spark.conf.set("spark.sql.autoBroadcastJoinThreshold", "-1")
    shuffle = timed(spark, sql, runs)
    shuffle_partitions = spark.sql(
        "SELECT COUNT(*) n FROM movie_dw.entity_genre"
    ).first()["n"]

    spark.conf.set("spark.sql.autoBroadcastJoinThreshold", "10MB")
    broadcast = timed(spark, sql, runs)

    return {
        "name": "广播 join",
        "query": "B08 类型电影数（entity_genre join genre_dim）",
        "baseline": {"label": "禁用广播（SortMergeJoin）", **shuffle},
        "optimized": {"label": "自动广播（BroadcastHashJoin）", **broadcast},
        "extra": {
            "genre_dim_rows": spark.sql("SELECT COUNT(*) n FROM movie_dw.genre_dim").first()["n"],
            "entity_genre_rows": shuffle_partitions,
            "note": "单机 local 模式下广播需向 32 个 task 分发小表副本，收益可能为负；分布式集群上广播可避免大表 shuffle，结论相反。",
        },
    }


# ---------------------------------------------------------------------
# 实验 3：分桶 join
# ---------------------------------------------------------------------
def exp_bucketing(spark, runs: int) -> dict:
    """person ⋈ person_alias 同键分桶能否免 shuffle。"""
    sql = """
        SELECT COUNT(*) AS n
        FROM movie_dw.person AS p
        JOIN movie_dw.person_alias AS a ON a.person_id = p.person_id
        WHERE a.name_form = 'surname_only'
    """

    spark.conf.set("spark.sql.sources.bucketing.enabled", "true")
    plain = timed(spark, sql, runs)

    # 建分桶副本
    tmp_dir = hadoop_env.warehouse_dir() / "bucketed"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    for name, key in (("person_bucketed", "person_id"), ("person_alias_bucketed", "person_id")):
        spark.sql(f"DROP TABLE IF EXISTS movie_dw.{name}")
        spark.sql(
            f"""
            CREATE TABLE movie_dw.{name}
            USING PARQUET
            CLUSTERED BY ({key}) INTO 16 BUCKETS
            LOCATION 'file:///{tmp_dir.as_posix()}/{name}'
            AS SELECT * FROM movie_dw.{name.replace('_bucketed', '')}
            """
        )

    bucketed_sql = sql.replace("movie_dw.person AS p", "movie_dw.person_bucketed AS p").replace(
        "movie_dw.person_alias AS a", "movie_dw.person_alias_bucketed AS a"
    )
    bucketed = timed(spark, bucketed_sql, runs)

    return {
        "name": "分桶 join",
        "query": "person ⋈ person_alias on person_id",
        "baseline": {"label": "普通表 join", **plain},
        "optimized": {"label": "同键 16 桶 join", **bucketed},
        "extra": {"buckets": 16},
    }


# ---------------------------------------------------------------------
# 实验 4：CBO
# ---------------------------------------------------------------------
def exp_cbo(spark, runs: int) -> dict:
    """B05 三表 join 开/关 CBO。"""
    sql = """
        WITH matched AS (
          SELECT entity_id, display_title, year, size
          FROM movie_dw.entity
          WHERE display_title IS NOT NULL
            AND instr(lower(display_title), lower('Harry')) > 0
        ),
        product_cnt AS (
          SELECT entity_id, COUNT(*) AS product_count
          FROM movie_dw.entity_product GROUP BY entity_id
        ),
        review_cnt AS (
          SELECT ep.entity_id, COUNT(*) AS review_count
          FROM movie_dw.entity_product AS ep
          JOIN movie_dw.review AS r ON r.asin = ep.asin
          GROUP BY ep.entity_id
        )
        SELECT m.entity_id, m.display_title, m.year, m.size AS version_count,
               COALESCE(pc.product_count, 0) AS product_count,
               COALESCE(rc.review_count, 0) AS review_count
        FROM matched AS m
        LEFT JOIN product_cnt AS pc ON pc.entity_id = m.entity_id
        LEFT JOIN review_cnt AS rc ON rc.entity_id = m.entity_id
        ORDER BY review_count DESC, product_count DESC, m.entity_id ASC
        LIMIT 20
    """

    spark.conf.set("spark.sql.cbo.enabled", "false")
    off = timed(spark, sql, runs)

    spark.conf.set("spark.sql.cbo.enabled", "true")
    spark.conf.set("spark.sql.cbo.joinReorder.enabled", "true")
    on = timed(spark, sql, runs)

    return {
        "name": "CBO",
        "query": "B05 片名检索（entity / entity_product / review 三表）",
        "baseline": {"label": "CBO 关闭", **off},
        "optimized": {"label": "CBO 开启", **on},
        "extra": {},
    }


# ---------------------------------------------------------------------
# 实验 5：小文件合并
# ---------------------------------------------------------------------
def exp_small_files(spark, runs: int) -> dict:
    """review 分区文件数对扫描 task 数的影响。"""
    files = spark.sql("""
        SELECT review_year, review_month, COUNT(*) AS files
        FROM movie_dw.review
        GROUP BY review_year, review_month
    """).collect()
    total_parts = sum(row["files"] for row in files) if files else 0

    sql = """
        SELECT YEAR(review_date) AS y, COUNT(*) AS n
        FROM movie_dw.review
        WHERE review_date IS NOT NULL
        GROUP BY YEAR(review_date)
    """

    spark.conf.set("spark.sql.files.maxPartitionBytes", "32MB")
    many = timed(spark, sql, runs)

    spark.conf.set("spark.sql.files.maxPartitionBytes", "256MB")
    few = timed(spark, sql, runs)

    return {
        "name": "文件合并 / 扫描分区大小",
        "query": "review 按年聚合",
        "baseline": {"label": "maxPartitionBytes=32MB（task 多）", **many},
        "optimized": {"label": "maxPartitionBytes=256MB（task 少）", **few},
        "extra": {"files_across_partitions": total_parts},
    }


EXPERIMENTS = {
    "1": ("分区裁剪", exp_partition_pruning),
    "2": ("广播 join", exp_broadcast_join),
    "3": ("分桶 join", exp_bucketing),
    "4": ("CBO", exp_cbo),
    "5": ("文件合并", exp_small_files),
}


def main() -> int:
    parser = argparse.ArgumentParser(description="分布式数仓优化对比实验")
    parser.add_argument("--runs", type=int, default=5, help="每组正式运行次数")
    parser.add_argument("--warmup", type=int, default=1, help="预热次数")
    parser.add_argument("--only", help="只跑指定实验，逗号分隔，例如 1,3")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="报告输出路径")
    args = parser.parse_args()

    selected = list(EXPERIMENTS) if not args.only else [k.strip() for k in args.only.split(",")]
    unknown = [k for k in selected if k not in EXPERIMENTS]
    if unknown:
        print(f"未知实验编号：{', '.join(unknown)}", file=sys.stderr)
        return 2

    spark = hadoop_env.spark_builder("movie_dw_optimization").getOrCreate()
    spark.sparkContext.setLogLevel(os.environ.get("SPARK_LOG_LEVEL", "ERROR"))
    print(f"Spark {spark.version}")

    results = []
    try:
        for key in selected:
            title, func = EXPERIMENTS[key]
            print(f"\n[{key}] {title} ...")
            try:
                result = func(spark, args.runs)
            except Exception as exc:  # noqa: BLE001
                print(f"  失败：{type(exc).__name__}: {exc}", file=sys.stderr)
                results.append({"id": key, "name": title, "error": str(exc)[:500]})
                continue

            result["id"] = key
            base = result["baseline"]
            opt = result["optimized"]
            delta = opt["median_ms"] - base["median_ms"]
            pct = (delta / base["median_ms"] * 100) if base["median_ms"] else 0
            result["delta_ms"] = round(delta, 3)
            result["delta_pct"] = round(pct, 2)
            results.append(result)

            print(f"  基线 {base['label']}: median {base['median_ms']:.1f} ms")
            print(f"  优化 {opt['label']}: median {opt['median_ms']:.1f} ms")
            print(f"  变化 {delta:+.1f} ms ({pct:+.1f}%)")
            print(f"  基线计划: {', '.join(base['plan_markers'][:6])}")
            print(f"  优化计划: {', '.join(opt['plan_markers'][:6])}")
    finally:
        spark.stop()

    report = {
        "engine": "distributed",
        "generated_at": datetime.now(timezone.utc).astimezone().isoformat(),
        "runs_per_experiment": args.runs,
        "warmup": args.warmup,
        "experiments": results,
    }

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"\n报告已写入 {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
