# IMDb `title.akas` 数据可用性与中英片名对照可行性调研汇报

**致：** 提出《跨语言字符串查询分工与验收》修改提议的组员
**调研日期：** 2026-12-23
**调研范围：** `hw1` 现有 IMDb 数据/ETL 产物/交付包，以及本次补充下载的官方 `title.akas` 数据

> 注：文中 `hw1/...` 为独立 ETL 工作目录，不在本仓库；本次仅做调研与抽样验证，未把 aka 写入正式交付包或正式 ETL。

---

## 一、结论摘要

1. **原数据处理流程确实没有接入 `title.akas`。**
   `hw1` 中实际落地的 IMDb 原始数据只有 `title.basics`、`title.crew`、`name.basics`、`title.principals` 四个文件；现有搜索库、全量 enrichment 库、交付包中都没有作品别名表。项目文档也明确写了 `no_akas`、“当前未接入 `title.akas`”。

2. **本次已重新下载官方 `title.akas` 并做了抽样验证。**
   对“哈利·波特”“致命魔术”“盗梦空间”“黑客帝国”“肖申克的救赎”等主流影片，确实可以按 `tconst` 查到大陆/台湾/香港的中文片名，说明这条数据路线本身成立。

3. **但不能把它理解为“全量中英对照表”。**
   `title.akas` 中有中文片名的作品约 6.1 万个 `tconst`，只占 `title.basics` 全部标题的约 0.47%；电影覆盖率约 5.27%，1990–2024 年电影约 7.78%。它更适合做**重点影片/验收片单的别名增强**，不适合承诺“全量作品都有中文译名”。

4. **建议调整原提议的口径：**
   不把 `title.akas` 当作现成上游，也不按“全量覆盖”验收；改为新增 `title.akas` 接入与清洗步骤，基于 `tconst` 生成带 `region/language/types/attributes/source` 的别名表，验收范围聚焦指定片单和明确的覆盖边界。

---

## 二、原数据处理过程为什么没有 aka：事实核查

### 2.1 IMDb 原始数据只有 4 个文件

目录：`hw1/task3_data_integration/imdb_enrichment/data/20261031/`

实际文件：

- `title.basics.tsv.gz`
- `title.crew.tsv.gz`
- `name.basics.tsv.gz`
- `title.principals.tsv.gz`

同目录的 `download_status.json` 也只记录了这 4 个文件的下载状态，没有 `title.akas`。

### 2.2 搜索库只基于 `title.basics`

`title_search.sqlite` 的 `title` 表字段为：

`tconst`、`primaryTitle`、`originalTitle`、`pkey`、`okey`、`data`

没有别名表，也没有 `region/language` 字段。

抽查验收相关影片：

| tconst | `primaryTitle` | `originalTitle` |
|---|---|---|
| `tt0241527` | Harry Potter and the Sorcerer's Stone | Harry Potter and the Sorcerer's Stone |
| `tt0482571` | The Prestige | The Prestige |
| `tt1375666` | Inception | Inception |

这些英文片在 `primaryTitle` / `originalTitle` 中只有英文；查询“哈利”“致命魔术”“盗梦空间”均为 0 条。也就是说，**仅靠现有 `title.basics` 无法得到这些影片的中文发行译名。**

### 2.3 全量 enrichment 库和交付包都没有作品别名表

- `enrichment_full_lookup.sqlite` 的 `meta` 只验证了 `title.basics`、`title.crew`、`name.basics`、`title.principals`。
- `hw1/task3_data_integration/output/imdb_etl_full/enrichment.sqlite` 只有 `assertion`、`batch`、`candidate`、`effective`、`etl_run`、`result` 等表，没有 aka 表。
- `hw1/交付数据包_20261202/电影数据交付包.sqlite` 的表为：
  `entity`、`entity_genre`、`entity_person`、`entity_product`、`genre_dim`、`metadata`、`person`、`person_alias`、`product`、`product_genre`、`review`。
  其中 `person_alias` 是人物别名，不是作品译名表。

### 2.4 代码与项目文档也明确标注了 `no_akas`

