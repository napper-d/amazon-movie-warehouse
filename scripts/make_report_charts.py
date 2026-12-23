#!/usr/bin/env python3
"""生成报告/PPT 用统计图（SVG + PNG）。

数据来源：
- docs/figures/chart_data_20261223.json：2026-12-23 UI 全量实测（预热 1 次 + 正式 5 次中位数）与各库优化前后数字
- bench/catalog/golden/B02.json、B08.json、B09.json：抽样 golden 数据

用法：
    .venv/Scripts/python.exe scripts/make_report_charts.py
"""
from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIG_DIR = ROOT / "docs" / "figures"
DATA_FILE = FIG_DIR / "chart_data_20261223.json"
GOLDEN_DIR = ROOT / "bench" / "catalog" / "golden"

FONT = '"Microsoft YaHei","Segoe UI",sans-serif'
COLORS = {
    "relational": "#2563eb",
    "graph": "#10b981",
    "distributed": "#f59e0b",
    "before": "#9ca3af",
    "after": "#2563eb",
    "grid": "#e5e7eb",
    "axis": "#6b7280",
    "text": "#111827",
    "muted": "#6b7280",
}


def esc(value: object) -> str:
    return (
        str(value)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def text(x, y, value, size=16, fill=None, anchor="start", weight="normal", extra="") -> str:
    fill = fill or COLORS["text"]
    return (
        f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" fill="{fill}" '
        f'text-anchor="{anchor}" font-weight="{weight}" {extra}>{esc(value)}</text>'
    )


def rect(x, y, w, h, fill, rx=0, extra="") -> str:
    return f'<rect x="{x:.1f}" y="{y:.1f}" width="{max(w, 0):.1f}" height="{h:.1f}" fill="{fill}" rx="{rx}" {extra}/>'


def line(x1, y1, x2, y2, stroke=None, width=1, extra="") -> str:
    stroke = stroke or COLORS["grid"]
    return (
        f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" '
        f'stroke="{stroke}" stroke-width="{width}" {extra}/>'
    )


def svg(width: int, height: int, body: list[str]) -> str:
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}">\n'
        f'<style>text{{font-family:{FONT};}}</style>\n'
        f'<rect width="{width}" height="{height}" fill="#ffffff"/>\n'
        + "\n".join(body)
        + "\n</svg>\n"
    )


def header(body, title, subtitle):
    body.append(text(56, 58, title, 32, weight="bold"))
    body.append(text(56, 94, subtitle, 17, COLORS["muted"]))


def footer(body, y, width, value):
    body.append(text(56, y, value, 14, COLORS["muted"]))


def fmt_ms(value: float) -> str:
    if value >= 1000:
        return f"{value:,.0f}"
    if value >= 100:
        return f"{value:.1f}"
    return f"{value:.2f}".rstrip("0").rstrip(".")


