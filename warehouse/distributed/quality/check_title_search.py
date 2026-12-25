#!/usr/bin/env python3
"""运行 9169 扩展版 B05 用例并生成验收报告。

用例来源：
  title_search_9169/expected.json        29 个 B05 通用用例（另含 5 个 B14，由 R2 负责）
  title_search_9169/extended_cases.json  3 个扩展版 B05 用例

每个用例用真实适配器的 execute("B05", params) 执行，按行序逐行比较；
空白关键词用例比较错误消息“请输入片名”。结果写入
warehouse/distributed/quality/title_search_9169_report.json。

用法：
    python warehouse/distributed/quality/check_title_search.py
    python warehouse/distributed/quality/check_title_search.py --cases-dir path/to/title_search_9169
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
DEFAULT_OUT = REPO_ROOT / "warehouse" / "distributed" / "quality" / "title_search_9169_report.json"


def compare_rows(actual: list[dict], expected: list[dict]) -> tuple[bool, str]:
    if len(actual) != len(expected):
        return False, f"行数不一致：实际 {len(actual)}，期望 {len(expected)}"
    for index, (got, want) in enumerate(zip(actual, expected), start=1):
        if got != want:
            return False, f"第 {index} 行不一致：实际 {got}，期望 {want}"
    return True, ""


def resolve_one(keyword: str) -> dict:
    from warehouse.distributed.title_search import resolve_title

    return resolve_title(keyword)


def load_cases(cases_dir: Path) -> tuple[list[dict], list[dict]]:
    expected_path = cases_dir / "expected.json"
    extended_path = cases_dir / "extended_cases.json"
    if not expected_path.exists():
        raise FileNotFoundError(f"缺少用例文件：{expected_path}")
    if not extended_path.exists():
        raise FileNotFoundError(f"缺少用例文件：{extended_path}")

    expected = json.loads(expected_path.read_text(encoding="utf-8"))
    extended = json.loads(extended_path.read_text(encoding="utf-8"))
    b05 = [case for case in expected if case.get("query_id") == "B05"]
    extra_b05 = [case for case in extended if case.get("query_id") == "B05"]
    return b05, extra_b05


def main() -> int:
    parser = argparse.ArgumentParser(description="运行 9169 扩展版 B05 用例")
    parser.add_argument(
        "--cases-dir",
        type=Path,
        default=DEFAULT_CASES_DIR,
        help="包含 expected.json 与 extended_cases.json 的目录",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=DEFAULT_OUT,
        help="报告输出路径",
    )
    args = parser.parse_args()

    cases_dir = args.cases_dir.expanduser().resolve()
    try:
        base_cases, extra_cases = load_cases(cases_dir)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"用例加载失败：{exc}", file=sys.stderr)
        return 2

    # 先核对共享解析函数与参考 resolved 是否一致，再启动 Spark。
    resolver_problems: list[str] = []
    for case in base_cases + extra_cases:
        keyword = (case.get("params") or {}).get("keyword")
        expected_error = case.get("error")
        try:
            got = resolve_one(keyword)
            if expected_error is not None:
                resolver_problems.append(
                    f"{case['case_id']}: 期望错误 {expected_error!r}，实际解析为 {got}"
                )
            elif got != case.get("resolved"):
                resolver_problems.append(
                    f"{case['case_id']}: 解析结果 {got}，期望 {case.get('resolved')}"
                )
        except Exception as exc:  # noqa: BLE001
            if expected_error is None or str(exc) != expected_error:
                resolver_problems.append(
                    f"{case['case_id']}: 解析异常 {str(exc)!r}，期望 {expected_error!r}"
                )

    if resolver_problems:
        print("共享解析函数与 9169 参考结果不一致：", file=sys.stderr)
        for item in resolver_problems:
            print(f"  {item}", file=sys.stderr)
        return 2
    print(
        f"共享解析函数核对通过：{len(base_cases)} 个通用 B05 + "
        f"{len(extra_cases)} 个扩展 B05 用例"
    )

    from warehouse.distributed.adapter import Adapter

    adapter = Adapter()
    adapter.connect()
    try:
        lookup_info: dict = {}
        try:
            lookup_info = {
                "rows": adapter.session.sql(
                    "SELECT COUNT(*) FROM movie_dw.title_lookup_9169"
                ).first()[0],
                "distinct_keys": adapter.session.sql(
                    "SELECT COUNT(DISTINCT normalized_title) FROM movie_dw.title_lookup_9169"
                ).first()[0],
                "distinct_entities": adapter.session.sql(
                    "SELECT COUNT(DISTINCT entity_id) FROM movie_dw.title_lookup_9169"
                ).first()[0],
            }
        except Exception as exc:  # noqa: BLE001
            lookup_info = {"error": str(exc)}

        results: list[dict] = []
        for case in base_cases + extra_cases:
            case_id = case["case_id"]
            params = case.get("params") or {}
            expected_error = case.get("error")
            expected_rows = case.get("rows")
            started = time.perf_counter()
            actual_rows: list[dict] | None = None
            error: str | None = None
            passed = False
            message = ""

            try:
                actual_rows = adapter.execute(case.get("query_id", "B05"), params)
            except Exception as exc:  # noqa: BLE001
                error = str(exc)
            elapsed_ms = round((time.perf_counter() - started) * 1000, 3)

            if expected_error is not None:
                if actual_rows is None and error == expected_error:
                    passed = True
                    message = "错误消息一致"
                elif actual_rows is not None:
                    message = f"期望错误 {expected_error!r}，实际返回 {len(actual_rows)} 行"
                else:
                    message = f"期望错误 {expected_error!r}，实际 {error!r}"
            elif actual_rows is not None and expected_rows is not None:
                passed, message = compare_rows(actual_rows, expected_rows)

            results.append(
                {
                    "case_id": case_id,
                    "query_id": case.get("query_id", "B05"),
                    "params": params,
                    "resolved": case.get("resolved"),
                    "expected_row_count": (
                        len(expected_rows) if expected_rows is not None else None
                    ),
                    "row_count": len(actual_rows) if actual_rows is not None else None,
                    "status": "pass" if passed else "fail",
                    "elapsed_ms": elapsed_ms,
                    "message": message,
                    "error": error,
                    "actual_rows": actual_rows,
                }
            )
            print(f"{case_id}: {'pass' if passed else 'fail'} ({elapsed_ms} ms) {message}")

        passed_count = sum(1 for item in results if item["status"] == "pass")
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
            "lookup": lookup_info,
            "cases": results,
            "summary": {
                "total": len(results),
                "passed": passed_count,
                "failed": len(results) - passed_count,
            },
        }
    finally:
        adapter.close()

    out = args.out.expanduser().resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(
        f"\n总计 {report['summary']['total']} 项："
        f"通过 {report['summary']['passed']}，失败 {report['summary']['failed']}"
    )
    print(f"报告：{out}")
    return 0 if report["summary"]["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
