# 关系型数仓（R2）

引擎：PostgreSQL / openGauss

## 目录

| 路径 | 内容 |
| --- | --- |
| `ddl/` | 建表、主外键、索引、分区、物化视图 |
| `load/` | 全量装载脚本与行数校验 |
| `queries/` | 核心对比集 SQL；关系型特色集 B12–B14 |
| `optimization/` | 优化前后 SQL 与 `EXPLAIN ANALYZE` |
| `quality/` | `quality_report.json` 与检查说明 |
| `adapter.py` | 适配器入口 |

## 本机全量环境（当前默认）

本机 PostgreSQL：`127.0.0.1:5432` / `movie_dw` / `public`，表名与查询契约一致。
在仓库根目录的 `.env` 配置 `RELATIONAL_DSN`（库名 `movie_dw`）、`RELATIONAL_SCHEMA=public` 和 `RELATIONAL_SCOPE=full`。已设置的进程环境变量优先。

### 重装后验证

已有全量数据时直接执行以下命令。第一条核对装载记录，第二条查询实时数据，第三条重新生成质量报告。

```powershell
.\.venv\Scripts\python.exe scripts/validate_counts.py --engine relational
.\.venv\Scripts\python.exe warehouse/relational/adapter.py --scope full --once --query B14
.\.venv\Scripts\python.exe warehouse/relational/quality/check_full.py
```

本次全量 B14 返回 48 行。UI 读取 `RELATIONAL_SCOPE`，直接运行适配器时需显式传入 `--scope full`，省略时使用抽样表。本机当前没有 `relational_sample`，下文抽样闭环需另行准备抽样库。

### 可选的抽样装载

装载会清空目标业务表。以下命令将抽样数据写入独立的 `sample_contract`，保留全量 `public`。验证这套同名表时需设置 `RELATIONAL_SCHEMA=sample_contract` 并使用 `--scope full`，结束后恢复 `public`。

```powershell
.\.venv\Scripts\python.exe warehouse/relational/load/full_tables.py --schema sample_contract --db data/sample.sqlite --allow-sample --derived
```

- `--schema` / `RELATIONAL_SCHEMA`：把 DDL 里的 `relational_full` 渲染成目标 schema；
- `--derived`：创建/刷新物化视图与派生汇总表；
- `--allow-sample`：按抽样库实际行数验收，结果写入 `quality/counts.sample.json`，
  不会覆盖全量 `quality/counts.json`；
- 适配器加 `--scope full` 读取契约表名；`RELATIONAL_SCHEMA=public` 时即 public。
- `full` 范围除 8 条核心集外，也已支持 B12、B13、B14（同一套 SQL 按 schema 渲染，
  抽样范围仍指向 `relational_sample` 的 `dim_*` / `bridge_*` / `fact_*` 表）。

完整端点、启停和复现命令见 `docs/10_本地运行环境.md`。

## B01 抽样闭环

以下命令在仓库根目录的 PowerShell 中运行。B01 使用 PostgreSQL 里的作品维表，SQLite 抽样库提供装载数据。

### 1. 连接 PostgreSQL

如果有现成的 PostgreSQL 实例，在当前 PowerShell 或仓库根目录的本地 `.env` 中设置 `RELATIONAL_DSN`。账号需要能在目标数据库中创建 schema 和表。

也可以启动 Docker Desktop 后，用以下命令启动本地 PostgreSQL 16。保持同一个 PowerShell 窗口，以便后续命令继承连接信息。

```powershell
$r2Password = [guid]::NewGuid().ToString('N')
docker run --name amazon-movies-r2-b01 -e POSTGRES_USER=r2 -e "POSTGRES_PASSWORD=$r2Password" -e POSTGRES_DB=movie_sample -p 127.0.0.1:15432:5432 -d postgres:16
$env:RELATIONAL_DSN = "host=127.0.0.1 port=15432 dbname=movie_sample user=r2 password=$r2Password"
docker exec amazon-movies-r2-b01 pg_isready -h 127.0.0.1 -U r2 -d movie_sample
```