def chart_perf(data: dict) -> str:
    width, height = 1600, 960
    body: list[str] = []
    header(
        body,
        "三库核心查询耗时对比（UI 全量实测）",
        "数据版本 20261202 · 2026-12-23 · UI 桥接三库并行 · 预热 1 次 + 正式 5 次取中位数（engine_ms）",
    )
    # legend
    lx = 1040
    for key, label in (("relational", "关系型 PostgreSQL"), ("graph", "图 Neo4j"), ("distributed", "分布式 Spark")):
        body.append(rect(lx, 120, 16, 16, COLORS[key], 3))
        body.append(text(lx + 24, 134, label, 15))
        lx += 180

    left, right, top, bottom = 320, 1430, 165, 835
    log_min, log_max = 0.0, 4.0  # 1ms .. 10000ms
    plot_w = right - left
    plot_h = bottom - top

    def x_of(v: float) -> float:
        return left + (math.log10(max(v, 1.0)) - log_min) / (log_max - log_min) * plot_w

    for decade in range(0, 5):
        x = x_of(10 ** decade)
        body.append(line(x, top, x, bottom, COLORS["grid"], 1))
        label = "1 ms" if decade == 0 else (f"{10 ** decade:,} ms")
        body.append(text(x, bottom + 26, label, 14, COLORS["axis"], "middle"))
    body.append(line(left, top, left, bottom, COLORS["axis"], 1.5))
    body.append(line(left, bottom, right, bottom, COLORS["axis"], 1.5))

    queries = data["queries"]
    group_h = plot_h / len(queries)
    bar_h, gap = 17, 5
    group_total = 3 * bar_h + 2 * gap
    engines = (("relational", "关系型"), ("graph", "图"), ("distributed", "分布式"))
    for idx, q in enumerate(queries):
        gy = top + idx * group_h
        body.append(text(left - 18, gy + group_h / 2 + 6, f"{q['query_id']} {q['title']}", 18, anchor="end"))
        offset = (group_h - group_total) / 2
        for j, (key, _label) in enumerate(engines):
            value = q["medians"][key]
            y = gy + offset + j * (bar_h + gap)
            x1 = left
            x2 = x_of(value)
            body.append(rect(x1, y, x2 - x1, bar_h, COLORS[key], 3))
            body.append(text(x2 + 8, y + bar_h - 3, fmt_ms(value), 14, COLORS["text"]))
    footer(
        body,
        900,
        width,
        "横轴为对数刻度；三库在同一次 UI 请求内并行执行，耗时含并发竞争；本图是 2026-12-23 同日全量实测主口径，旧的不同日期 runner 记录仅作历史留档。",
    )
    footer(body, 926, width, "数据来源：docs/figures/chart_data_20261223.json；每查询 5 次正式运行的 engine_ms 中位数；三库 rows 逐行一致。")
    return svg(width, height, body)


def chart_b02() -> str:
    rows = json.loads((GOLDEN_DIR / "B02.json").read_text(encoding="utf-8"))["rows"]
    rows = sorted(rows, key=lambda r: r["year"])
    width, height = 1600, 820
    body: list[str] = []
    header(
        body,
        "B02 年度评论量趋势（抽样 golden）",
        f"数据集 20261202-sample · {rows[0]['year']}–{rows[-1]['year']} · 按评论年份统计电影评论量",
    )
    left, right, top, bottom = 110, 1510, 155, 690
    plot_w, plot_h = right - left, bottom - top
    max_count = max(r["review_count"] for r in rows)
    y_max = math.ceil(max_count / 2000) * 2000

    def x_of(i: int) -> float:
        return left + (i + 0.5) * plot_w / len(rows)

    def y_of(v: float) -> float:
        return bottom - v / y_max * plot_h

    for step in range(0, 5):
        v = y_max * step / 4
        y = y_of(v)
        body.append(line(left, y, right, y, COLORS["grid"], 1))
        body.append(text(left - 14, y + 5, f"{v:,.0f}", 14, COLORS["axis"], "end"))
    body.append(line(left, bottom, right, bottom, COLORS["axis"], 1.5))

    points = [(x_of(i), y_of(r["review_count"])) for i, r in enumerate(rows)]
    poly = " ".join(f"{x:.1f},{y:.1f}" for x, y in points)
    body.append(f'<polyline points="{poly}" fill="none" stroke="#2563eb" stroke-width="3"/>')
    body.append(f'<polygon points="{points[0][0]:.1f},{bottom:.1f} {poly} {points[-1][0]:.1f},{bottom:.1f}" fill="#2563eb" opacity="0.08"/>')
    for i, (r, (x, y)) in enumerate(zip(rows, points)):
        body.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="5" fill="#2563eb" stroke="#ffffff" stroke-width="2"/>')
        body.append(text(x, bottom + 26, r["year"], 14, COLORS["axis"], "middle"))
        body.append(text(x, y - 14, f"{r['review_count']:,}", 13, COLORS["text"], "middle"))
    footer(body, 760, width, "数据来源：bench/catalog/golden/B02.json（dataset_scope=sample）；golden 用于口径与趋势展示，不代表全量评论量。")
    return svg(width, height, body)


