#!/usr/bin/env python3
"""清洗优化实验报告里的本机绝对路径。

已有报告若由旧版脚本生成，plan_excerpt 里会带开发者本机路径。
本脚本原地脱敏，不重跑实验，不改变任何测量数字。

用法：
    python warehouse/distributed/optimization/sanitize_report.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from warehouse.distributed import hadoop_env  # noqa: E402
from warehouse.distributed.optimization.plan_sanitize import (  # noqa: E402
    find_absolute_paths,
    sanitize_text,
)

REPORT = REPO_ROOT / "warehouse" / "distributed" / "optimization" / "experiment_report.json"


def main() -> int:
    if not REPORT.exists():
        print(f"报告不存在：{REPORT}", file=sys.stderr)
        return 1

    payload = json.loads(REPORT.read_text(encoding="utf-8"))
    before = json.dumps(payload, ensure_ascii=False)

    data_root = hadoop_env.warehouse_dir()
    for experiment in payload.get("experiments", []):
        for key in ("baseline", "optimized"):
            side = experiment.get(key)
            if isinstance(side, dict) and "plan_excerpt" in side:
                side["plan_excerpt"] = [
                    sanitize_text(
                        line, data_root=data_root, repo_root=REPO_ROOT
                    )
                    for line in side["plan_excerpt"]
                ]

    after = json.dumps(payload, ensure_ascii=False)
    remaining = find_absolute_paths(after)

    REPORT.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    changed = before != after
    print(f"报告：{REPORT.relative_to(REPO_ROOT).as_posix()}")
    print(f"已脱敏：{'是' if changed else '无变化'}")
    print(f"残留绝对路径：{len(remaining)} 处")
    if remaining:
        for item in remaining[:5]:
            print(f"  {item}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
