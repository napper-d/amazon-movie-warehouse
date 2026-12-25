#!/usr/bin/env python3
"""R3（Spark）B14 跨语言片名查询验收：运行 9169 的 5 个 B14 用例。

工具包 expected.json 的 B14 仍是旧的 6 列（没有 tconst/imdb_title_type/method，
products 没有 page_status），而当前 master 的 B14 契约是 9 列。因此本脚本按
当前 9 列契约执行：对比共同字段，并检查新增的 3 个溯源列和 page_status。

结果写入 warehouse/distributed/quality/title_search_9169_b14_report.json。
"""
from __future__ import annotations

import argparse
import json
import platform
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

DEFAULT_CASES_DIR = REPO_ROOT / "title_search_9169"
DEFAULT_OUT = (
    REPO_ROOT / "warehouse" / "distributed" / "quality" / "title_search_9169_b14_report.json"
)
B14_COLUMNS = [
    "entity_id",
    "display_title",
    "year",
    "tconst",
    "imdb_title_type",
    "method",
    "product_count",
    "review_count",
    "products",
]
B14_COMMON_PRODUCT_FIELDS = (
    "product_title",
    "v8_class",
    "media_format",
    "review_count",
)


def resolve_one(keyword: str) -> dict:
    from warehouse.distributed.title_search import resolve_title

    return resolve_title(keyword)


def load_cases(cases_dir: Path) -> list[dict]:
    expected = json.loads((cases_dir / "expected.json").read_text(encoding="utf-8"))
    return [case for case in expected if case.get("query_id") == "B14"]


def compare_b14(actual: list[dict], expected: list[dict]) -> tuple[bool, str]:
    if len(actual) != len(expected):
        return False, f"行数不一致：实际 {len(actual)}，期望 {len(expected)}"
    for index, (got, want) in enumerate(zip(actual, expected), start=1):
        if list(got.keys()) != B14_COLUMNS:
            return False, f"第 {index} 行输出列 {list(got.keys())}，期望 {B14_COLUMNS}"
        for column in ("entity_id", "display_title", "year", "product_count", "review_count"):
            if got.get(column) != want.get(column):
                return (
                    False,
                    f"第 {index} 行 {column}：实际 {got.get(column)!r}，期望 {want.get(column)!r}",
                )
        try:
            got_products = json.loads(got["products"])
            want_products = json.loads(want["products"])
        except (TypeError, json.JSONDecodeError) as exc:
            return False, f"第 {index} 行 products 不是合法 JSON：{exc}"
        if set(got_products) != set(want_products):
            return (
                False,
                f"第 {index} 行 products 的 ASIN 集合不同：实际 {len(got_products)}，期望 {len(want_products)}",
            )
        for asin, want_product in want_products.items():
            got_product = got_products[asin]
            if not isinstance(got_product, dict) or "page_status" not in got_product:
                return False, f"第 {index} 行 {asin} 缺少当前契约要求的 page_status"
            for field in B14_COMMON_PRODUCT_FIELDS:
                if got_product.get(field) != want_product.get(field):
                    return (
                        False,
                        f"第 {index} 行 {asin}.{field}：实际 {got_product.get(field)!r}，期望 {want_product.get(field)!r}",
                    )
    return True, ""


def run_case(adapter, case: dict) -> dict:
    params = case.get("params") or {}
    expected_rows = case.get("rows")
    started = time.perf_counter()
    actual_rows = None
    error = None
    try:
        actual_rows = adapter.execute("B14", params)
    except Exception as exc:  # noqa: BLE001
        error = str(exc)
    elapsed_ms = round((time.perf_counter() - started) * 1000, 3)
    if actual_rows is not None and expected_rows is not None:
        passed, message = compare_b14(actual_rows, expected_rows)
    else:
        passed, message = False, error or "未返回结果"
    return {
        "case_id": case["case_id"],
        "query_id": "B14",
        "params": params,
        "resolved": case.get("resolved"),
        "expected_row_count": len(expected_rows) if expected_rows is not None else None,
        "row_count": len(actual_rows) if actual_rows is not None else None,
        "status": "pass" if passed else "fail",
        "elapsed_ms": elapsed_ms,
        "message": message,
        "error": error,
        "actual_rows": actual_rows,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="运行 R3 Spark 的 9169 B14 验收用例")
    parser.add_argument("--cases-dir", type=Path, default=DEFAULT_CASES_DIR)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()

    cases_dir = args.cases_dir.expanduser().resolve()
    try:
        cases = load_cases(cases_dir)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"用例加载失败：{exc}", file=sys.stderr)
        return 2
    if not cases:
        print("没有 B14 用例", file=sys.stderr)
        return 2

    problems = []
    for case in cases:
        keyword = (case.get("params") or {}).get("keyword")
        try:
            got = resolve_one(keyword)
            if got != case.get("resolved"):
                problems.append(f"{case['case_id']}: 解析结果 {got}，期望 {case.get('resolved')}")
        except Exception as exc:  # noqa: BLE001
            problems.append(f"{case['case_id']}: 解析异常 {str(exc)!r}")
    if problems:
        print("共享解析函数与 B14 参考结果不一致：", file=sys.stderr)
        for item in problems:
            print(f"  {item}", file=sys.stderr)
        return 2
    print(f"共享解析函数核对通过：{len(cases)} 个 B14 用例")

    from warehouse.distributed.adapter import Adapter

    adapter = Adapter()
    adapter.connect()
    try:
        lookup_rows = adapter.session.sql(
            "SELECT COUNT(*) FROM movie_dw.title_lookup_9169"
        ).first()[0]
        results = []
        for case in cases:
            result = run_case(adapter, case)
            results.append(result)
            print(f"{case['case_id']}: {result['status']} ({result['elapsed_ms']} ms) {result['message']}")

        default_case = dict(next(case for case in cases if case["case_id"] == "B14-31"))
        default_case["case_id"] = "B14-default"
        default_case["params"] = {}
        default_result = run_case(adapter, default_case)
        print(f"{default_case['case_id']}: {default_result['status']} ({default_result['elapsed_ms']} ms) {default_result['message']}")

        report = {
            "engine": adapter.engine,
            "engine_version": adapter.engine_version,
            "dataset_version": "20261202",
            "dataset_scope": "extended/full",
            "generated_at": datetime.now(timezone.utc).astimezone().isoformat(),
            "environment": {
                "python": platform.python_version(),
                "platform": platform.platform(),
            },
            "lookup_rows": lookup_rows,
            "cases": results,
            "defaults": [default_result],
            "summary": {
                "total": len(results),
                "passed": sum(1 for item in results if item["status"] == "pass"),
                "failed": sum(1 for item in results if item["status"] != "pass"),
                "default_passed": 1 if default_result["status"] == "pass" else 0,
            },
            "notes": [
                "B14 按当前 master 的 9 列契约验证；工具包 expected.json 的 B14 仍是旧的 6 列，"
                "比较共同字段并检查新增的 page_status 与 3 个溯源列。",
            ],
        }
    finally:
        adapter.close()

    out = args.out.expanduser().resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"\nB14 总计 {report['summary']['total']} 项：通过 {report['summary']['passed']}，失败 {report['summary']['failed']}")
    print(f"报告：{out}")
    return 0 if report["summary"]["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
