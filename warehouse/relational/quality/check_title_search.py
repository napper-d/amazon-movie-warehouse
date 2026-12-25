#!/usr/bin/env python3
"""R2（PostgreSQL）9169 扩展版验收：B05 基表版/汇总版 32 项 + B14 5 项。

用例来源：
  title_search_9169/expected.json        29 个 B05 通用用例 + 5 个 B14 用例
  title_search_9169/extended_cases.json  3 个扩展版 B05 用例

B05 基表版用 Adapter(scope="full", base_tables=True) 绕过汇总表；
B05 汇总版用 Adapter(scope="full")（entity_review_score 存在时自动启用）。
B14 按当前 master 的 9 列契约执行；工具包 expected.json 的 B14 还是旧的 6 列，
因此 B14 对比 entity_id/display_title/year/product_count/review_count 和
products 内共同字段，另要求实际结果带 page_status 与新增的 3 个溯源列。

结果写入 warehouse/relational/quality/title_search_9169_report.json。
"""
from __future__ import annotations

import argparse
import decimal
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
    REPO_ROOT
    / "warehouse"
    / "relational"
    / "quality"
    / "title_search_9169_report.json"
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


def _jsonable(value):
    if isinstance(value, decimal.Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, (datetime,)):
        return value.isoformat()
    if isinstance(value, list):
        return [_jsonable(item) for item in value]
    if isinstance(value, dict):
        return {key: _jsonable(item) for key, item in value.items()}
    return value


def normalize_rows(rows):
    return [_jsonable(row) for row in rows]


def resolve_one(keyword: str) -> dict:
    from warehouse.relational.title_search import resolve_title

    return resolve_title(keyword)


def load_cases(cases_dir: Path):
    expected = json.loads((cases_dir / "expected.json").read_text(encoding="utf-8"))
    extended = json.loads((cases_dir / "extended_cases.json").read_text(encoding="utf-8"))
    b05 = [case for case in expected if case.get("query_id") == "B05"]
    b14 = [case for case in expected if case.get("query_id") == "B14"]
    extra_b05 = [case for case in extended if case.get("query_id") == "B05"]
    return b05, extra_b05, b14


def compare_b05(actual, expected) -> tuple[bool, str]:
    if len(actual) != len(expected):
        return False, f"行数不一致：实际 {len(actual)}，期望 {len(expected)}"
    for index, (got, want) in enumerate(zip(actual, expected), start=1):
        if got != want:
            return False, f"第 {index} 行不一致：实际 {got}，期望 {want}"
    return True, ""


def compare_b14(actual, expected) -> tuple[bool, str]:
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


