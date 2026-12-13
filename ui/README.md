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

- `RELATIONAL_DSN`：PostgreSQL 连接串（默认 DataTrust 的 `movie_dw`）
- `RELATIONAL_SCHEMA`：全量 schema，默认 `relational_full`；DataTrust 对齐时设为 `public`
- `RELATIONAL_SCOPE`：`sample` 或 `full`；默认 `sample`
- `NEO4J_URI` / `NEO4J_USER` / `NEO4J_PASSWORD`：Neo4j 连接（默认 DataTrust 的 7687）
- `DISTRIBUTED_ADAPTER_CMD`：分布式适配器命令；不设置时界面显示“未连接”
- `UI_BRIDGE_PORT`：桥接端口，默认 8787
- `DATASET_VERSION`：顶栏展示的数据版本

分布式适配器跑在容器里时，示例（容器需常驻，见 `docs/10_本地运行环境.md`）：

```bash
DISTRIBUTED_ADAPTER_CMD=docker exec -i -w /repo movie-spark-local python3 warehouse/distributed/adapter.py --serve
```

三个引擎互不依赖，桥接会并行执行；界面等待时间取决于最慢的引擎。

## 页面内容

- 左侧查询目录：B01–B14、S01–S03，支持按 ID、名称、类别搜索
- 查询头部：当前查询、类别、最快引擎与结果行数
- 参数区：数字、文本、下拉、开关四类控件，默认值取自 `bench/catalog/queries.yaml`
- 三库耗时：三张卡片与条形图；未连接的引擎显示状态而不是假耗时
- 每次切换查询或点击运行，会先清空上一次的耗时与行数，避免把旧结果误当成当前查询
- 结果表：按查询定义渲染列、数字格式与空值
- 查询定义：展示参考 SQL / Cypher，支持展开与复制
- 最近运行：当前会话的真实运行记录，可点击查询 ID 跳转

## 口径说明

界面展示的是**单次交互耗时**（`runs=1`），用于观察冷/热差异；
正式性能数字以 `bench/runner.py` 的多次运行中位数为准，两者不要混用。

## 目录

```text
ui/
├─ server.py              # 本地实时桥接
├─ src/
│  ├─ components/
│  │  ├─ Sidebar.tsx
│  │  ├─ ParamForm.tsx
│  │  ├─ TimingPanel.tsx
│  │  └─ ResultTable.tsx
│  ├─ data/queries.ts     # 查询定义（参数、列、SQL）
│  ├─ types.ts
│  ├─ App.tsx
│  ├─ App.css
│  └─ index.css
├─ index.html
├─ vite.config.ts
└─ package.json
```