- `fetch_imdb_pilot.py` 的下载参数虽然列出了 `title.akas` 选项，但没有对应的实际数据产物。
- `imdb_library_policy.py`、`imdb_pilot_v2.py` 均带有 `no_akas` 限制说明。
- `hw1/维护记录/20261104整理/历史交付/until_enrichment_20261101/项目报告_截至IMDb补全.md` 明确写到：
  “当前未接入 `title.akas`，不能声称别名覆盖完整。”
- `hw1/final_preparation/任务与缺口/下一阶段任务与数据缺口_不提交.md` 还指出：
  “IMDb 公开数据集不含 release dates 表；`title.akas` 也无日期。”

**因此，原提议中“有 IMDb 编号的作品可用 `title.akas` 补齐译名”这一句，放在当前已交付数据处理结果里并不成立：不是数据不好用，而是原流程根本没有下载和处理它。**

---

## 三、本次补充调研：`title.akas` 实际能提供什么

### 3.1 数据获取情况

- 来源：`https://datasets.imdbws.com/title.akas.tsv.gz`
- 本地路径：`hw1/task3_data_integration/imdb_enrichment/data/20261031/title.akas.tsv.gz`
- 大小：529,154,057 字节
- 数据行数：61,149,249 行
- 字段：`titleId`、`ordering`、`title`、`region`、`language`、`types`、`attributes`、`isOriginalTitle`

> 本次仅做调研与抽样验证，未将 aka 写入正式交付包或正式 ETL。

### 3.2 中文记录的筛选口径

IMDb 中中文语言码主要是：

- `cmn`：普通话
- `yue`：粤语
- 少量 `zh`

中文地区主要是 `CN`、`TW`、`HK`、`MO`。

按以下口径筛选并检查标题是否含 CJK 字符：

```sql
(region IN ('CN','TW','HK','MO') OR language IN ('cmn','yue','zh'))
AND title 含中文字符
```

得到：

- 中文 CJK aka 记录：**95,257 行**
- 涉及 `tconst`：**61,375 个**

### 3.3 覆盖率统计

对 `title.basics` 全量 12,914,017 条记录统计：

| 范围 | 总数 | 有中文 aka 的数量 | 覆盖率 |
|---|---:|---:|---:|
| 全部 title | 12,914,017 | 61,058 | 约 0.47% |
| 全部 `movie` | 760,964 | 40,096 | 约 5.27% |
| 1990–2024 年 `movie` | 395,894 | 30,815 | 约 7.78% |
| 1990–2024 年 `tvSeries` | 231,925 | 9,519 | 约 4.10% |

另外，本次挑选了 46 部知名影片做验收样例：

- CN 中文覆盖：**46/46**
- TW 中文覆盖：**46/46**
- HK 中文覆盖：**39/46**

**解读：** 对热门、知名影片覆盖很好，足以支撑验收片单；但对全库来说覆盖很低，不能承诺“全量中英对照”。

---

## 四、简单例子验证

以下均来自本次下载的 `title.akas` 实际记录。

| 英文标题 | tconst | 中文 aka |
|---|---|---|
| Harry Potter and the Sorcerer's Stone | `tt0241527` | CN：`哈利·波特与魔法石`；TW：`哈利波特：神秘的魔法石`；HK：`哈利波特：神祕的魔法石` |
| The Prestige | `tt0482571` | CN：`致命魔术`；TW：`頂尖對決`；HK：未检出中文行 |
| Inception | `tt1375666` | CN：`盗梦空间`；TW：`全面啟動`；HK：`潛行凶間` |
| The Matrix | `tt0133093` | CN：`黑客帝国`；TW：`駭客任務`；HK：`22世紀殺人網絡` |
| The Shawshank Redemption | `tt0111161` | CN：`肖申克的救赎`；TW：`刺激1995`；HK：`月黑高飛` |
| Coco | `tt2380307` | CN：`寻梦环游记`；TW：`可可夜總會`；HK：`玩轉極樂園` |
| Zootopia | `tt2948356` | CN：`疯狂动物城`；TW：`動物方城市`；HK：`優獸大都會` |
| Inside Out | `tt2096673` | CN：`头脑特工队`（另有“大脑内外”“头脑大作战”等 alternative）；TW：`腦筋急轉彎`；HK：`玩轉腦朋友` |
| Crouching Tiger, Hidden Dragon | `tt0190332` | CN/HK：`卧虎藏龙`；TW/HK：`臥虎藏龍`；HK 英文：`Crouching Tiger, Hidden Dragon` |

