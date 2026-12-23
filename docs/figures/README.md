# 提交文档插图

提交文档中的图统一放在本目录，正文只引用 PNG。图源使用 PlantUML（`*.puml`）或等价外部工具，PNG 与源文件一起提交，便于后续从 Markdown 迁移到 PDF 时保持清晰度和可维护性。

## 1. 文件清单

| PNG | 源文件 | 使用位置 | 状态 |
| --- | --- | --- | --- |
| `er_conceptual.png` | 暂无（旧版外部绘图导出） | 《数据存储设计说明》§2.1 | **待改进**：补 PlantUML/Graphviz 源文件 |
| `storage_collaboration.png` | `storage_collaboration.puml` | 《数据存储设计说明》§1.1 | 已完成 |
| `star_schema.png` | `star_schema.puml` | 《数据存储设计说明》§2.2 | 已完成 |
| `graph_schema.png` | `graph_schema.puml` | 《数据存储设计说明》§5.1 | 已完成 |
| `etl_dataflow.png` | `etl_dataflow.puml` | `etl/项目报告.md` §3 | 已完成 |
| `perf_three_engine.png` | `perf_three_engine.svg`（`scripts/make_report_charts.py`） | 《项目报告》§1.4 / 《性能对比》§3.1 | 已完成 |
| `optimization_before_after.png` | `optimization_before_after.svg`（同上） | 《项目报告》§1.4 | 已完成 |
| `b02_review_trend.png` | `b02_review_trend.svg`（同上） | 《项目报告》§1.4 | 已完成 |
| `b08_genre_distribution.png` | `b08_genre_distribution.svg`（同上） | 《项目报告》§1.4 | 已完成 |
| `b09_collaboration_top10.png` | `b09_collaboration_top10.svg`（同上） | 《项目报告》§1.4 | 已完成 |

旧的 `docs/04_存储设计/关系型_ER图.svg` 仅作为矢量备份保留，正文不再引用。

## 2. 重新生成

PlantUML 需要 Java 21。仓库不提交 `plantuml.jar`，从 [PlantUML Releases](https://github.com/plantuml/plantuml/releases) 下载后执行：

```powershell
java "-Dfile.encoding=UTF-8" -jar plantuml.jar -tpng -charset UTF-8 docs/figures/storage_collaboration.puml docs/figures/star_schema.puml docs/figures/graph_schema.puml docs/figures/etl_dataflow.puml
```

PNG 输出到源文件同目录。`storage_collaboration.puml`、`star_schema.puml`、`graph_schema.puml` 和 `etl_dataflow.puml` 已固定：

- `skinparam backgroundColor #FFFFFF`：白底，适合打印和 PDF。
- `skinparam defaultFontName "Microsoft YaHei"`：中文字体。
- `skinparam dpi 180`：正文放大后仍清晰。
- `skinparam shadowing false`：避免 PDF 中阴影发灰。

统计图（三库耗时、优化前后、B02/B08/B09）由脚本一次生成 SVG + PNG，数据固化在 `docs/figures/chart_data_20261223.json`：

```powershell
.\.venv\Scripts\python.exe scripts/make_report_charts.py
```

脚本用本机 Edge/Chrome 无头模式把 SVG 渲染为 PNG，不依赖 Python 绘图库；数据版本或 runner 重跑后改 `chart_data_20261223.json` 再执行即可。

## 3. 作图要求

1. 提交版正文不直接写 Mermaid 代码块；图必须是 PNG，源文件放本目录。
2. 每张图同时提交 PNG 和可编辑源文件，文件名一一对应。
3. 中文标签必须实际渲染检查，不能出现方框或截断。
4. 图宽建议不小于 1,600 px，白底，字体与正文一致（微软雅黑或思源黑体）。
5. 概念 ER 图若继续使用陈氏记法（菱形联系、双椭圆多值属性），建议用 Graphviz DOT 或绘图工具导出；若改用 PlantUML 的 IE/鸦爪记法，需要同步修改 §2.1 的文字说明，并由 R2 复核。

## 4. 待改进

`er_conceptual.png` 目前是旧版导出的 PNG，源文件未入库。它不阻塞 PDF 导出，但不满足“图源可维护”的要求。R2 需要在以下两种方案中选一种：

- **保留陈氏记法**：用 Graphviz DOT 重画，提交 `er_conceptual.dot` 和 PNG；文字说明不变。
- **改用 PlantUML**：用 `entity` + 关系线画 IE 记法，提交 `er_conceptual.puml` 和 PNG；§2.1 的“菱形/双椭圆”说明同步改写。

在完成前，正文保留现有 PNG，并标注为待改进，不把旧图说成 PlantUML 生成。