def chart_b08() -> str:
    rows = json.loads((GOLDEN_DIR / "B08.json").read_text(encoding="utf-8"))["rows"]
    width, height = 1600, 1120
    body: list[str] = []
    header(
        body,
        "B08 各类型作品数（抽样 golden）",
        "数据集 20261202-sample · 严格口径（IMDb 来源）· 按作品数降序",
    )
    left, right, top, bottom = 250, 1460, 150, 1040
    plot_w = right - left
    max_count = max(r["entity_count"] for r in rows)
    row_h = (bottom - top) / len(rows)
    bar_h = row_h * 0.62
    for i, r in enumerate(rows):
        y = top + i * row_h + (row_h - bar_h) / 2
        w = r["entity_count"] / max_count * plot_w
        body.append(text(left - 16, y + bar_h / 2 + 6, r["name_zh"], 16, anchor="end"))
        body.append(rect(left, y, w, bar_h, "#0ea5e9", 3))
        body.append(text(left + w + 8, y + bar_h / 2 + 5, f"{r['entity_count']:,}", 14))
    body.append(line(left, top - 4, left, bottom + 4, COLORS["axis"], 1.5))
    footer(body, 1088, width, "数据来源：bench/catalog/golden/B08.json（dataset_scope=sample）；完整 25 个类型，未做截断。")
    return svg(width, height, body)


def chart_b09() -> str:
    rows = json.loads((GOLDEN_DIR / "B09.json").read_text(encoding="utf-8"))["rows"][:10]
    width, height = 1600, 780
    body: list[str] = []
    header(
        body,
        "B09 演员合作 Top10（抽样 golden）",
        "数据集 20261202-sample · 共同出演作品数 Top10 组合（min_collaborations=2, top_n=20）",
    )
    left, right, top, bottom = 470, 1460, 155, 680
    plot_w = right - left
    max_count = max(r["collaboration_count"] for r in rows)
    row_h = (bottom - top) / len(rows)
    bar_h = row_h * 0.58
    for i, r in enumerate(rows):
        y = top + i * row_h + (row_h - bar_h) / 2
        w = r["collaboration_count"] / max_count * plot_w
        label = f"{r['person1_name']} × {r['person2_name']}"
        body.append(text(left - 16, y + bar_h / 2 + 6, label, 16, anchor="end"))
        body.append(rect(left, y, w, bar_h, "#8b5cf6", 3))
        body.append(text(left + w + 10, y + bar_h / 2 + 6, f"{r['collaboration_count']} 部", 15))
    body.append(line(left, top - 4, left, bottom + 4, COLORS["axis"], 1.5))
    footer(body, 730, width, "数据来源：bench/catalog/golden/B09.json（dataset_scope=sample）；用于展示合作网络中的高频组合，不替代图数据库多跳查询。")
    return svg(width, height, body)