结论：**按 `tconst` 查中文别名、以及用具体中文片名反查英文作品，在主流影片上是成立的。**

例如：

- `致命魔术` → `tt0482571` → The Prestige
- `盗梦空间` → `tt1375666` → Inception
- `哈利·波特与魔法石` → `tt0241527` → Harry Potter and the Sorcerer's Stone
- `黑客帝国` → `tt0133093` → The Matrix
- `肖申克的救赎` → `tt0111161` → The Shawshank Redemption

---

## 五、必须注意的数据质量问题

### 5.1 一部影片有多个地区译名，不是一对一

同一 `tconst` 往往同时存在 CN/TW/HK 多个中文名，例如：

- Inception：`盗梦空间` / `全面啟動` / `潛行凶間`
- The Matrix：`黑客帝国` / `駭客任務` / `22世紀殺人網絡`

因此别名表必须保留 `region`、`language`、`types`、`attributes`，并定义优先级；不能只存一个“标准中文名”。

### 5.2 不能只按 `region` 过滤，否则混入大量非中文标题

实际数据中：

- `CN + language=\N`：19,831 行，其中只有 23 行含中文
- `HK + language=en`：14,560 行，其中只有 27 行含中文
- `TW + language=\N`：49,561 行，其中 42,133 行含中文

因此必须叠加“标题含 CJK”或语言为 `cmn/yue` 的条件。

此外，`imdbDisplay` 不一定是中文：例如 `Zootopia` 的 HK `imdbDisplay` 是罗马字 `Yau sau dai dou wui`，真正的中文 `優獸大都會` 是 `alternative`。所以不能简单“只取 `imdbDisplay`”。

### 5.3 简繁转换、标点归一化是必需的

- 大陆常用简体，TW/HK 常用繁体：`致命魔术` vs `頂尖對決`；`全面启动` vs `全面啟動`。
- 标点差异：用户输入 `哈利波特` 时，大陆标题 `哈利·波特与魔法石` 含间隔号，精确匹配不到；需要去掉 `·`、空格、冒号等再做匹配。
- 系列片名会命中多部作品：搜索 `哈利波特` 会返回多部哈利波特电影，需要完整片名或二次选择。

### 5.4 通用中文片名存在歧义

统计中，82,384 个中文标题里有 **2,988 个（约 3.6%）对应多个 `tconst`**。例如：

- `兄弟` → 8 个 tconst
- `真相` → 8 个 tconst
- `母亲` → 7 个 tconst
- `倚天屠龙记` → 9 个 tconst

所以“中文名 → 英文作品”的反查，对具体片名（如 `致命魔术`、`盗梦空间`）可以唯一命中；对通用片名必须结合年份、类型、人物等消歧。`title.akas` 本身没有上映日期，年份需要关联 `title.basics`。

### 5.5 alternative 会带来噪声

例如 `Inside Out` 的大陆记录中，除了 `imdbDisplay` 的 `头脑特工队`，还有 `大脑内外`、`头脑大作战`、`头脑总动员` 等多条 `alternative`；`Harry Potter` 第一部还有大陆 alternative `哈1`。如果全部无条件写入别名表，会降低查询质量，需要按 `types/attributes` 和地区优先级筛选。

---

## 六、对原提议的逐项判断

