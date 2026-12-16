# 上游 ETL（上一阶段提交快照）

本目录是课程上一阶段（`hw1` 工作区）实际运行的数据采集与预处理脚本，2026-12-09 打包冻结，用于说明最终项目的数据从哪来、经过哪些加工。

它**不参与**本仓库的建库与查询：`warehouse/`、`bench/`、`ui/` 读取的是 `data/` 下的交付数据包（10 张业务表）。本目录回答的是“这些表是怎么产生的”。

## 目录

| 路径 | 内容 |
| --- | --- |
| `submission/task1_review_extract` | 评论流式抽取：PDI 转换、UDJC 解析器、可恢复抽取工具、PostgreSQL 建库与检查 SQL |
| `submission/task2_page_collection` | 商品页采集：Scrapy 实现、队列与证据模型 SQL、Windows 部署模板与测试 |
| `submission/task3_data_integration` | 页面字段解析、IMDb 补全、电影与人物合并、评论清洗、v8 分类/实体/关系库 |
| `submission/collector_docker` | 服务器容器采集器：Dockerfile、compose、任务分配与结果拉取工具 |
| `submission/MANIFEST.json` | 打包时 359 个文件的哈希清单 |
| `项目报告.md` | 该阶段的项目报告，已按 v8 交付口径（2026-12-02 数据包）更新全文 |

## 与最终交付的关系

```text
movies.txt.gz + 商品页面快照 + IMDb 冻结表
        │
        ├─ task1  评论抽取 ──────────────┐
        ├─ task2  页面采集与归档 ────────┤
        └─ task3  字段解析 / IMDb 补全 / 实体合并 / 评论清洗
                                         │
                          v8 分类、v8 实体、关系库（task3 菜单 9、10）
                                         │
                              交付数据包（10 张业务表）
                                         │
                    warehouse/ 三库装载 ── bench/ 查询 ── ui/ 展示
```

`task3_data_integration` 的 v8 产物（`products_v8.sqlite`、`movie_entities.sqlite`、`movie_graph.sqlite`）就是交付数据包的三个直接来源。

## 运行前提

- Python 3.12、Java 17、Pentaho PDI、PostgreSQL。
- 依赖清单见 `submission/task2_page_collection/scrapy/requirements*.txt`、`submission/task3_data_integration/requirements-merge.lock.txt`、`submission/task3_data_integration/imdb_enrichment/requirements-matching.lock.txt`。
- 数据库连接用 `submission/task2_page_collection/scrapy/.env.example` 模板，实际 `.env` 不随包提供。
- 入口为各 Task 的 `启动入口/启动.cmd`；Task3 的第 9、10 项分别重建 v8 分类与实体、关系库。

## 版本相关字段的位置

交付数据包只导出了 `media_format`；页面上抽到的其余版本字段停留在 staging 层（PostgreSQL `stage3.field_value`），未进入交付包。需要处理版本口径时从这几处入手：

| 字段 | 抽取位置 |
| --- | --- |
| `media_format`、`video_format_features` | `submission/task3_data_integration/tools/offline_extract.py`（detailBullets: Media Format） |
| `languages`、`subtitles`、`number_of_discs` | 同上（Language / Subtitles / Number of discs） |
| `region_code` | `submission/task3_data_integration/tools/staging.py`（Region code） |
| `edition_statement` | 同上（Edition / Version） |
| `cut_version` | 同上（#productTitle 中的 cut 标记） |
| 字段清单与缺字段判定 | `submission/task3_data_integration/tools/product_row.py` |

导出脚本是 `submission/task3_data_integration/tools/export_share_package.py`，它决定哪些字段进入交付包。

## 已知问题

1. **PDI 安装路径**统一写为 `D:\download\pdi-ce-11.0.0.0-SNAPSHOT\data-integration`，需按本机安装位置修改。
2. **数据与产物不在本目录**：交付包、页面快照、`output/*.sqlite`、`samples/` 均不随仓库分发。Task3 菜单第 7、8 项演示需要 `samples/`，缺该目录时跳过。
3. **`MANIFEST.json` 对应入库后的版本**：打包后有 7 个文件被修正（见下），哈希已同步，可直接用于校验。

## 入库后的修正（2026-12-16）

打包时替换了大部分本机路径，但漏了 7 处；入库时一并修正，`MANIFEST.json` 已重算。

| 文件 | 修正内容 |
| --- | --- |
| `task1_review_extract/transformation/t1_parse_reviews_resumable.ktr` | 默认 `RAW_FILE` 路径 → `D:/your-path/hw1/movies.txt.gz` |
| `task1_review_extract/transformation/t1_parse_reviews_sample.ktr` | 同上 |
| `task1_review_extract/udjc/ParseAmazonReviews.udjc` | 默认输入路径 → `D:/your-path/hw1/movies.txt.gz` |
| `task1_review_extract/udjc/ParseAmazonReviewsResume.udjc` | 同上 |
| `task1_review_extract/Task1_Pentaho_初步操作指引.md` | 示例路径 → `D:/your-path/hw1/movies.txt.gz` |
| `collector_docker/SSH_AND_PULL.md` | `C:\Users\duby0\...` → `C:\Users\<用户名>\...` |
| `task1_review_extract/PostgreSQL_配置说明.md` | 同上 |

修改只涉及路径占位，未改动任何逻辑。运行前仍需按本机实际目录覆盖 `RAW_FILE`。
