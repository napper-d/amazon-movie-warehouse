"""查询目录读取与参数校验。

`queries.yaml` 只使用项目需要的一小部分 YAML 语法，这里用标准库解析，
避免引入 PyYAML 依赖。runner、参考适配器和 golden 生成脚本共用本模块。
"""
from __future__ import annotations

import ast
from pathlib import Path
from typing import Any
import unicodedata


def split_top_level(text: str) -> list[str]:
    parts: list[str] = []
    buffer: list[str] = []
    depth = 0
    quote: str | None = None
    for char in text:
        if quote:
            buffer.append(char)
            if char == quote:
                quote = None
            continue
        if char in ("'", '"'):
            quote = char
            buffer.append(char)
        elif char in "[{(":
            depth += 1
            buffer.append(char)
        elif char in "]})":
            depth -= 1
            buffer.append(char)
        elif char == "," and depth == 0:
            parts.append("".join(buffer).strip())
            buffer = []
        else:
            buffer.append(char)
    if buffer or text.strip():
        parts.append("".join(buffer).strip())
    return [part for part in parts if part]


def parse_scalar(value: str) -> Any:
    value = value.strip()
    if not value:
        return None
    if value.startswith("[") and value.endswith("]"):
        inner = value[1:-1].strip()
        return [parse_scalar(item) for item in split_top_level(inner)] if inner else []
    if value.startswith("{") and value.endswith("}"):
        result: dict[str, Any] = {}
        for item in split_top_level(value[1:-1]):
            key, _, raw = item.partition(":")
            result[key.strip()] = parse_scalar(raw)
        return result
    if (value.startswith('"') and value.endswith('"')) or (
        value.startswith("'") and value.endswith("'")
    ):
        try:
            return ast.literal_eval(value)
        except (SyntaxError, ValueError):
            return value[1:-1]
    lowered = value.lower()
    if lowered in {"true", "false"}:
        return lowered == "true"
    if lowered in {"null", "none", "~"}:
        return None
    try:
        return int(value)
    except ValueError:
        pass
    try:
        return float(value)
    except ValueError:
        return value


def load_catalog(path: Path) -> list[dict[str, Any]]:
    """解析本项目使用的简单 YAML 子集。"""
    entries: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    in_params = False

    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        if raw.startswith("- id:"):
            if current is not None:
                entries.append(current)
            current = {
                "id": raw.split(":", 1)[1].strip(),
                "params": {},
                "output": [],
            }
            in_params = False
            continue
        if current is None:
            continue

        indent = len(raw) - len(raw.lstrip(" "))
        line = raw.strip()
        if indent == 2:
            key, _, value = line.partition(":")
            key = key.strip()
            if key == "params":
                in_params = True
            else:
                in_params = False
                current[key] = parse_scalar(value)
        elif indent == 4 and in_params:
            key, _, value = line.partition(":")
            current["params"][key.strip()] = parse_scalar(value)

    if current is not None:
        entries.append(current)
    return entries


def catalog_by_id(path: Path) -> dict[str, dict[str, Any]]:
    return {entry["id"]: entry for entry in load_catalog(path)}


def default_params(entry: dict[str, Any]) -> dict[str, Any]:
    return {
        key: spec["default"]
        for key, spec in entry.get("params", {}).items()
        if isinstance(spec, dict) and "default" in spec
    }


def sql_params(entry: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
    """为按人名检索的 SQL 补充与交付包一致的名字键。"""
    if not entry.get("normalize_person_name"):
        return params
    folded = unicodedata.normalize("NFC", params["person_name"]).casefold()
    separated = "".join(char if char.isalnum() else " " for char in folded)
    decomposed = unicodedata.normalize("NFKD", separated)
    words = "".join(
        char if char.isalnum() else " "
        for char in decomposed
        if not unicodedata.combining(char)
    )
    return {**params, "person_name_key": " ".join(words.split())}


def _coerce_value(query_id: str, name: str, spec: dict[str, Any], value: Any) -> Any:
    kind = spec.get("type")
    try:
        if kind == "int":
            if isinstance(value, bool):
                raise ValueError
            value = int(value)
        elif kind == "float":
            if isinstance(value, bool):
                raise ValueError
            value = float(value)
        elif kind == "bool":
            if isinstance(value, str):
                lowered = value.strip().lower()
                if lowered not in {"true", "false"}:
                    raise ValueError
                value = lowered == "true"
            elif not isinstance(value, bool):
                raise ValueError
        elif kind == "string":
            value = str(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"{query_id} 参数 {name} 需要 {kind}，收到 {value!r}"
        ) from exc

    enum = spec.get("enum")
    if enum is not None and value not in enum:
        raise ValueError(
            f"{query_id} 参数 {name} 必须是 {enum} 之一，收到 {value!r}"
        )
    return value


def resolve_params(
    entry: dict[str, Any], overrides: dict[str, Any] | None = None
) -> dict[str, Any]:
    """合并默认参数并做类型/枚举校验。"""
    query_id = entry.get("id", "?")
    declared = entry.get("params", {})
    overrides = overrides or {}
    if not isinstance(overrides, dict):
        raise ValueError(f"{query_id} 参数必须是 JSON 对象")
    unknown = sorted(set(overrides) - set(declared))
    if unknown:
        raise ValueError(f"{query_id} 未知参数：{', '.join(unknown)}")

    params = default_params(entry)
    for name, value in overrides.items():
        spec = declared[name]
        if not isinstance(spec, dict):
            params[name] = value
        else:
            params[name] = _coerce_value(query_id, name, spec, value)
    return params