def chart_optimization(data: dict) -> str:
    items = data["optimization"]
    width, height = 1600, 860
    body: list[str] = []
    header(
        body,
        "优化前后耗时对比（各库独立实验）",
        "单位毫秒 · 对数纵轴 · 来自各库 optimization 记录；部署形态与计时边界不同，仅看方向，不作严格排名",
    )
    # legend
    body.append(rect(110, 118, 16, 16, COLORS["before"], 3))
    body.append(text(134, 132, "优化前", 15))
    body.append(rect(230, 118, 16, 16, COLORS["after"], 3))
    body.append(text(254, 132, "优化后", 15))

    left, right, top, bottom = 120, 1510, 180, 670
    plot_w, plot_h = right - left, bottom - top
    y_min, y_max = 1.0, 10000.0

    def y_of(v: float) -> float:
        return bottom - (math.log10(max(v, y_min)) - math.log10(y_min)) / (
            math.log10(y_max) - math.log10(y_min)
        ) * plot_h

    for decade in range(0, 5):
        y = y_of(10 ** decade)
        body.append(line(left, y, right, y, COLORS["grid"], 1))
        label = "1 ms" if decade == 0 else f"{10 ** decade:,} ms"
        body.append(text(left - 14, y + 5, label, 14, COLORS["axis"], "end"))
    body.append(line(left, top, left, bottom, COLORS["axis"], 1.5))
    body.append(line(left, bottom, right, bottom, COLORS["axis"], 1.5))

    group_w = plot_w / len(items)
    bar_w = 86
    gap = 18
    for i, item in enumerate(items):
        cx = left + (i + 0.5) * group_w
        for j, (key, value) in enumerate((("before", item["before_ms"]), ("after", item["after_ms"]))):
            x = cx - bar_w - gap / 2 if key == "before" else cx + gap / 2
            y = y_of(value)
            body.append(rect(x, y, bar_w, bottom - y, COLORS[key], 4))
            body.append(text(x + bar_w / 2, y - 10, f"{fmt_ms(value)} ms", 15, anchor="middle"))
        speedup = item["before_ms"] / item["after_ms"]
        speed_text = f"加速 {speedup:,.1f}×" if speedup < 100 else f"加速 {speedup:,.0f}×"
        body.append(text(cx, top - 26, speed_text, 18, "#2563eb", "middle", "bold"))
        body.append(text(cx, bottom + 32, item["label"], 16, anchor="middle"))
    footer(body, 760, width, "数据来源：关系型 B09 物化视图（2292.418 → 1.344 ms）、分布式 B02 分区裁剪单年变体（2871.973 → 453.994 ms）、")
    footer(body, 786, width, "图库 B10 预计算合作边（802.125 → 30.072 ms）；分别来自各库 optimization/ 与 docs/figures/chart_data_20261223.json。")
    return svg(width, height, body)


def find_browser() -> str | None:
    candidates = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        shutil.which("msedge"),
        shutil.which("chrome"),
        shutil.which("chromium"),
    ]
    for candidate in candidates:
        if candidate and Path(candidate).exists():
            return str(candidate)
    return None


def render_png(svg_text: str, png_path: Path, width: int, height: int) -> None:
    browser = find_browser()
    if not browser:
        print(f"[warn] 未找到 Edge/Chrome，跳过 PNG 渲染：{png_path.name}")
        return
    with tempfile.TemporaryDirectory() as tmp:
        html_path = Path(tmp) / "chart.html"
        html_path.write_text(
            f'<!doctype html><html><head><meta charset="utf-8"><style>html,body{{margin:0;padding:0;overflow:hidden;background:#fff}}</style></head>'
            f'<body>{svg_text}</body></html>',
            encoding="utf-8",
        )
        profile = Path(tmp) / "profile"
        cmd = [
            browser,
            "--headless=new",
            "--disable-gpu",
            "--hide-scrollbars",
            "--no-first-run",
            "--disable-extensions",
            "--force-device-scale-factor=2",
            f"--user-data-dir={profile}",
            f"--window-size={width},{height}",
            f"--screenshot={png_path}",
            html_path.as_uri(),
        ]
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=90,
        )
        if not png_path.exists():
            print(f"[warn] PNG 渲染失败：{png_path.name} rc={result.returncode} {result.stderr[-300:]}")


def main() -> None:
    data = json.loads(DATA_FILE.read_text(encoding="utf-8"))
    charts = {
        "perf_three_engine": chart_perf(data),
        "b02_review_trend": chart_b02(),
        "b08_genre_distribution": chart_b08(),
        "b09_collaboration_top10": chart_b09(),
        "optimization_before_after": chart_optimization(data),
    }
    for name, svg_text in charts.items():
        svg_path = FIG_DIR / f"{name}.svg"
        png_path = FIG_DIR / f"{name}.png"
        svg_path.write_text(svg_text, encoding="utf-8")
        width = int(svg_text.split('width="', 1)[1].split('"', 1)[0])
        height = int(svg_text.split('height="', 1)[1].split('"', 1)[0])
        render_png(svg_text, png_path, width, height)
        print(f"generated {svg_path.name} + {png_path.name}")


if __name__ == "__main__":
    main()
