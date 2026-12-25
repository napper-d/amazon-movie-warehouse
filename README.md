# 电影数据仓库三库对比

在同一份电影数据上构建关系型、分布式文件型与图三套数据仓库，使用统一查询集完成查询、性能对比、数据治理与展示。

## 目录

| 路径 | 内容 | 维护 |
| --- | --- | --- |
| `docs/` | 架构、口径、查询目录、基准协议、存储设计、报告与协作流程 | R1 统稿，全员补充 |
| `data/` | manifest、数据包说明、抽样与导出脚本 | R1 |
| `warehouse/relational/` | 关系型数仓 | R2 |
| `warehouse/distributed/` | 分布式数仓 | R3 |
| `warehouse/graph/` | 图数仓 | R4 |
| `bench/` | 查询目录、参考实现、适配器基类、runner、结果 | R1 |
| `ui/` | React + TypeScript 查询工作台（实时桥接三库） | R1 |
| `governance/` | 质量规则、血缘、问题台账 | R1 汇总 |
| `scripts/` | 抽样、校验 | R1 |
| `etl/` | 上游 ETL 脚本快照（上一阶段）与项目报告 | 冻结快照，只读参考 |

## 本机一键启动（Docker Compose）

启动 Docker Desktop，在含有 `compose.yaml` 的仓库根目录执行：

```powershell
docker compose up -d --build
```

打开 http://127.0.0.1:5173 。首次构建需要下载 Python 依赖，首次分布式查询会启动 Spark。
查看状态用 `docker compose ps`，停止用 `docker compose down`，再次启动用 `docker compose up -d`。

桥接服务直接提供本机 `ui/dist` 中的静态页面。当前电脑已构建好。
若刚克隆仓库且没有该目录，先运行 `npm.cmd ci --prefix ui` 和 `npm.cmd run build --prefix ui`。
修改前端后重新执行构建命令，再刷新浏览器即可。

此配置用于已有全量数据的本机环境。`.env` 中需配置数据库凭据以及 `MOVIE_DATA_DB`，
后者指向只读挂载的 SQLite 交付包，用于读取类型和来源信息。另需三个外部卷
`datatrust_pgdata`、`datatrust_neo4jdata`、`spark_warehouse`。不会自动导入数据。
PostgreSQL 和 Neo4j 分别使用本机 5432、7687 端口。Spark 与桥接服务共用容器。
请勿同时启动使用同一批卷的旧容器（`datatrust-postgres`、`datatrust-neo4j`、`movie-spark-local`）。
切回手动方式前请先执行 `docker compose down`。

## 配置

仓库不包含数据包，也不提交任何本地路径。首次使用先复制配置模板：

```bash
cp .env.example .env
```

Windows PowerShell：

```powershell
Copy-Item .env.example .env
```

然后编辑 `.env`，至少填写 `MOVIE_DATA_DB`：

| 变量 | 必填 | 默认值 | 用途 |
| --- | --- | --- | --- |
| `MOVIE_DATA_DB` | 是 | 无 | 课程交付包 SQLite 路径 |
| `SAMPLE_DB` | 否 | `data/sample.sqlite` | 抽样库输出/读取路径 |
| `SAMPLE_ENTITIES_CSV` | 否 | `data/sample_entities.csv` | 抽样实体清单路径 |

路径可以是绝对路径，也可以是相对仓库根目录的路径。读取优先级为：

```text
命令行参数 > 环境变量 > 仓库内默认值
```

`.env` 已被 `.gitignore` 忽略；数据包、抽样库和实体清单也不提交。下载地址、压缩包哈希与校验步骤见 `data/DOWNLOAD.md`。

## 快速开始

1. 完成上方配置，确认 `MOVIE_DATA_DB` 指向交付包。
2. 校验交付包，再生成抽样库与实体清单：

```bash
python scripts/verify_package.py
python scripts/make_sample.py
```

3. 在抽样库上生成 B01–B14、S01–S03 的 golden：

```bash
python scripts/generate_golden.py
```

4. 跑通 B01 最小闭环：

```bash
python bench/runner.py \
  --query B01 \
  --engine sqlite-reference \
  --adapter bench/reference_adapter.py \
  --db data/sample.sqlite \
  --dataset-version 20261202-sample \
  --golden bench/catalog/golden/B01.json
```

5. 启动查询工作台。桥接服务和前端各开一个终端：

```bash
# 仓库根目录：只监听 127.0.0.1:8787
python ui/server.py

# 另一个终端：http://localhost:5173
cd ui
npm install
npm run dev
```

桥接的连接参数见 `.env.example`；三库的启停、重装和本机端点见 `docs/10_本地运行环境.md`。

抽样库 `data/sample.sqlite` 与实体清单不提交；golden 与参考 SQL 提交；`bench/results/` 当前默认忽略，最终全量结果是否入库再决定。

## 约定

- 交付包只读，不提交大文件与凭据；`data/` 只保留 manifest、说明与脚本。
- 接口、字段与口径以 `docs/` 为准；物理实现可以不同，但对外查询接口一致。
- 各库只在 `warehouse/<store>/` 内提交；公共改动走 `bench/` 或 `docs/` 并单独说明。
- 结果文件由 runner 生成，不手工修改。

## 文档入口

- `docs/00_架构与接口.md`
- `docs/01_数据字典与口径.md`
- `docs/02_查询目录.md`
- `docs/03_基准协议.md`
- `docs/04_存储设计/`
- `docs/05_数据治理.md`
- `docs/06_报告与PPT/`
- `docs/07_任务与协作.md`
- `docs/08_组员启动与前置工作.md`
- `docs/09_阶段目标与提交节奏.md`
- `docs/10_本地运行环境.md`