> 端口按本机可用端口调整；部分 Docker Desktop 配置下 `55432` 不可达，本项目实测使用 `15432`。

看到 `accepting connections` 后继续。如果容器已经启动，保留原来的数据库用户和密码。

### 2. 安装驱动并装载抽样数据

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r warehouse/relational/requirements.txt
```

首次生成抽样库时，先在 `.env` 中设置 `MOVIE_DATA_DB`，再运行 `python scripts/make_sample.py`。已有抽样库时可以直接装载，脚本默认读取 `SAMPLE_DB`，或使用 `data/sample.sqlite`。

```powershell
.\.venv\Scripts\python.exe warehouse/relational/load/sample_entity.py
```

脚本按 `entity_id` 保持一条作品一行，保留空年份。每次运行会在同一事务里重新装载作品维表和作品—商品桥表，核对源和目标的行数。默认抽样应装载 5,000 条作品和 9,628 条作品—商品关系。

### 3. 查询并比对 golden

```powershell
.\.venv\Scripts\python.exe warehouse/relational/adapter.py --once --query B01
.\.venv\Scripts\python.exe bench/runner.py --query B01 --engine relational --adapter warehouse/relational/adapter.py --dataset-version 20261202-sample --golden bench/catalog/golden/B01.json
```

B01 使用查询目录中的默认年份范围 1900 至 2030，并按年份统计作品数。runner 默认预热 1 次，正式跑 5 次。默认抽样的预期结果为 `relational B01: ok`、`rows=120`、`golden=match`，归档见 `bench/results/20261202-sample/relational/B01.json`。

## 阶段 1 全量装载与行数校验

全量业务表位于 `movie_dw` 的 `public`。如运行过抽样示例，先将 `RELATIONAL_DSN` 切回全量库，确认 `RELATIONAL_SCHEMA=public`，并在 `.env` 中将 `MOVIE_DATA_DB` 指向完整交付包。若交付包路径另有配置，可为校验和装载命令分别传入 `--db`。

```powershell
.\.venv\Scripts\python.exe scripts/verify_package.py
.\.venv\Scripts\python.exe warehouse/relational/load/full_tables.py --derived
```

装载器先确认 SQLite 的 10 张业务表行数与 manifest 一致，再按外键依赖顺序分批执行 PostgreSQL `COPY`。这 10 张表保留源列与业务键，类型关系保留 `source`。每次装载会在同一事务中重装目标 schema 的这 10 张表。全部 PostgreSQL 实测行数一致后才提交，失败会回滚。

成功提交后，装载器将 PostgreSQL 实测行数写入 `quality/counts.json`。用仓库统一校验脚本逐表核对。

```powershell
.\.venv\Scripts\python.exe scripts/validate_counts.py --engine relational
```

对版本 `20261202`，预期装载 **3,856,944 行**，验收输出应为 10 张表全部 `pass`、差值均为 `0`。

### 生成全量质量报告

质检和全量适配器均读取 `RELATIONAL_SCHEMA`，未配置时回退到 `relational_full`。装载器的 `--schema` 只对当次装载生效。手动运行 DDL 时也需确认 schema 前缀。

```powershell
.\.venv\Scripts\python.exe warehouse/relational/quality/check_full.py
```

报告写入 `quality/quality_report.json`，记录行数、主键重复与空值、外键孤儿、逐列空值率和值域检查。允许为空的字段记录实际缺失率。有规则失败时仍会生成报告，退出码为 1。本次通过 119/120 项，8 条评论的有用票数超过总票数，详见[问题记录](../../governance/issues/relational.md)。退出码 2 表示执行出错。报告仅在数据版本和 schema 匹配时使用 `counts.json` 的 `loaded_at` 标记装载完成，并单独记录实际检查时间。

## B02 年度评论量与均分

沿用 B01 的 `RELATIONAL_DSN` 和 `SAMPLE_DB`。先装载 B02 所需的抽样商品与评论到 `relational_sample`，预期 `dim_product` 有 10,228 行，`fact_review` 有 63,740 行。

```powershell
.\.venv\Scripts\python.exe warehouse/relational/load/sample_reviews.py
```

`dim_product` 现在包含 `title` 与 `media_format`（B14 展开商品版本需要）。如果本机是旧版抽样库，先执行
`DROP TABLE relational_sample.fact_review, relational_sample.dim_product;` 再运行上面的装载命令；
DDL 使用 `CREATE TABLE IF NOT EXISTS`，不会给已有表补列。

查询通过商品分类筛选电影，按评论日期取年。评论量按行计数，均分忽略空评分并保留三位小数。

```powershell
.\.venv\Scripts\python.exe bench/runner.py --query B02 --engine relational --adapter warehouse/relational/adapter.py --dataset-version 20261202-sample --golden bench/catalog/golden/B02.json
```

预期输出为 `relational B02: ok`、`rows=15`、`golden=match`。明细归档在 `bench/results/20261202-sample/relational/B02.json`。

## B05 片名检索与版本数

用 `sample_entity.py` 更新抽样作品的 `size` 和作品—商品关系。B05 使用 B02 已装载的抽样评论。若首次部署，先按上一节装载抽样商品和评论。

```powershell
.\.venv\Scripts\python.exe warehouse/relational/load/sample_entity.py
.\.venv\Scripts\python.exe bench/runner.py --query B05 --engine relational --adapter warehouse/relational/adapter.py --dataset-version 20261202-sample --golden bench/catalog/golden/B05.json
```

默认用关键词 `Harry` 检索，最多返回 20 条。查询返回作品版本数、对应商品数和评论数，并保留零评论的命中作品。预期输出为 `relational B05: ok`、`rows=7`、`golden=match`。明细归档在 `bench/results/20261202-sample/relational/B05.json`。

## B06 导演作品数

先装载同一抽样库的人物维表和作品—人物桥表，再用 runner 比对仓库中的 B06 golden。

```powershell
.\.venv\Scripts\python.exe warehouse/relational/load/sample_people.py
.\.venv\Scripts\python.exe bench/runner.py --query B06 --engine relational --adapter warehouse/relational/adapter.py --dataset-version 20261202-sample --golden bench/catalog/golden/B06.json
```

默认按姓名查询 Alfred Hitchcock，严格口径只统计 IMDb 支撑的导演边。抽样结果预期为 1 行、20 部作品。需要从 SQLite 参考查询复算 golden 时，运行 `python scripts/generate_golden.py --queries B06`。

## B07 演员参演与主演作品数

重新运行人物装载命令，填充作品—人物桥表的 `ordering`。仓库的 B07 golden 来自同一份 SQLite 抽样库。

```powershell
.\.venv\Scripts\python.exe warehouse/relational/load/sample_people.py
.\.venv\Scripts\python.exe bench/runner.py --query B07 --engine relational --adapter warehouse/relational/adapter.py --dataset-version 20261202-sample --golden bench/catalog/golden/B07.json
```

默认查 Charles King，严格口径返回两位同名演员，参演和主演数分别为 24/7、3/3。主演要求排序为纯数字且不超过 5。要从 SQLite 复算 golden，运行 `python scripts/generate_golden.py --queries B07`。

## B08 各类型电影数

装载抽样类型维表和作品—类型桥表，再用 runner 比对同一份 SQLite 抽样库生成的 golden。

```powershell
.\.venv\Scripts\python.exe warehouse/relational/load/sample_genres.py
.\.venv\Scripts\python.exe bench/runner.py --query B08 --engine relational --adapter warehouse/relational/adapter.py --dataset-version 20261202-sample --golden bench/catalog/golden/B08.json
```

默认使用 IMDb 严格口径，返回 25 个有命中作品的类型。可通过 `genre_id` 指定类型，例如 `G_DRAMA`。覆盖口径下同一作品属于同一类型的两条来源记录只计一次。要从 SQLite 复算 golden，运行 `python scripts/generate_golden.py --queries B08`。

## B09 演员—演员合作 TopN

复用 B06、B07 装载的抽样人物及作品—人物关系，以及 B08 装载的作品—类型关系。首次部署时先运行 `sample_people.py` 和 `sample_genres.py`。

```powershell
.\.venv\Scripts\python.exe bench/runner.py --query B09 --engine relational --adapter warehouse/relational/adapter.py --dataset-version 20261202-sample --golden bench/catalog/golden/B09.json
```

默认至少共同参演 2 部作品，返回前 20 对，采用 IMDb 严格口径。要从 SQLite 复算 golden，运行 `python scripts/generate_golden.py --queries B09`。

## B11 高分电影 TopN

复用已装载的抽样作品维表、作品—商品桥表和评论事实表。

```powershell
.\.venv\Scripts\python.exe bench/runner.py --query B11 --engine relational --adapter warehouse/relational/adapter.py --dataset-version 20261202-sample --golden bench/catalog/golden/B11.json
```

默认每部作品至少 5 条评论、均分至少 4.0（满分 5），返回前 20 部。用原始均分筛选和排序，输出均分保留三位小数。要从 SQLite 复算 golden，运行 `python scripts/generate_golden.py --queries B11`。

## B12 类型与年代统计

复用已装载的抽样作品、评论和类型关系。默认查剧情类（`G_DRAMA`）1900–2030 年。查询按作品上映年分组，保留零评论作品，均分按非空评论评分计算。

```powershell
.\.venv\Scripts\python.exe bench/runner.py --query B12 --engine relational --adapter warehouse/relational/adapter.py --dataset-version 20261202-sample --golden bench/catalog/golden/B12.json
```

默认预期 117 行。要从 SQLite 复算 golden，运行 `python scripts/generate_golden.py --queries B12`。

## B13 非电影数据量

复用 B02 的抽样商品维表，按 `v8_class` 统计全部分类。抽样 golden 的占比分母是 10,228 个抽样商品。

```powershell
.\.venv\Scripts\python.exe bench/runner.py --query B13 --engine relational --adapter warehouse/relational/adapter.py --dataset-version 20261202-sample --golden bench/catalog/golden/B13.json
```

默认预期 7 行。要从 SQLite 复算 golden，运行 `python scripts/generate_golden.py --queries B13`。核对全量构成时，使用 `--scope full --once --query B13` 读取 `public.product`，全量占比分母为 253,059。

## B14 哈利波特系列溯源

复用 B05、B11 的抽样作品、作品—商品桥表和评论事实表。默认按影片标题中含 `Harry Potter` 的作品逐行输出，每个实体一行，`products` 聚合该实体的全部商品版本。

```powershell
.\.venv\Scripts\python.exe bench/runner.py --query B14 --engine relational --adapter warehouse/relational/adapter.py --dataset-version 20261202-sample --golden bench/catalog/golden/B14.json
```

默认抽样结果 1 行：1 个匹配作品、9 个商品版本、0 条评论。要从 SQLite 复算 golden，运行 `python scripts/generate_golden.py --queries B14`。

## 阶段 4 PostgreSQL 全量基准

设置 `RELATIONAL_DSN` 并完成全量装载。以下命令从仓库根目录逐条运行 8 条核心查询，使用目录默认参数。本机底层表位于 `public`，每条查询预热 1 次、正式运行 5 次。全量结果使用单独的数据版本目录。

```powershell
$fullSource = .\.venv\Scripts\python.exe -X utf8 -c "from scripts.config import get_path; print(get_path('MOVIE_DATA_DB', required=True))"
.\.venv\Scripts\python.exe scripts/verify_package.py --db "$fullSource"
if ($LASTEXITCODE -ne 0) { throw '交付包校验失败' }
$python = '.venv/Scripts/python.exe'
$core = 'B01','B02','B05','B06','B07','B08','B09','B11'
foreach ($mode in 'base','optimized') {
    $opts = @('--adapter-arg=--scope','--adapter-arg=full','--source-db',$fullSource,'--dataset-version','20261202','--no-golden')
    if ($mode -eq 'base') { $opts += '--adapter-arg=--base-tables' }
    foreach ($query in $core) {
        & $python bench/runner.py --query $query --engine relational --adapter warehouse/relational/adapter.py --warmup 1 --runs 5 --results-dir "bench/results/r2-aligned/$mode" @opts
        if ($LASTEXITCODE -ne 0) { throw "$mode $query 运行失败" }
    }
}
& $python -m warehouse.relational.quality.verify_benchmark
if ($LASTEXITCODE -ne 0) { throw '全量哈希核对失败' }
```

`bench/results/r2-aligned/` 下本次保存基表和常规查询的 JSON 与 CSV。抽样参数核对需在准备好 `relational_sample` 后单独运行 `python -m warehouse.relational.quality.check_params`。全量核对从交付包直接运行公共参考 SQL，不更改抽样 Golden。基表组通过 `--base-tables` 绕过汇总表和物化视图，保留数据库中的索引。提交给 R1 时使用常规组结果。 [最终全量复测](optimization/final_benchmark.md) · [R2 治理交接](../../governance/README.md#r2-postgresql-交接)

全量 B09 的演员对预聚合、部署方式、执行计划和 runner 对比见 [B09 优化记录](optimization/B09.md)。

全量 B02 的年度评论汇总、部署方式、执行计划和 runner 对比见 [B02 优化记录](optimization/B02.md)。

全量 B11 的作品评分汇总、排名索引、执行计划和 runner 对比见 [B11 优化记录](optimization/B11.md)。

全量 B05 的片名三元组索引、评论汇总复用、执行计划和 runner 对比见 [B05 优化记录](optimization/B05.md)。

全量 B08 的双口径类型计数汇总、执行计划和 runner 对比见 [B08 优化记录](optimization/B08.md)。

全量 B07 的人物查询索引、执行计划和 runner 对比见 [B07 优化记录](optimization/B07.md)。

## 跨语言片名查询扩展版（9169）

按《三库扩展版9169_接入操作说明》在 PostgreSQL 全量库接入 `extended/full`：

- `ddl/012_title_lookup_9169.sql`：新增 `title_lookup_9169`（五列，联合主键
  `(normalized_title, entity_id)`，`entity_id` 外键到 `entity`）。
- `load/load_title_lookup.py`：校验 `title_lookup.csv` 的 SHA-256 与映射计数后，
  在事务内建表、装载并回读核对；重复装载同一版后总量保持 14,299 行，并导出
  `pairs.csv` 供工具包 `check.py --pairs` 核对。
- `queries/B05.sql`、`queries/B05_summary.sql`、`queries/B14.sql`：英文标题按
  `title_term` 做大小写不敏感子串匹配，中文别名按 `alias_key` 精确匹配
  `title_lookup_9169.normalized_title`，两路 `entity_id` 先 `UNION` 去重再统计。
  输出列、排序和 `limit` 不变；空白关键词返回“请输入片名”。
- `adapter.py` 调用共享解析函数 `warehouse.relational.title_search.resolve_title`；
  B05 基表版与汇总版走同一套检索口径。
- `quality/check_title_search.py`：B05 基表版 32/32、汇总版 32/32、B14 5/5；
  报告写入 `quality/title_search_9169_report.json`（B14 按当前 master 的 9 列契约
  语义比较，工具包旧 6 列 `expected.json` 只用于共同字段核对）。

```powershell
# 需要先装好仓库根目录 .env 的 RELATIONAL_DSN、RELATIONAL_SCHEMA
python warehouse/relational/load/load_title_lookup.py --lookup D:\data\title_lookup.csv
python -X utf8 -B title_search_9169/check.py --pairs data/title_lookup_pairs.csv
python warehouse/relational/quality/check_title_search.py
```

`title_lookup.csv`、导出的 `pairs.csv` 不提交。抽样范围没有别名表，适配器用空关系
保持旧 B05 golden 的标题检索行为；9169 只针对全量 `extended/full`。
