# 独立 Docker 文件采集器

Task 2 的最终服务器采集实现。单个容器持有一个 Chromium 会话，按任务清单顺序处理 ASIN，每 200 次尝试封包；失败、暂停或结束时保留尾包。容器不连接数据库，本机负责校验归档、入库和核验。商品页成功、404、地区限制及网络失败分别记账，不以封包数冒充成功页数。

采集成功按取得有效商品页判定。正常商品跳转或默认变体切换后，页面主ASIN与请求ASIN不同，仍记为success；redirect_info分别保留请求ASIN、页面ASIN、最终URL及其编号、canonical URL。该记录用于来源追溯，不自动将两个商品合并为同一实体。登录、验证、地区限制、错误页、页面不完整和缺少可信主商品结构的响应仍按对应状态处理。

地区限制结果及入库队列均使用`service_region_unavailable`。历史结果包保留原内容，导入时按当前状态名称映射；登录、验证码或访问拦截保留`restricted_access`原因并进入`manual_review`，不作为地区限制。已有数据库先按Task2说明执行`migrate_service_region_status.sql`。

## 文件职责

- `collector/`：浏览器及页面分类、持久记录、续跑、打包和确认回收。
- `Dockerfile`、`compose.yaml`、`config/collector.json`：运行环境及参数。
- `tools/send_assignment.py`：在本机库预留任务、生成清单并上传。
- `tools/pull_results.py`、`pull_pipeline.py`：下载、归档、服务器确认和入库组织。
- `tools/import_results.py`、`verify_db_import.py`：按包事务入库、台账恢复和结果核对。
- `tools/bundle_validation.py`、`validation_records.py`、`import_audit_cache.py`：文件校验和签名缓存。
- `sql/`：本机数据库扩展；`tests/`：Docker 构建和模块检查所需测试。
- `core_provenance.json`：复用浏览器核心模块的来源记录。

## 使用入口

补采仍使用同一套容器与结果接收流程。分配工具的`--allow-retries`允许将当前为pending、已有尝试记录的商品预留为新任务；历史尝试、证据和尝试次数保留。`--export-only`只在本机预留并导出清单，服务器开机后使用同一assignment-id上传。`--reuse-stopped-local-selection`允许接手已结束且清理完成的本机清单中的待采条目。结果导入按数据库任务归属、预留时的历史检查点和包内记录指纹核对，重复导入不重复追加。

先在 Task1/Task2 数据库中准备队列、配置 `../task2_page_collection/scrapy/.env`，再用 `send-assignment.ps1` 向自己的服务器部署独立任务。容器任务目录需要 `input/asins.txt`，可由分配工具生成；提交包不包含个人服务器清单或凭据。

```powershell
docker compose build
docker compose run --rm collector check --config /app/config/collector.json
docker compose up -d collector
```

第一条构建环境；第二条校验已准备的任务配置，不访问商品页；第三条开始实际采集。网络来源可能返回限制页，脚本会留证并按已有策略冷却或停止，不能保证每条任务都取得有效商品页。

本机入口：

- Task2 的 `启动入口/启动.cmd` 菜单 1：查询服务器状态，自动识别已上传的任务及其连接配置。
- 同一菜单的选项 2：选择单项任务，下载、归档及入库；选项 3：顺序处理全部任务。

详细参数和状态说明见 [SSH_AND_PULL.md](SSH_AND_PULL.md)，项目及提交说明见 [task2_page_collection/README.md](../task2_page_collection/README.md)。

本次已完成任务的原始 tar 已清理，页面保存在数据库实际引用的 `task2_page_collection/pages/remote`。任务目录中的 `CACHE_PRUNED.json` 和独立完成记录用于防止误拉取，不要删除归档来释放空间。
