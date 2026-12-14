"""结果规范化、哈希与 golden 对比。

这里先实现 B01 闭环所需的最小能力；三库结果对比可以在同一套函数上扩展。
"""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Any


def _canonical_json_text(value: str) -> str | None:
    """把 JSON 文本列规范成同一种写法，便于跨引擎比较。

    PostgreSQL 的 jsonb 文本输出带空格且键按长度排序，SQLite 的
    json_group_object/json_object 不带空格且保留插入顺序；解析后重新序列化，
    两边就能逐值相等。
    """
    text = value.strip()
    if len(text) < 2 or text[0] not in "[{" or text[-1] not in "]}":
        return None
    try:
        parsed = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return None
    if not isinstance(parsed, (list, dict)):
        return None
    return json.dumps(
        parsed,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def normalize_value(value: Any) -> Any:
    """统一空值、浮点精度、JSON 文本与特殊数值，便于哈希和比较。"""
    if value is None or isinstance(value, (int, bool)):
        return value
    if isinstance(value, str):
        return _canonical_json_text(value) or value
    if isinstance(value, float):
        if math.isnan(value):
            return "NaN"
        if math.isinf(value):
            return "Infinity" if value > 0 else "-Infinity"
        rounded = round(value, 6)
        return 0.0 if rounded == 0 else rounded
    return value


def _canonical_columns(columns: list[str]) -> list[str]:
    return sorted(columns)


def _canonical_row(row: dict[str, Any], columns: list[str]) -> tuple[Any, ...]:
    return tuple(normalize_value(row.get(column)) for column in columns)


def _row_sort_key(values: tuple[Any, ...]) -> str:
    return json.dumps(values, ensure_ascii=False, sort_keys=True, default=str)


def result_hash(rows: list[dict[str, Any]], columns: list[str]) -> str:
    """对行序不敏感的结果计算 SHA-256。"""
    ordered_columns = _canonical_columns(columns)
    canonical_rows = [
        _canonical_row(row, ordered_columns) for row in rows
    ]
    canonical_rows.sort(key=_row_sort_key)
    payload = json.dumps(
        {"columns": ordered_columns, "rows": canonical_rows},
        ensure_ascii=False,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _validate_columns(
    rows: list[dict[str, Any]], columns: list[str]
) -> str | None:
    expected = set(columns)
    for index, row in enumerate(rows):
        actual = set(row)
        if actual != expected:
            missing = sorted(expected - actual)
            extra = sorted(actual - expected)
            return (
                f"第 {index + 1} 行列名不一致："
                f"缺少 {missing or '无'}，多出 {extra or '无'}"
            )
    return None


def _values_match(left: Any, right: Any, tolerance: float) -> bool:
    left = normalize_value(left)
    right = normalize_value(right)
    if left is None or right is None:
        return left is None and right is None
    if isinstance(left, bool) or isinstance(right, bool):
        return left == right
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return abs(float(left) - float(right)) <= tolerance
    return left == right


def _rows_match(
    left: dict[str, Any],
    right: dict[str, Any],
    columns: list[str],
    tolerance: float,
) -> bool:
    return all(
        _values_match(left[column], right[column], tolerance)
        for column in columns
    )


def compare_rows(
    left_rows: list[dict[str, Any]],
    right_rows: list[dict[str, Any]],
    columns: list[str],
    tolerance: float = 1e-6,
    sample_limit: int = 5,
) -> dict[str, Any]:
    """按行多重集比较，行序不敏感，浮点允许误差。"""
    column_error = _validate_columns(left_rows, columns)
    if column_error is None:
        column_error = _validate_columns(right_rows, columns)
    if column_error is not None:
        return {
            "equal": False,
            "left_rows": len(left_rows),
            "right_rows": len(right_rows),
            "missing_from_right": [],
            "extra_in_right": [],
            "message": column_error,
        }

    unmatched = list(right_rows)
    missing: list[dict[str, Any]] = []
    missing_count = 0
    for left in left_rows:
        for index, right in enumerate(unmatched):
            if _rows_match(left, right, columns, tolerance):
                unmatched.pop(index)
                break
        else:
            missing_count += 1
            if len(missing) < sample_limit:
                missing.append(left)

    equal = missing_count == 0 and not unmatched
    if equal:
        message = "结果一致"
    else:
        message = (
            f"左侧 {len(left_rows)} 行，右侧 {len(right_rows)} 行；"
            f"左侧有 {missing_count} 行未匹配，右侧有 {len(unmatched)} 行未匹配"
        )
    return {
        "equal": equal,
        "left_rows": len(left_rows),
        "right_rows": len(right_rows),
        "missing_from_right": missing,
        "extra_in_right": unmatched[:sample_limit],
        "message": message,
    }


def load_golden(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def check_golden(
    rows: list[dict[str, Any]],
    columns: list[str],
    golden_path: Path,
    tolerance: float = 1e-6,
) -> dict[str, Any]:
    golden = load_golden(golden_path)
    golden_columns = golden.get("columns") or columns
    if set(golden_columns) != set(columns):
        return {
            "path": str(golden_path),
            "equal": False,
            "golden_row_count": golden.get("row_count"),
            "result_hash": result_hash(rows, columns),
            "golden_hash": result_hash(
                golden.get("rows", []), golden_columns
            ),
            "message": (
                f"列名不一致：结果 {columns}，golden {golden_columns}"
            ),
        }

    comparison = compare_rows(
        rows,
        golden.get("rows", []),
        golden_columns,
        tolerance=tolerance,
    )
    comparison.update(
        {
            "path": str(golden_path),
            "golden_row_count": golden.get("row_count"),
            "golden_dataset_version": golden.get("dataset_version"),
            "golden_dataset_scope": golden.get("dataset_scope"),
            "result_hash": result_hash(rows, columns),
            "golden_hash": result_hash(
                golden.get("rows", []), golden_columns
            ),
        }
    )
    return comparison
