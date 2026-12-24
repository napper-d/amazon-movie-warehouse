# 查询工作台

电影数据仓库项目的查询页。界面通过本地桥接 `ui/server.py` 调用真实引擎适配器，
结果与耗时来自本机 PostgreSQL / Neo4j / Spark，不再使用静态演示数据。

## 启动

需要两个进程：

```bash
# 1) 桥接服务（仓库根目录，监听 127.0.0.1:8787）
python ui/server.py

# 2) 前端开发服务器（http://localhost:5173）
cd ui
npm install
npm run dev
```

`vite.config.ts` 已把 `/api` 代理到 `http://127.0.0.1:8787`，前端只请求同源 `/api/*`。

构建与检查：

```bash
npm run build
npm run lint
```

## 桥接接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/health` | 各引擎连通性、适配器进程状态、数据版本 |
| GET | `/api/catalog` | 查询目录（含每条查询支持的引擎） |
| POST | `/api/run` | `{query_id, params, engines?}`，返回每个引擎的 `rows`、`engine_ms`、错误原因 |

每个引擎对应一个常驻适配器子进程（JSON Lines 协议），崩溃或超时会自动重启。
某条查询不在引擎的契约范围内时返回 `unsupported`，引擎未部署时返回 `not_connected`。

## 环境变量

见仓库根目录 `.env.example`：

- `RELATIONAL_DSN`：PostgreSQL 连接串（默认库 `movie_dw`）
- `RELATIONAL_SCHEMA`：全量 schema，默认 `relational_full`；使用契约表名时设为 `public`
- `RELATIONAL_SCOPE`：`sample` 或 `full`；默认 `sample`
- `NEO4J_URI` / `NEO4J_USER` / `NEO4J_PASSWORD`：Neo4j 连接（默认端口 7687）
- `DISTRIBUTED_ADAPTER_CMD`：分布式适配器命令；不设置时界面显示“未连接”
- `UI_BRIDGE_PORT`：桥接端口，默认 8787
- `DATASET_VERSION`：顶栏展示的数据版本

分布式适配器跑在容器里时，示例（容器需常驻，见 `docs/10_本地运行环境.md`）：

```bash
DISTRIBUTED_ADAPTER_CMD=docker exec -i -w /repo movie-spark-local python3 warehouse/distributed/adapter.py --serve
```

三个引擎互不依赖，桥接会并行执行；界面等待时间取决于最慢的引擎。

## 页面内容

- 左侧查询目录：B01–B14、S01–S03 与扩展查询，页面共 25 项（`R01` 仅保留后端接口）；支持按 ID、名称、类别搜索
- 查询头部：当前查询、类别、最快引擎与结果行数
- 参数区：数字、文本、下拉、开关四类控件，默认值取自查询契约（`bench/catalog/queries.yaml` 与 `extensions.yaml`）
- 三库耗时：三张卡片与条形图，位于结果表上方；未连接的引擎显示状态而不是假耗时
- 每次点击“运行查询”快速执行 1 轮；点击“测 5 次”连续执行 5 轮取中位数，界面按轮次实时刷新；右上角“批量性能测试”可设置预热与轮数
- 每个查询首次打开时自动运行一次并缓存；之后切回同一查询直接复用缓存，只有再次点击“运行查询”才重新执行
- 结果表：按查询定义渲染列、数字格式与空值；片名等长文本按列的实际可用宽度截断，悬停查看完整内容
- B14 主表用固定列宽：数字列宽度写死，片名列吃掉剩余宽度，窗口变宽时片名自动变宽；片名最多显示两行再省略
- B14 按实体一行展示，点行首箭头展开该实体的商品版本明细
- 查询定义：展示参考 SQL / Cypher，支持展开与复制
- 最近运行：当前会话的真实运行记录，可点击查询 ID 跳转

## 口径说明

界面默认提供**快速单次执行**，适合日常查看结果；点击“测 5 次”后连续执行 5 轮并展示中位数（`engine_ms`），批量性能测试可配置预热与轮数。它和 `bench/runner.py` 的“预热 + 多次取中位数”口径不同，正式性能数字仍以 `bench/runner.py` 落盘的 CSV/JSON 或已固化的性能数据文件为准，两者不要混用。2026-12-23 的全量性能数据采集于旧版界面（预热 1 次 + 正式 5 次中位数），保留为历史主口径，答辩时按当前界面行为说明。
B14 一行一个命中实体，`products` 聚合该实体的商品版本，展开卡片用于核对版本合并。

## 目录

```text
ui/
├─ server.py              # 本地实时桥接
├─ src/
│  ├─ components/
│  │  ├─ Sidebar.tsx
│  │  ├─ ParamForm.tsx
│  │  ├─ TimingPanel.tsx
│  │  ├─ ResultTable.tsx
│  │  ├─ Benchmark.tsx     # 批量性能测试
│  │  └─ Insights.tsx      # 图表与结果洞察
│  ├─ data/queries.ts     # 查询定义（参数、列、SQL）
│  ├─ data/series.ts      # B14 商品版本明细解析（展开卡片）
│  ├─ analysis.ts         # 结果比对与耗时统计
│  ├─ types.ts
│  ├─ App.tsx
│  ├─ App.css
│  ├─ workbench.css
│  └─ index.css
├─ index.html
├─ vite.config.ts
└─ package.json
```

## 扩展工作台

主契约保留 B01–B14、S01–S03 的参考答案。工作台通过 `catalog_by_id` 同时加载同目录的 `extensions.yaml`，后端目录共 26 项。扩展查询没有 SQLite golden。三个适配器使用各自的查询文件，`GET /api/templates/{查询编号}` 可查看模板，包括运行时可能选用的优化版本。变更模板或契约后重启桥接服务。

| 入口 | 数据和限制 |
| --- | --- |
| D01、D02 | 质量概览和未来年份商品明细。不会改写仓内数据。年份冲突表示成员年份不一致。 |
| B13、B14 | 交付商品分类和作品合并结果。非电影仅计 non_movie。片名命中后按电影类型与 IMDb 编号统计候选影片，按年份定位最早匹配，页面状态为 valid_product 的 ASIN 去重统计有效页。不能推断历史请求次数。 |
| D03、D04 | 网页采集状态和评论质量。D04 默认不读正文和用户标识，深度检查会额外扫描这两列。 |
| A01 | 有年份和评论的实体，主创使用完整姓名，四星及以上计好评。 |
| T01 | 跨版本最早评论日，星期一为 1，时段无记录时省略。 |
| G03 | 三人共同出演的 IMDb 题材作品，按评论量排序。 |
| P01 | 按人物 ID 查询作品，保留同名人物区别。 |


网页目录与批量测试共 25 项；后端查询目录 26 项，`R01` 已从界面移除、仅保留后端接口。批量性能测试在工作台右上角，业务查询在侧边栏。类型字典和清洗元数据只读获取自 `MOVIE_DATA_DB`。点击查询第一次执行一轮，切回会复用当前会话结果。快速查询可刷新，“测 5 次”按引擎取中位数。批量测试使用默认参数，可设置预热轮数，按查询顺序请求，每轮三库并行。并发测试存在资源竞争，耗时不等同于独立运行。停止等待不会强制杀死数据库当前任务。结果导出包含所有筛选行，Excel XML 为 SpreadsheetML。

在仓库根目录运行 `python scripts/check_workbench.py` 检查本机 8787 服务，也可追加查询编号。按顺序对比每一行，解析 JSON 后比较数组与对象，数值绝对误差上限 0.000001。此检查使用查询契约默认值，界面的截止年份则默认为浏览器当前年份。