| 原提议内容 | 判断 | 说明 |
|---|---|---|
| “有 IMDb 编号的作品可用 `title.akas` 补齐译名” | **部分成立，需修正** | 数据确实存在且对主流影片有效；但当前 `hw1` 没有接入，需新增下载和清洗；且只覆盖部分作品，不能承诺全量 |
| 生成 `entity_title_alias.csv` | **可行，但需改 schema** | 应保留 `tconst`、中文名、`region`、`language`、`types`、`attributes`、`source`；一部作品允许多行；需规范化与优先级 |
| `series_keyword.csv` | **可做，但需人工确认** | 可从 aka 提取“哈利波特”系列中文别名/关键词，但系列词表本身不等于完整作品别名表 |
| B05 三库对齐 / B14 PostgreSQL 溯源 | **指定片单可验收** | 前提是先有别名表及注入机制；当前 final 交付包无作品别名表，SQLite 参考连接只读、Neo4j 需区分 `TitleAlias` 与人物 `Alias` 等实现项仍需另列任务 |
| “全量中英对照” | **不可行** | 全库标题覆盖率约 0.47%，电影约 5.27%，无法用 aka 单独实现全量中英对照 |

---

## 七、建议调整后的方案与验收口径

### 7.1 推荐路线：重点片单 + aka 增强

- 以现有验收片单为主，生成带来源的别名表：
  - `source = imdb_akas`：来自本次 aka 数据；
  - `source = manual`：人工补充或确认的译名。
- 中文名筛选：
  - `(region IN ('CN','TW','HK','MO') OR language IN ('cmn','yue','zh'))`
  - 且标题含 CJK 字符。
- 地区优先级建议：
  - CN `imdbDisplay` / `alternative`
  - TW `imdbDisplay` / `alternative`
  - HK 中含中文的 `imdbDisplay` / `alternative`
- 写入前做：
  - 去标点、去空格、大小写归一化；
  - 简繁转换或至少保留原始简体/繁体两套；
  - 对通用片名保留多个候选，不强行唯一映射。
- 验收时明确：
  - 指定验收片单的中文别名命中情况；
  - 中文名反查 `tconst` 的唯一/多候选情况；
  - 非中文标题过滤、噪声 alternative 处理；
  - 覆盖率说明，不宣称全量。

### 7.2 如果坚持全量接入 aka

需要新增以下前置任务，不能直接按原提议验收：

1. 将 `title.akas.tsv.gz` 纳入正式数据下载与校验流程；
2. 构建 `title_alias` 清洗表，过滤中文记录、保留地区/语言/类型/属性；
3. 关联 `title.basics` 获取年份、类型，用于反查消歧；
4. 定义地区优先级和 `imdbDisplay`/`alternative` 取舍规则；
5. 做覆盖率和误匹配评估后，再决定是否进入交付包。

### 7.3 需要组员确认的点

1. 是否接受“**重点影片/验收片单覆盖**”，还是坚持“全量中英对照”？
2. 验收片单是否就是提议中列出的哈利波特、致命魔术、盗梦空间等作品？
3. 是否接受 CN/TW/HK 多地区译名并存，以及按地区优先级选择默认显示名？
4. 是否同意把 `title.akas` 接入列为新增任务，而不是当前已交付数据处理结果的一部分？

---

## 八、证据与文件位置

- 原始 IMDb 下载记录：
  `hw1/task3_data_integration/imdb_enrichment/data/20261031/download_status.json`
- 现有搜索库：
  `hw1/task3_data_integration/imdb_enrichment/data/20261031/title_search.sqlite`
- 全量 enrichment 库：
  `hw1/task3_data_integration/output/imdb_etl_full/enrichment.sqlite`
- 现有交付包：
  `hw1/交付数据包_20261202/电影数据交付包.sqlite`
- 项目报告中的限制说明：
  `hw1/维护记录/20261104整理/历史交付/until_enrichment_20261101/项目报告_截至IMDb补全.md`
- 数据缺口说明：
  `hw1/final_preparation/任务与缺口/下一阶段任务与数据缺口_不提交.md`
- 本次下载的 aka 文件：
  `hw1/task3_data_integration/imdb_enrichment/data/20261031/title.akas.tsv.gz`
- 本次调研临时分析库：
  本机临时目录下的 `akas_cn.sqlite`（不提交）

---

**一句话总结：**
`title.akas` 确实能补出主流影片的大陆/台湾/香港中文译名，足以支撑重点片单的中英别名查询和验收样例；但原处理流程没有接入它，且它的全库覆盖很低。建议把提议从“用 aka 全量补齐译名”调整为“新增 aka 接入与清洗，面向指定片单构建可追溯的多地区别名表”，不要按全量覆盖验收。