def run_case(adapter, case: dict, comparator) -> dict:
    case_id = case["case_id"]
    params = case.get("params") or {}
    expected_error = case.get("error")
    expected_rows = case.get("rows")
    started = time.perf_counter()
    actual_rows = None
    error = None
    try:
        actual_rows = normalize_rows(adapter.execute(case.get("query_id", "B05"), params))
    except Exception as exc:  # noqa: BLE001
        error = str(exc)
    elapsed_ms = round((time.perf_counter() - started) * 1000, 3)

    passed = False
    message = ""
    if expected_error is not None:
        if actual_rows is None and error == expected_error:
            passed = True
            message = "错误消息一致"
        elif actual_rows is not None:
            message = f"期望错误 {expected_error!r}，实际返回 {len(actual_rows)} 行"
        else:
            message = f"期望错误 {expected_error!r}，实际 {error!r}"
    elif actual_rows is not None and expected_rows is not None:
        passed, message = comparator(actual_rows, expected_rows)

    return {
        "case_id": case_id,
        "query_id": case.get("query_id", "B05"),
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


def lookup_summary(connection, schema: str) -> dict:
    from psycopg import sql

    table = sql.Identifier(schema, "title_lookup_9169")
    with connection.cursor() as cursor:
        cursor.execute(
            sql.SQL(
                "SELECT COUNT(*) AS rows, COUNT(DISTINCT normalized_title) AS distinct_keys, "
                "COUNT(DISTINCT entity_id) AS distinct_entities FROM {}"
            ).format(table)
        )
        info = dict(cursor.fetchone())
        cursor.execute(
            sql.SQL(
                "SELECT COUNT(*) AS ambiguous_keys FROM "
                "(SELECT normalized_title FROM {} GROUP BY normalized_title HAVING COUNT(*) > 1) AS a"
            ).format(table)
        )
        info.update(dict(cursor.fetchone()))
    return info


def main() -> int:
    parser = argparse.ArgumentParser(description="运行 R2 PostgreSQL 的 9169 验收用例")
    parser.add_argument("--cases-dir", type=Path, default=DEFAULT_CASES_DIR)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()

    cases_dir = args.cases_dir.expanduser().resolve()
    try:
        b05_cases, extra_cases, b14_cases = load_cases(cases_dir)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"用例加载失败：{exc}", file=sys.stderr)
        return 2

    resolver_problems = []
    for case in b05_cases + extra_cases + b14_cases:
        keyword = (case.get("params") or {}).get("keyword")
        expected_error = case.get("error")
        try:
            got = resolve_one(keyword)
            if expected_error is not None:
                resolver_problems.append(f"{case['case_id']}: 期望错误 {expected_error!r}，实际解析为 {got}")
            elif got != case.get("resolved"):
                resolver_problems.append(f"{case['case_id']}: 解析结果 {got}，期望 {case.get('resolved')}")
        except Exception as exc:  # noqa: BLE001
            if expected_error is None or str(exc) != expected_error:
                resolver_problems.append(f"{case['case_id']}: 解析异常 {str(exc)!r}，期望 {expected_error!r}")
    if resolver_problems:
        print("共享解析函数与 9169 参考结果不一致：", file=sys.stderr)
        for item in resolver_problems:
            print(f"  {item}", file=sys.stderr)
        return 2
    print(f"共享解析函数核对通过：{len(b05_cases)} 个通用 B05 + {len(extra_cases)} 个扩展 B05 + {len(b14_cases)} 个 B14")

    from warehouse.relational.adapter import Adapter

    b05_all = b05_cases + extra_cases
    report = {
        "engine": "relational",
        "dataset_version": "20261202",
        "dataset_scope": "extended/full",
        "generated_at": datetime.now(timezone.utc).astimezone().isoformat(),
        "environment": {
            "python": platform.python_version(),
            "platform": platform.platform(),
        },
        "b05_base": [],
        "b05_summary": [],
        "b14": [],
        "defaults": [],
    }

    try:
        base_adapter = Adapter("full", base_tables=True)
        base_adapter.connect()
        summary_adapter = Adapter("full")
        summary_adapter.connect()
    except Exception as exc:  # noqa: BLE001
        print(f"连接 PostgreSQL 失败：{exc}", file=sys.stderr)
        return 2

    try:
        report["engine_version"] = base_adapter.engine_version
        report["schema"] = base_adapter.schema
        report["summary_available"] = "B05" in summary_adapter.summary_queries
        report["lookup"] = lookup_summary(summary_adapter.connection, summary_adapter.schema)
        print(
            "环境：%s，schema=%s，title_lookup_9169=%s 行；汇总版可用=%s"
            % (
                base_adapter.engine_version,
                base_adapter.schema,
                report["lookup"].get("rows"),
                report["summary_available"],
            )
        )

        for case in b05_all:
            result = run_case(base_adapter, case, compare_b05)
            report["b05_base"].append(result)
            print(f"B05 基表版 {case['case_id']}: {result['status']} ({result['elapsed_ms']} ms) {result['message']}")

        if not report["summary_available"]:
            print(
                "未发现 entity_review_score，B05 汇总版未启用；汇总版用例记为失败",
                file=sys.stderr,
            )
            for case in b05_all:
                report["b05_summary"].append(
                    {
                        "case_id": case["case_id"],
                        "query_id": "B05",
                        "params": case.get("params") or {},
                        "status": "fail",
                        "elapsed_ms": 0,
                        "message": "汇总版未启用：缺少 entity_review_score",
                        "error": None,
                        "actual_rows": None,
                    }
                )
        else:
            for case in b05_all:
                result = run_case(summary_adapter, case, compare_b05)
                result["summary_sql_used"] = True
                report["b05_summary"].append(result)
                print(f"B05 汇总版 {case['case_id']}: {result['status']} ({result['elapsed_ms']} ms) {result['message']}")

        for case in b14_cases:
            result = run_case(summary_adapter, case, compare_b14)
            report["b14"].append(result)
            print(f"B14 {case['case_id']}: {result['status']} ({result['elapsed_ms']} ms) {result['message']}")

        # 默认参数回归（不是 32 个用例的一部分，单独记录）。
        default_b05 = next(case for case in b05_cases if case["case_id"] == "B05-23")
        for label, adapter in (("b05_base", base_adapter), ("b05_summary", summary_adapter)):
            case = dict(default_b05)
            case["case_id"] = f"B05-default-{label}"
            case["params"] = {}
            result = run_case(adapter, case, compare_b05)
            report["defaults"].append(result)
            print(f"{case['case_id']}: {result['status']} ({result['elapsed_ms']} ms) {result['message']}")
        default_b14 = next(case for case in b14_cases if case["case_id"] == "B14-31")
        case = dict(default_b14)
        case["case_id"] = "B14-default"
        case["params"] = {}
        result = run_case(summary_adapter, case, compare_b14)
        report["defaults"].append(result)
        print(f"{case['case_id']}: {result['status']} ({result['elapsed_ms']} ms) {result['message']}")

        def summarize(items):
            return {
                "total": len(items),
                "passed": sum(1 for item in items if item["status"] == "pass"),
                "failed": sum(1 for item in items if item["status"] != "pass"),
            }

        required = report["b05_base"] + report["b05_summary"] + report["b14"]
        report["summary"] = {
            "b05_base": summarize(report["b05_base"]),
            "b05_summary": summarize(report["b05_summary"]),
            "b14": summarize(report["b14"]),
            "defaults": summarize(report["defaults"]),
            "total": len(required),
            "passed": sum(1 for item in required if item["status"] == "pass"),
            "failed": sum(1 for item in required if item["status"] != "pass"),
        }
        report["notes"] = [
            "B05 基表版通过 --base-tables 绕过汇总表/物化视图；B05 汇总版使用 entity_review_score。",
            "B14 按当前 master 的 9 列契约验证；工具包 expected.json 的 B14 仍是旧的 6 列，"
            "因此对比共同字段并检查新增的 page_status 与 3 个溯源列。",
        ]
        print(
            f"\nB05 基表版 {report['summary']['b05_base']['passed']}/{report['summary']['b05_base']['total']}，"
            f"B05 汇总版 {report['summary']['b05_summary']['passed']}/{report['summary']['b05_summary']['total']}，"
            f"B14 {report['summary']['b14']['passed']}/{report['summary']['b14']['total']}"
        )
    finally:
        base_adapter.close()
        summary_adapter.close()

    out = args.out.expanduser().resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"报告：{out}")
    return 0 if report["summary"]["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
