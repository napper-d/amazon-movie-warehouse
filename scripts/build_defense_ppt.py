r"""生成 7 分钟答辩 PPT（16:9）。

运行：
    .\.venv\Scripts\python.exe scripts\build_defense_ppt.py

输出：
    docs/06_报告与PPT/答辩PPT.pptx
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.util import Inches, Pt
from lxml import etree

ROOT = Path(__file__).resolve().parents[1]
FIG = ROOT / "docs" / "figures"
OUT = ROOT / "docs" / "06_报告与PPT" / "答辩PPT.pptx"

FONT = "Microsoft YaHei"
NAVY = RGBColor(0x16, 0x32, 0x4F)
NAVY2 = RGBColor(0x1F, 0x4E, 0x6C)
TEAL = RGBColor(0x2A, 0x9D, 0x8F)
TEAL_LIGHT = RGBColor(0xE6, 0xF4, 0xF2)
ORANGE = RGBColor(0xE7, 0x6F, 0x51)
ORANGE_LIGHT = RGBColor(0xFC, 0xEC, 0xE8)
BG = RGBColor(0xF7, 0xF9, 0xFC)
WHITE = RGBColor(0xFF, 0xFF, 0xFF)
TEXT = RGBColor(0x1F, 0x29, 0x37)
MUTED = RGBColor(0x6B, 0x72, 0x80)
BORDER = RGBColor(0xDD, 0xE4, 0xEC)
BLUE_LIGHT = RGBColor(0xE8, 0xF0, 0xF8)
GOLD = RGBColor(0xD9, 0x9A, 0x2B)

W, H = 13.333, 7.5


def set_font(run, size: float, bold: bool = False, color: RGBColor = TEXT) -> None:
    run.font.name = FONT
    run.font.size = Pt(size)
    run.font.bold = bold
    run.font.color.rgb = color
    rPr = run._r.get_or_add_rPr()
    ea = rPr.find(qn("a:ea"))
    if ea is None:
        ea = etree.SubElement(rPr, qn("a:ea"))
        latin = rPr.find(qn("a:latin"))
        if latin is not None:
            latin.addnext(ea)
    ea.set("typeface", FONT)


def add_text(
    slide,
    x: float,
    y: float,
    w: float,
    h: float,
    text: str,
    size: float = 16,
    bold: bool = False,
    color: RGBColor = TEXT,
    align=PP_ALIGN.LEFT,
    anchor=MSO_ANCHOR.TOP,
    line_spacing: float = 1.15,
    margin: float = 0.0,
):
    box = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    tf = box.text_frame
    tf.clear()
    tf.word_wrap = True
    tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = Inches(margin)
    tf.vertical_anchor = anchor
    lines = text.split("\n")
    for i, line in enumerate(lines):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.alignment = align
        p.line_spacing = line_spacing
        r = p.add_run()
        r.text = line
        set_font(r, size, bold, color)
    return box


def add_paragraphs(
    slide,
    x: float,
    y: float,
    w: float,
    h: float,
    items: list[dict],
    margin: float = 0.0,
):
    """items: [{text,size,bold,color,space_after,align,line_spacing}]"""
    box = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    tf = box.text_frame
    tf.clear()
    tf.word_wrap = True
    tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = Inches(margin)
    for i, item in enumerate(items):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.alignment = item.get("align", PP_ALIGN.LEFT)
        p.line_spacing = item.get("line_spacing", 1.12)
        p.space_after = Pt(item.get("space_after", 4))
        r = p.add_run()
        r.text = item["text"]
        set_font(
            r,
            item.get("size", 15),
            item.get("bold", False),
            item.get("color", TEXT),
        )
    return box


def add_rect(
    slide,
    x: float,
    y: float,
    w: float,
    h: float,
    fill: RGBColor = WHITE,
    line: RGBColor | None = BORDER,
    radius: float = 0.08,
    shape=MSO_SHAPE.ROUNDED_RECTANGLE,
):
    sh = slide.shapes.add_shape(shape, Inches(x), Inches(y), Inches(w), Inches(h))
    if shape == MSO_SHAPE.ROUNDED_RECTANGLE:
        try:
            sh.adjustments[0] = radius
        except Exception:
            pass
    sh.fill.solid()
    sh.fill.fore_color.rgb = fill
    if line is None:
        sh.line.fill.background()
    else:
        sh.line.color.rgb = line
        sh.line.width = Pt(0.75)
    sh.shadow.inherit = False
    if sh.has_text_frame:
        sh.text_frame.text = ""
    return sh


def add_number_badge(slide, x: float, y: float, number: str, color: RGBColor = TEAL, d: float = 0.42):
    sh = slide.shapes.add_shape(MSO_SHAPE.OVAL, Inches(x), Inches(y), Inches(d), Inches(d))
    sh.fill.solid()
    sh.fill.fore_color.rgb = color
    sh.line.fill.background()
    sh.shadow.inherit = False
    tf = sh.text_frame
    tf.clear()
    tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    p = tf.paragraphs[0]
    p.alignment = PP_ALIGN.CENTER
    r = p.add_run()
    r.text = number
    set_font(r, 12, True, WHITE)
    return sh


def add_picture_fit(slide, path: Path, x: float, y: float, w: float, h: float, border: bool = True):
    im = Image.open(path)
    iw, ih = im.size
    scale = min(w / iw, h / ih)
    pw, ph = iw * scale, ih * scale
    px = x + (w - pw) / 2
    py = y + (h - ph) / 2
    pic = slide.shapes.add_picture(str(path), Inches(px), Inches(py), Inches(pw), Inches(ph))
    if border:
        pic.line.color.rgb = BORDER
        pic.line.width = Pt(0.75)
    return pic


def add_header(slide, kicker: str, title: str, page: int, total: int = 11):
    # 顶部细条
    add_rect(slide, 0, 0, W, 0.075, fill=TEAL, line=None, shape=MSO_SHAPE.RECTANGLE)
    add_text(slide, 0.7, 0.28, 10.5, 0.3, kicker, 10.5, True, TEAL)
    add_text(slide, 0.7, 0.56, 11.9, 0.62, title, 25, True, NAVY)
    # 分隔线
    line = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0.7), Inches(1.28), Inches(11.93), Inches(0.012))
    line.fill.solid()
    line.fill.fore_color.rgb = BORDER
    line.line.fill.background()
    line.shadow.inherit = False
    # 页脚
    add_text(slide, 0.7, 7.1, 8.0, 0.22, "数据仓库大项目 · Amazon 电影数据三库数据仓库", 9, False, MUTED)
    add_text(slide, 11.2, 7.1, 1.43, 0.22, f"{page:02d} / {total:02d}", 9, False, MUTED, align=PP_ALIGN.RIGHT)


def add_card(slide, x: float, y: float, w: float, h: float, accent: RGBColor | None = None):
    card = add_rect(slide, x, y, w, h, WHITE, BORDER)
    if accent is not None:
        add_rect(slide, x, y, 0.07, h, fill=accent, line=None, shape=MSO_SHAPE.RECTANGLE)
    return card


def add_caption(slide, x: float, y: float, w: float, text: str):
    add_text(slide, x, y, w, 0.3, text, 9.5, False, MUTED, align=PP_ALIGN.CENTER)


def set_notes(slide, text: str):
    slide.notes_slide.notes_text_frame.text = text


def new_slide(prs: Presentation):
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    slide.background.fill.solid()
    slide.background.fill.fore_color.rgb = BG
    return slide


def style_table(table, rows_data, col_widths, header_fill=NAVY, font_size=12.5):
    table.columns[0].width = Inches(col_widths[0])
    table.columns[1].width = Inches(col_widths[1])
    for r_idx, row in enumerate(rows_data):
        for c_idx, val in enumerate(row):
            cell = table.cell(r_idx, c_idx)
            cell.margin_left = cell.margin_right = Inches(0.12)
            cell.margin_top = cell.margin_bottom = Inches(0.04)
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            cell.fill.solid()
            if r_idx == 0:
                cell.fill.fore_color.rgb = header_fill
            else:
                cell.fill.fore_color.rgb = WHITE if r_idx % 2 == 1 else RGBColor(0xF2, 0xF6, 0xFA)
            tf = cell.text_frame
            tf.clear()
            tf.word_wrap = True
            p = tf.paragraphs[0]
            p.alignment = PP_ALIGN.LEFT
            r = p.add_run()
            r.text = val
            set_font(r, font_size, r_idx == 0, WHITE if r_idx == 0 else TEXT)


def build():
    prs = Presentation()
    prs.slide_width = Inches(W)
    prs.slide_height = Inches(H)
    total = 11

    # ---------------------------------------------------------------- 1 封面
    s = new_slide(prs)
    s.background.fill.fore_color.rgb = NAVY
    # 装饰圆
    c1 = s.shapes.add_shape(MSO_SHAPE.OVAL, Inches(10.1), Inches(-1.35), Inches(4.8), Inches(4.8))
    c1.fill.solid(); c1.fill.fore_color.rgb = NAVY2; c1.line.fill.background(); c1.shadow.inherit = False
    c2 = s.shapes.add_shape(MSO_SHAPE.OVAL, Inches(11.4), Inches(1.0), Inches(2.6), Inches(2.6))
    c2.fill.solid(); c2.fill.fore_color.rgb = RGBColor(0x25, 0x6A, 0x70); c2.line.fill.background(); c2.shadow.inherit = False
    c3 = s.shapes.add_shape(MSO_SHAPE.OVAL, Inches(-0.9), Inches(5.9), Inches(2.6), Inches(2.6))
    c3.fill.solid(); c3.fill.fore_color.rgb = RGBColor(0x1D, 0x40, 0x60); c3.line.fill.background(); c3.shadow.inherit = False

    add_text(s, 0.8, 0.75, 7.0, 0.35, "数据仓库大项目 · 答辩汇报", 14, True, RGBColor(0x7F, 0xD8, 0xCF))
    add_text(s, 0.8, 1.35, 7.8, 1.65, "Amazon 电影数据的\n三库数据仓库", 38, True, WHITE, line_spacing=1.08)
    add_text(s, 0.8, 3.18, 8.2, 0.5, "同一份数据，三种存储：关系型 · Spark 分布式 · 图数据库", 19, False, RGBColor(0xD6, 0xE4, 0xF0))
    add_text(s, 0.8, 3.78, 8.0, 0.4, "从上游 ETL 到多库查询、性能对比、数据质量与血缘", 13.5, False, RGBColor(0x9F, 0xBF, 0xD4))

    members = [
        ("R1", "杜冰焱", "2450319", "总体架构 / 基准与 UI / 报告统稿"),
        ("R2", "黄茂军", "2452776", "PostgreSQL 关系型仓库"),
        ("R3", "董泽福", "2451201", "Spark + Parquet 分布式仓库"),
        ("R4", "李一芃", "2454326", "Neo4j 图数据库仓库"),
    ]
    start_x = 0.8
    card_w = 2.82
    gap = 0.18
    for i, (role, name, sid, duty) in enumerate(members):
        x = start_x + i * (card_w + gap)
        card = add_rect(s, x, 5.02, card_w, 1.52, RGBColor(0x21, 0x45, 0x66), RGBColor(0x3D, 0x6C, 0x8D))
        add_text(s, x + 0.16, 5.14, 0.6, 0.28, role, 11.5, True, RGBColor(0x7F, 0xD8, 0xCF))
        add_text(s, x + card_w - 0.72, 5.14, 0.56, 0.28, "25%", 11.5, True, RGBColor(0xF4, 0xC4, 0x6A), align=PP_ALIGN.RIGHT)
        add_text(s, x + 0.16, 5.42, 1.9, 0.36, name, 18, True, WHITE)
        add_text(s, x + 1.65, 5.47, 1.05, 0.28, sid, 10.5, False, RGBColor(0xB8, 0xCD, 0xE0), align=PP_ALIGN.RIGHT)
        add_text(s, x + 0.16, 5.86, card_w - 0.28, 0.48, duty, 10.5, False, RGBColor(0xD6, 0xE4, 0xF0), line_spacing=1.05)

    add_text(s, 0.8, 7.02, 6.0, 0.25, "2026-12-23 · 全量数据版本 20261202", 9.5, False, RGBColor(0x9F, 0xBF, 0xD4))
    set_notes(
        s,
        "【0:00–0:20】各位老师好，我们是第 X 组。我是 R1 杜冰焱，组员有 R2 黄茂军、R3 董泽福、R4 李一芃，四人分工和贡献比例各 25% 都列在封面上。\n"
        "我们做的题目是 Amazon 电影数据的三库数据仓库：同一份数据分别放进关系型、Spark 分布式和图数据库，比较它们各自适合什么查询。",
    )

    # ---------------------------------------------------------------- 2 ETL
    s = new_slide(prs)
    add_header(s, "01 / 数据与上游 ETL", "从原始评论到三库共用的一份数据", 2, total)

    steps = [
        ("原始数据", "Amazon 电影/TV 评论、商品页面，加上 IMDb 电影资料"),
        ("上游 ETL 处理", "过滤 TV/非电影评价；评论清洗去重；作品与人物实体合并；缺失字段补全"),
        ("交付包 20261202", "只读 SQLite，10 张业务表，所有存储共用同一版本"),
        ("本仓库的工作", "读取交付包，分别装入关系型、分布式、图数据库，并用同一组查询验收"),
    ]
    y0 = 1.58
    for i, (title, desc) in enumerate(steps):
        y = y0 + i * 1.2
        add_card(s, 0.7, y, 6.55, 1.02, accent=TEAL if i != 1 else ORANGE)
        add_number_badge(s, 0.9, y + 0.28, str(i + 1), ORANGE if i == 1 else TEAL)
        add_text(s, 1.5, y + 0.12, 5.5, 0.3, title, 15, True, NAVY)
        add_text(s, 1.5, y + 0.45, 5.55, 0.48, desc, 11.5, False, MUTED, line_spacing=1.05)

    metrics = [
        ("385.7 万行", "10 张业务表 · 交付包"),
        ("191.6 万条", "清洗去重后的评论"),
        ("10.9 万部", "电影作品实体"),
        ("25.3 万个", "商品页面 / 版本"),
    ]
    for i, (num, label) in enumerate(metrics):
        x = 7.55 + (i % 2) * 2.6
        y = 1.58 + (i // 2) * 1.72
        add_card(s, x, y, 2.42, 1.5)
        add_text(s, x + 0.16, y + 0.22, 2.1, 0.55, num, 21, True, NAVY)
        add_text(s, x + 0.16, y + 0.86, 2.1, 0.4, label, 11, False, MUTED)

    add_rect(s, 7.55, 5.12, 5.02, 1.45, TEAL_LIGHT, None)
    add_text(s, 7.75, 5.25, 4.65, 0.3, "统计口径要分清", 13, True, TEAL)
    add_text(
        s,
        7.75,
        5.58,
        4.65,
        0.85,
        "SNAP 原始评论 791 万条是 ETL 输入；本项目统计的是清洗后的 191.6 万条。报告不使用原始数字冒充项目规模。",
        11.5,
        False,
        TEXT,
        line_spacing=1.12,
    )
    set_notes(
        s,
        "【0:20–1:00】先简单交代数据来源。原始数据是 Amazon 电影/TV 评论、商品页面和 IMDb。上游 ETL 由小组作业完成：过滤掉 TV 和非电影评价，清洗去重评论，合并电影和人物实体，补全缺失字段，最后产出只读的 SQLite 交付包。\n"
        "我们这学期主要做的是交付包之后的部分：同一份交付包，装进三种存储。这里提醒一个口径：SNAP 原始评论 791 万条是输入，清洗去重后是 191.6 万条，报告用的是清洗后的口径。",
    )

    # ---------------------------------------------------------------- 3 架构
    s = new_slide(prs)
    add_header(s, "02 / 总体架构", "总体架构：一份数据，三套存储，一套验收", 3, total)
    add_picture_fit(s, FIG / "storage_collaboration.png", 0.7, 1.55, 7.75, 4.95)
    add_caption(s, 0.7, 6.55, 7.75, "三库协同关系：交付包只读，三库独立装载；查询时互不访问")

    arch_cards = [
        ("独立装载", "三库各自建表、导入数据；查询时不互相访问，避免把某一种存储当成另一种的缓存。"),
        ("统一接口", "同一组 26 项查询、同一套输出格式和标准答案；三库均实现并逐行比对结果。"),
        ("两套工具", "runner 负责计时、校验和结果归档；UI 负责把三库查询实时展示出来。"),
    ]
    for i, (title, desc) in enumerate(arch_cards):
        y = 1.62 + i * 1.62
        add_card(s, 8.75, y, 3.88, 1.42, accent=TEAL if i != 1 else GOLD)
        add_text(s, 8.98, y + 0.16, 3.45, 0.3, title, 14.5, True, NAVY)
        add_text(s, 8.98, y + 0.5, 3.45, 0.8, desc, 11, False, MUTED, line_spacing=1.08)

    add_rect(s, 8.75, 6.48, 3.88, 0.42, ORANGE_LIGHT, None)
    add_text(s, 8.92, 6.56, 3.55, 0.25, "结果一致，才进入性能比较", 11.5, True, ORANGE)
    set_notes(
        s,
        "【1:00–1:30】这张图是总体架构。左边是只读交付包，中间三套存储各自独立装载，右边是统一适配器接口。上面是查询、结果和报告。\n"
        "关键点有两个：第一，三库物理上独立，查询时不互相访问；第二，我们共享逻辑表名、查询定义和标准答案，先保证三库结果一致，再比较谁快。",
    )

    # ---------------------------------------------------------------- 4 查询设计
    s = new_slide(prs)
    add_header(s, "03 / 查询设计", "查询设计：课程要求的每类问题都有对应查询", 4, total)

    rows_data = [
        ["课程要求", "对应查询"],
        ["按时间查询统计", "B01 年度作品数、B02 评论/均分、B03–B04 月/季/周几、T01 首次评论"],
        ["按片名/版本统计", "B05 片名检索与版本数、B14 系列溯源"],
        ["按导演/演员统计", "B06、B07、B09、B10、P01、S02 类型内组合、G03 三人组合"],
        ["按电影类型统计", "B08 各类型作品数、B12 类型 + 年代、S03 正面评价"],
        ["按用户评价统计", "B02 评论量与均分、B11 高分作品、R01 评论原文（仅后端）"],
        ["组合查询与溯源", "A01 多条件组合、B12 类型 + 年代、B13 非电影、B14 系列、S01 全景"],
        ["治理与质量", "D01 质量总览、D02 异常年份、D03 网页采集、D04 评论质量"],
    ]
    tbl_shape = s.shapes.add_table(len(rows_data), 2, Inches(0.7), Inches(1.58), Inches(7.95), Inches(5.05))
    style_table(tbl_shape.table, rows_data, [2.25, 5.7], font_size=11.0)

    add_card(s, 8.92, 1.58, 3.72, 2.45, accent=TEAL)
    add_text(s, 9.15, 1.72, 3.3, 0.3, "核心对比集：8 条三库排名", 13.5, True, NAVY)
    chips = ["B01", "B02", "B05", "B06", "B07", "B08", "B09", "B11"]
    for i, q in enumerate(chips):
        cx = 9.15 + (i % 4) * 0.82
        cy = 2.15 + (i // 4) * 0.56
        add_rect(s, cx, cy, 0.7, 0.38, TEAL_LIGHT, None)
        add_text(s, cx, cy + 0.06, 0.7, 0.25, q, 11, True, TEAL, align=PP_ALIGN.CENTER)
    add_text(s, 9.15, 3.36, 3.25, 0.55, "其余 18 项三库全覆盖：覆盖、展示与治理", 11, False, MUTED)

    add_card(s, 8.92, 4.2, 3.72, 2.42, accent=GOLD)
    add_text(s, 9.15, 4.34, 3.3, 0.3, "计时口径", 13.5, True, NAVY)
    add_paragraphs(
        s,
        9.15,
        4.72,
        3.28,
        1.75,
        [
            {"text": "• 当前界面：默认单次；可点“测 5 次”取中位数", "size": 11.0, "space_after": 5},
            {"text": "• 批量测试可设置预热与轮数", "size": 11.0, "space_after": 5},
            {"text": "• 2026-12-23 主口径：旧版 UI 预热 1 + 正式 5", "size": 11.0, "space_after": 5},
            {"text": "• 三库并行执行，答辩按同日实测口径", "size": 11.0, "space_after": 0},
        ],
    )
    set_notes(
        s,
        "【1:30–2:05】课程要求的查询类型，我们都有对应实现：时间、片名、导演、演员、演员和导演关系、类型、用户评价、组合和溯源，共 26 项后端查询，三种存储全部实现。\n"
        "其中 8 条是核心对比集，三库都跑，作为性能排名主口径；其余 18 项用于覆盖、展示和治理，不再按存储优势做单库分配。界面当前展示 25 项，R01 只保留后端接口。\n"
        "计时口径：当前界面默认快速单次，另有“测 5 次”取中位数，批量测试可设预热与轮数；2026-12-23 的全量主口径数据是旧版 UI 按预热 1 次 + 正式 5 次采集的。",
    )

    # ---------------------------------------------------------------- 5 关系型
    s = new_slide(prs)
    add_header(s, "04 / 关系型存储", "关系型：用汇总表和物化视图把重查询变轻", 5, total)
    add_picture_fit(s, FIG / "star_schema.png", 0.7, 1.55, 6.25, 4.95)
    add_caption(s, 0.7, 6.58, 6.25, "关系型星型模型：维表 + 评论事实表 + 桥表")

    rel_cards = [
        ("模型：星型结构", "4 张维表（作品、人物、商品、类型）+ 评论事实表 + 4 张桥表，关系清楚、便于组合查询。", TEAL),
        ("优化：提前算好", "3 张汇总表 + 1 张物化视图 + 索引：年度评论、类型计数、评分汇总、演员合作对。", GOLD),
        ("效果：B09 演员合作", "2,292 ms → 1.3 ms，约 1,706 倍；因为直接读物化视图，不再临时算所有演员对。", ORANGE),
    ]
    for i, (title, desc, accent) in enumerate(rel_cards):
        y = 1.6 + i * 1.64
        add_card(s, 7.25, y, 5.38, 1.44, accent=accent)
        add_text(s, 7.5, y + 0.15, 4.9, 0.3, title, 14, True, NAVY)
        add_text(s, 7.5, y + 0.5, 4.9, 0.82, desc, 11.5, False, TEXT, line_spacing=1.1)

    add_rect(s, 7.25, 6.48, 5.38, 0.42, BLUE_LIGHT, None)
    add_text(s, 7.42, 6.56, 5.05, 0.25, "适合：年度/类型统计、TopN、评分统计、组合查询", 11.5, True, NAVY)
    set_notes(
        s,
        "【2:05–2:40】关系型用的是 PostgreSQL。左边是星型模型：作品、人物、商品、类型四张维表，中间是评论事实表，再加几张桥表。\n"
        "优化主要做两件事：把常用的年度评论、类型计数、评分统计做成汇总表；把演员合作对做成物化视图，也就是提前算好存起来。所以 B09 从 2292 毫秒降到 1.3 毫秒。关系型特别适合聚合、TopN、评分统计和组合查询。",
    )

    # ---------------------------------------------------------------- 6 分布式
    s = new_slide(prs)
    add_header(s, "05 / 分布式存储", "分布式：按时间和分类分区，只读需要的数据", 6, total)

    # 左：分区示意图
    add_card(s, 0.7, 1.58, 6.35, 4.95)
    add_text(s, 0.98, 1.78, 5.8, 0.35, "Spark 3.5.10 + Parquet：把大表拆成小分区", 14.5, True, NAVY)
    add_text(s, 0.98, 2.2, 5.8, 0.3, "review：191.6 万条评论，按「年 + 月」分成 182 个分区", 11.5, False, MUTED)
    for i, label in enumerate(["2020-01", "2020-02", "2020-03", "…", "2021-12"]):
        x = 0.98 + i * 1.16
        fill = TEAL_LIGHT if i not in (2, 4) else RGBColor(0xD9, 0xEE, 0xEA)
        add_rect(s, x, 2.6, 1.02, 0.55, fill, None)
        add_text(s, x, 2.74, 1.02, 0.25, label, 10.5, True, TEAL, align=PP_ALIGN.CENTER)
    add_text(s, 0.98, 3.38, 5.8, 0.3, "查询只读需要的分区，例如只看 2001 年，就不读其他年份", 11.5, False, MUTED)

    add_text(s, 0.98, 3.98, 5.8, 0.3, "product：按商品分类 v8_class 分成 7 个分区", 11.5, False, MUTED)
    for i, label in enumerate(["movie", "series", "non_movie", "…", "other"]):
        x = 0.98 + i * 1.16
        fill = ORANGE_LIGHT if i == 0 else RGBColor(0xEE, 0xF2, 0xF7)
        add_rect(s, x, 4.38, 1.02, 0.55, fill, None)
        add_text(s, x, 4.52, 1.02, 0.25, label, 9.5, True, ORANGE if i == 0 else MUTED, align=PP_ALIGN.CENTER)
    add_rect(s, 0.98, 5.25, 5.75, 0.95, BLUE_LIGHT, None)
    add_text(s, 1.18, 5.38, 5.38, 0.7, "统计电影时只读 movie 分区；按年份过滤时只读对应月份分区。", 12, False, NAVY, line_spacing=1.12)

    dist_cards = [
        ("分区裁剪：少读数据", "B02 单年变体：2,872 ms → 454 ms（−84%）", TEAL),
        ("合并小文件：少调度", "扫描分区大小调大：7,215 ms → 3,174 ms（−56%）", GOLD),
        ("负优化如实保留", "广播 join、分桶 join 在 32 核单机反而变慢，不包装成成功。", ORANGE),
    ]
    for i, (title, desc, accent) in enumerate(dist_cards):
        y = 1.6 + i * 1.64
        add_card(s, 7.4, y, 5.23, 1.44, accent=accent)
        add_text(s, 7.64, y + 0.15, 4.75, 0.3, title, 14, True, NAVY)
        add_text(s, 7.64, y + 0.5, 4.75, 0.8, desc, 11.5, False, TEXT, line_spacing=1.1)

    add_rect(s, 7.4, 6.48, 5.23, 0.42, ORANGE_LIGHT, None)
    add_text(s, 7.57, 6.56, 4.9, 0.25, "适合全量扫描、按时间/类型分组；小数据交互查询不占优", 10.8, True, ORANGE)
    set_notes(
        s,
        "【2:40–3:15】分布式用的是 Spark 加 Parquet 文件。核心思想是分区：评论表按年和月拆成 182 个分区，商品表按分类拆成 7 个分区。查询时只读需要的分区，这叫分区裁剪。\n"
        "优化结果里，B02 单年查询从 2872 毫秒降到 454 毫秒，合并小文件也有明显效果。我们也如实保留了负优化：广播和分桶在单机环境下反而更慢。Spark 适合大数据量全量扫描，不太适合小数据量点查。",
    )

    # ---------------------------------------------------------------- 7 图数据库
    s = new_slide(prs)
    add_header(s, "06 / 图数据库", "图数据库：把关系直接存起来，多跳查询更快", 7, total)
    add_picture_fit(s, FIG / "graph_schema.png", 0.7, 1.55, 6.25, 4.95)
    add_caption(s, 0.7, 6.58, 6.25, "图模型：6 类节点、9 类关系；评论建模为 REVIEWED 边")

    graph_cards = [
        ("模型：节点 + 关系", "6 类节点、9 类关系；评论直接建成 REVIEWED 边，省掉评论节点和额外连接。", TEAL),
        ("优化：索引 + 预计算", "年份、标题、人物建索引；预计算 11.8 万条合作边，排行榜只需读边和排序。", GOLD),
        ("效果：B10 导演—演员", "802 ms → 30 ms，约 26.7 倍；B09 演员合作也从 2,730 ms 降到 252 ms。", ORANGE),
    ]
    for i, (title, desc, accent) in enumerate(graph_cards):
        y = 1.6 + i * 1.64
        add_card(s, 7.25, y, 5.38, 1.44, accent=accent)
        add_text(s, 7.5, y + 0.15, 4.9, 0.3, title, 14, True, NAVY)
        add_text(s, 7.5, y + 0.5, 4.9, 0.82, desc, 11.5, False, TEXT, line_spacing=1.1)

    add_rect(s, 7.25, 6.48, 5.38, 0.42, TEAL_LIGHT, None)
    add_text(s, 7.42, 6.56, 5.05, 0.25, "适合：合作网络、作品全景、类型内演员组合；单表评论聚合不占优", 10.5, True, TEAL)
    set_notes(
        s,
        "【3:15–3:50】图数据库用的是 Neo4j。它把关系直接存成边：作品、人物、商品、类型是节点，评论也建成一条边。这样查“某导演和哪些演员合作”时，顺着边走就行，不需要反复 join。\n"
        "优化主要是索引和预计算合作边。B10 从 802 毫秒降到 30 毫秒。图库适合多跳关系、合作网络和作品全景，但像全量评论求和这种单表聚合，它并不占优。",
    )

    # ---------------------------------------------------------------- 8 性能对比
    s = new_slide(prs)
    add_header(s, "07 / 三库性能对比", "三库性能对比：没有全能选手，各有擅长的查询", 8, total)
    add_picture_fit(s, FIG / "perf_three_engine.png", 0.7, 1.55, 7.55, 4.4)
    add_caption(s, 0.7, 6.0, 7.55, "2026-12-23 同日全量实测：8 条核心查询，旧版 UI 预热 1 次 + 正式 5 次取中位数")

    stats = [
        ("关系型", "4 / 8 领先", "B02、B08、B09、B11\n靠汇总表、物化视图和索引", TEAL),
        ("图库", "4 / 8 领先", "B01、B05、B06、B07\n靠年份、标题、人物索引", GOLD),
        ("Spark", "0 / 8 领先", "8 条均慢于另两库\n启动与调度固定开销较大", ORANGE),
    ]
    for i, (name, big, desc, accent) in enumerate(stats):
        y = 1.6 + i * 1.47
        add_card(s, 8.6, y, 4.03, 1.3, accent=accent)
        add_text(s, 8.84, y + 0.13, 1.4, 0.28, name, 12.5, True, MUTED)
        add_text(s, 10.45, y + 0.11, 1.95, 0.38, big, 17, True, accent, align=PP_ALIGN.RIGHT)
        add_text(s, 8.84, y + 0.55, 3.55, 0.68, desc, 11, False, TEXT, line_spacing=1.08)

    add_rect(s, 0.7, 6.43, 11.93, 0.5, ORANGE_LIGHT, None)
    add_text(
        s,
        0.88,
        6.53,
        11.6,
        0.28,
        "注意：三库在同一次请求内并行执行，存在 CPU/IO 竞争；旧的不同日期 runner 记录仅作历史留档，不覆盖本页结论。",
        10.5,
        False,
        ORANGE,
    )
    set_notes(
        s,
        "【3:50–4:35】这是大家最关心的性能对比。8 条核心查询，在 2026-12-23 同一天、全量数据上，采集口径是预热一次、正式跑五次取中位数；这组数据由旧版 UI 采集并固化。当前界面默认单次快速执行，另有“测 5 次”按钮。\n"
        "结果不是某一个数据库全赢：关系型在 B02、B08、B09、B11 领先，靠的是汇总表和物化视图；图库在 B01、B05、B06、B07 领先，靠的是索引；Spark 这 8 条都慢一些，主要是启动和调度的固定开销。\n"
        "这里也如实说明：三库在同一次 UI 请求里并行跑，会互相抢 CPU 和磁盘，所以结论表述为“这套建模和优化下的同日实测”。",
    )

    # ---------------------------------------------------------------- 9 数据质量
    s = new_slide(prs)
    add_header(s, "08 / 数据质量", "数据质量：先对账，再检查，最后跨库比对", 9, total)

    q_steps = [
        ("装载前校验", "核对交付包大小、哈希、SQLite 完整性和 manifest 行数"),
        ("装载后对账", "每库输出 counts.json，10 张业务表行数与 manifest 完全一致"),
        ("结构检查", "主键唯一、外键完整、空值率、值域；图库再加图专项检查"),
        ("跨库结果比对", "8 条核心查询三库结果逐行一致，再进入性能比较"),
    ]
    for i, (title, desc) in enumerate(q_steps):
        y = 1.58 + i * 1.18
        add_card(s, 0.7, y, 6.15, 1.0, accent=TEAL)
        add_number_badge(s, 0.9, y + 0.28, str(i + 1))
        add_text(s, 1.5, y + 0.12, 5.0, 0.28, title, 14, True, NAVY)
        add_text(s, 1.5, y + 0.44, 5.1, 0.45, desc, 11.3, False, MUTED, line_spacing=1.05)

    q_results = [
        ("关系型", "120 项检查：119 通过，1 项失败", "失败项是 8 行源数据异常：helpful_yes > helpful_total，保留源值并如实记录。", TEAL),
        ("分布式", "35 项通过 + 6 项信息项，0 失败", "覆盖行数、主键、外键、值域、分区覆盖；空值率作为信息项披露。", GOLD),
        ("图数据库", "24 项统一检查 + 11 项图专项，全部通过", "覆盖节点/关系数、端点、孤立节点、缺失标题、无评论作品、合作边重复等。", ORANGE),
    ]
    for i, (name, headline, desc, accent) in enumerate(q_results):
        y = 1.58 + i * 1.47
        add_card(s, 7.15, y, 5.48, 1.3, accent=accent)
        add_text(s, 7.4, y + 0.13, 1.6, 0.28, name, 12.5, True, MUTED)
        add_text(s, 8.55, y + 0.12, 3.9, 0.3, headline, 12.3, True, NAVY)
        add_text(s, 7.4, y + 0.53, 4.95, 0.65, desc, 10.7, False, TEXT, line_spacing=1.06)

    add_rect(s, 7.15, 6.1, 5.48, 0.78, ORANGE_LIGHT, None)
    add_text(
        s,
        7.33,
        6.2,
        5.15,
        0.6,
        "会影响质量的情况：年份缺失 61.78%、IMDb 匹配不全、人物身份与实体合并置信度低——报告中明确披露，不用“全量”掩盖缺失。",
        10.3,
        False,
        ORANGE,
        line_spacing=1.06,
    )
    set_notes(
        s,
        "【4:35–5:15】数据质量我们分四步：装载前校验交付包；装载后对账，10 张表行数必须和 manifest 一致；然后做结构检查；最后做跨库结果比对。\n"
        "结果方面：关系型 120 项检查 119 项通过，唯一失败是源数据里有 8 行“有用票数大于总票数”，不是我们装载错了；分布式 35 项通过；图库 24 项统一检查加 11 项图专项全部通过。\n"
        "我们也明确说明影响质量的因素，比如 61.78% 的作品缺年份、IMDb 匹配不全，这些在报告里都披露了。",
    )

    # ---------------------------------------------------------------- 10 血缘
    s = new_slide(prs)
    add_header(s, "09 / 数据血缘", "数据血缘：每个数字都能追到源头", 10, total)

    chain = ["交付包", "派生导出", "三库表", "查询", "结果 / 图表", "报告"]
    x0 = 0.7
    cw = 1.86
    gap = 0.16
    for i, label in enumerate(chain):
        x = x0 + i * (cw + gap)
        sh = s.shapes.add_shape(MSO_SHAPE.CHEVRON, Inches(x), Inches(1.65), Inches(cw), Inches(0.9))
        sh.fill.solid()
        sh.fill.fore_color.rgb = NAVY if i not in (0, 5) else TEAL
        sh.line.fill.background()
        sh.shadow.inherit = False
        tf = sh.text_frame
        tf.clear()
        tf.margin_left = tf.margin_right = 0
        tf.vertical_anchor = MSO_ANCHOR.MIDDLE
        p = tf.paragraphs[0]
        p.alignment = PP_ALIGN.CENTER
        r = p.add_run()
        r.text = label
        set_font(r, 12, True, WHITE)

    use_cases = [
        ("结果溯源", "看到数字能追到表、字段和版本"),
        ("影响分析", "改口径前知道要重跑哪些查询"),
        ("问题定位", "发现异常能追到具体 ASIN/分类"),
        ("版本管理", "数据版本、查询、结果一一对应"),
    ]
    for i, (title, desc) in enumerate(use_cases):
        x = 0.7 + (i % 2) * 3.3
        y = 2.95 + (i // 2) * 1.3
        add_card(s, x, y, 3.08, 1.1, accent=TEAL if i % 2 == 0 else GOLD)
        add_text(s, x + 0.2, y + 0.14, 2.7, 0.28, title, 13, True, NAVY)
        add_text(s, x + 0.2, y + 0.46, 2.72, 0.52, desc, 10.8, False, MUTED, line_spacing=1.06)

    add_card(s, 7.4, 2.95, 5.23, 2.42, accent=ORANGE)
    add_text(s, 7.64, 3.1, 4.75, 0.3, "示例：B14 哈利波特系列溯源", 13.5, True, NAVY)
    nums = [("48", "个作品"), ("95", "个商品版本"), ("1,202", "条评论")]
    for i, (num, label) in enumerate(nums):
        x = 7.64 + i * 1.58
        add_text(s, x, 3.52, 1.45, 0.45, num, 22, True, ORANGE)
        add_text(s, x, 3.98, 1.45, 0.25, label, 10, False, MUTED)
    add_text(
        s,
        7.64,
        4.4,
        4.72,
        0.85,
        "从输出列一路追到 entity → entity_product → review，再追到交付包版本和 golden，答辩时能回答“这个数字怎么来的”。",
        11.2,
        False,
        TEXT,
        line_spacing=1.1,
    )

    add_rect(s, 0.7, 6.05, 11.93, 0.75, BLUE_LIGHT, None)
    add_text(
        s,
        0.9,
        6.15,
        11.55,
        0.55,
        "现有材料：关系型 B14、分布式 B02、图库 B05 血缘示例齐全；三库质量规则与问题台账已补齐。",
        11,
        False,
        NAVY,
        line_spacing=1.08,
    )
    set_notes(
        s,
        "【5:15–5:50】血缘回答的是“这个数字从哪来”。我们的链路是：交付包、派生导出、三库表、查询、结果图表，最后到报告。\n"
        "它有几个用途：结果溯源、影响分析、问题定位和版本管理。比如 B14 哈利波特系列，48 个作品、95 个版本、1202 条评论，可以一路追到 entity、entity_product、review 三张表，再追到交付包版本和标准答案。\n"
        "目前关系型 B14、分布式 B02 和图库 B05 都有血缘示例，三库的质量规则和问题台账也已补齐。",
    )

    # ---------------------------------------------------------------- 11 演示与总结
    s = new_slide(prs)
    add_header(s, "10 / 演示与总结", "系统演示与总结", 11, total)

    add_card(s, 0.7, 1.58, 6.25, 4.98, accent=TEAL)
    add_text(s, 0.95, 1.75, 5.6, 0.3, "现场演示：30 秒看清三库差异", 15, True, NAVY)
    demo_steps = [
        "① 在 UI 选择查询，例如 B09 演员合作",
        "② 三库并行执行：默认单次，可点“测 5 次”取中位数",
        "③ 页面同时显示耗时数值、条形图和三库结果对比",
    ]
    for i, step in enumerate(demo_steps):
        add_text(s, 0.98, 2.22 + i * 0.55, 5.65, 0.4, step, 12, False, TEXT)

    # 模拟条形图
    add_text(s, 0.98, 3.95, 5.5, 0.28, "界面效果示意（B09 实测中位数，单位 ms）", 11, True, MUTED)
    bars = [("关系型", 4.539, 0.45, TEAL), ("图库", 519.413, 3.45, GOLD), ("Spark", 2590.803, 4.0, ORANGE)]
    for i, (name, val, width, color) in enumerate(bars):
        y = 4.35 + i * 0.55
        add_text(s, 0.98, y, 0.85, 0.28, name, 11, True, TEXT)
        add_rect(s, 1.8, y + 0.03, width, 0.28, color, None)
        add_text(s, 1.85 + width, y, 1.15, 0.28, f"{val:,.1f}", 10.5, True, MUTED)
    add_text(s, 0.98, 6.05, 5.6, 0.3, "演示时可切换 B01–B14、S01–S03 与扩展查询（页面共 25 项）。", 10.8, False, MUTED)

    summary = [
        ("同一份数据", "ETL 交付包只读；三库行数与源包一致", TEAL),
        ("同一组问题", "课程要求的查询类型都有对应实现", GOLD),
        ("同一套验收", "质量检查 + 跨库结果比对 + 血缘追溯", ORANGE),
    ]
    for i, (title, desc, accent) in enumerate(summary):
        y = 1.6 + i * 1.35
        add_card(s, 7.25, y, 5.38, 1.18, accent=accent)
        add_text(s, 7.5, y + 0.16, 4.85, 0.3, title, 14, True, NAVY)
        add_text(s, 7.5, y + 0.5, 4.85, 0.52, desc, 11.2, False, MUTED)

    add_rect(s, 7.25, 5.8, 5.38, 1.05, NAVY, None)
    add_text(s, 7.55, 5.93, 4.8, 0.3, "不足与后续", 12.5, True, RGBColor(0x7F, 0xD8, 0xCF))
    add_text(s, 7.55, 6.24, 4.8, 0.5, "扩展更多数据版本与集群部署。", 11, False, RGBColor(0xD6, 0xE4, 0xF0))
    add_text(s, 7.25, 6.95, 5.38, 0.4, "谢谢！请老师批评指正", 17, True, NAVY, align=PP_ALIGN.CENTER)
    set_notes(
        s,
        "【5:50–7:00】最后是演示和总结。如果现场演示：在界面选一条查询，三库会并行执行；当前默认单次快速返回，也可以点“测 5 次”取中位数，页面会同时给出耗时数字和条形图，下面还能对比三库返回结果。这里用 B09 的历史实测中位数举例：关系型 4.5 毫秒，图库 519 毫秒，Spark 2591 毫秒。\n"
        "总结三句话：第一，我们用的是同一份数据；第二，课程要求的查询类型都有对应实现；第三，用质量检查、跨库比对和血缘保证结果可信。\n"
        "不足主要是更大规模部署和扩展更多数据版本，后续可以继续补。我们的汇报到这里，谢谢老师，请批评指正。",
    )

    OUT.parent.mkdir(parents=True, exist_ok=True)
    prs.save(OUT)
    print(f"saved {OUT} ({len(prs.slides)} slides)")


if __name__ == "__main__":
    build()
