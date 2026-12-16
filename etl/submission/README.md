# 数据存储与管理 ETL 脚本（最终提交）

本包对应课程终期提交内容的第一部分“ETL脚本”，只包含前期数据处理阶段实际使用的脚本、SQL、配置模板与运行说明。数据交付包、标注证据、报告与答辩材料另行提交。

## 包内结构

| 目录 | 内容 |
| --- | --- |
| task1_review_extract | 评论流式抽取：PDI 转换、UDJC 解析器、可恢复抽取工具、PostgreSQL 建库与检查 SQL |
| task2_page_collection | 产品页面采集：Scrapy 实现、队列与证据模型 SQL、Windows 部署模板与测试 |
| task3_data_integration | 页面字段解析、IMDb 补全、电影与人物实体合并、评论清洗、v8 分类/实体/关系库 |
| collector_docker | 服务器容器采集器：Dockerfile、compose、任务分配与结果拉取工具 |

## 不在本包内

- 原始数据与结果库：movies.txt.gz、PostgreSQL 数据目录、各 `output/*.sqlite`。
- 冻结演示样本 `task3_data_integration/samples`（随数据交付包提供，不属脚本）；Task3 启动入口第 7、8 项演示需要该目录。
- 标注证据、抽样清单与人工标签（属报告证据材料）。
- 虚拟环境、浏览器会话、页面快照、运行日志、数据库文件。
- 报告、存储设计说明、查询与基准界面、答辩 PPT（属其余提交部分）。

## 环境

Python 3.12、PostgreSQL、Java 17 与 Pentaho PDI；服务器采集器使用 Docker，环境由 `collector_docker/Dockerfile` 定义。

依赖清单：`task2_page_collection/scrapy/requirements.txt`、`requirements-captcha.txt`、`requirements.windows-candidate.lock.txt`、`task3_data_integration/requirements-merge.lock.txt`、`task3_data_integration/imdb_enrichment/requirements-matching.lock.txt`。

数据库连接使用 `task2_page_collection/scrapy/.env.example` 模板；实际 `.env` 不随包分发。

## 运行前必须修改的占位符

1. 数据库口令：原口令已替换。SQL 中为 `CHANGE_ME`；PowerShell 中改为读取环境变量 `HW1_DB_PASSWORD`，运行前先设置该变量。
2. 绝对路径：包内原工作区绝对路径已替换为 `D:/your-path/hw1`，PostgreSQL 安装目录替换为 `D:/your-path/PostgreSQL_HW1`。PDI 作业的参数默认值同样是占位路径，运行前在 Spoon 中改为实际目录，或直接覆盖参数。

## 入口

- `task1_review_extract/启动入口/启动.cmd`：评论抽取与数量核对。
- `task2_page_collection/启动入口/启动.cmd`：服务器采集结果管理与本机采集。
- `task3_data_integration/启动入口/启动.cmd`：补全恢复、最终合并、评论清洗、监控，第 9/10 项重建 v8 分类与实体、关系库。
- `collector_docker`：见 `README.md` 与 `SSH_AND_PULL.md`。

## 目录名说明

工作区中 Task2 同时存在 `task2`（实际目录）与 `task2_page_collection`（联接）。本包统一使用 `task2_page_collection`，包内相对引用已同步改写；其他任务中对 Task2 目录的引用也已改为该名称。

## 复现顺序

1. 建库并抽取评论（Task1）。
2. 采集页面并入库（Task2 / collector_docker）。
3. 页面解析、IMDb 补全、实体合并、评论清洗（Task3 菜单 1–3）。
4. v8 分类与电影实体（菜单 9），再重建关系库（菜单 10）。

各阶段参数与检查点见对应运行说明。结果库不随脚本分发，位置与重建方式见 `task3_data_integration/交付数据清单与状态.md`。

长时间作业由使用者双击入口启动并保持作业窗口打开；恢复以数据库已提交检查点为准，不删除数据库、WAL/SHM 或已提交结果。
