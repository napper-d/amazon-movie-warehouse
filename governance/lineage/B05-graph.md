# B05 · Neo4j 片名查询血缘

## 从检索词到指标

共享快照 `20261202` 的 `entity.entity_id` 标识作品，`tconst` 用于校验已有 IMDb 编号。`extended/full/title_lookup.csv` 由项目自编搜索词和 IMDb 地区片名筛选得到。R4 按既定成品表导入，未更改原作品归并。

| 数据来源 | 图中对应位置 | 查询用途 |
|---|---|---|
| `normalized_title` | `TitleAlias.normalized_title`，唯一约束 `title_alias_key` | 规范化别名精确匹配 |
| `entity_id` | `Entity.entity_id` | 组成 `(TitleAlias)-[:ALIAS_OF]->(Entity)`，同名时保留多条边 |
| `alias_title, tconst, source` | `ALIAS_OF` 的属性 | 保留对应作品的代表写法、编号和来源，支持回查 |
| `entity.display_title` | `Entity.display_title` 及派生 `title_key` | 输出原始片名，英文按 ASCII 大小写不敏感的字面子串匹配 |
| `entity.year, entity.size` | `Entity.year, Entity.size` | 输出年份和版本数 |
| `entity_product` | `(Product)-[:BELONGS_TO]->(Entity)` | 统计商品页 |
| `review` | `(Reviewer)-[:REVIEWED]->(Product)` | 逐商品统计评论边，不按评论人去重 |

首次装载校验 SHA-256 和全量实例，回读后核对每个键、实体编号和边属性。人员节点与人物别名 `Alias` 仍由 `HAS_ALIAS` 连接。完整地区和类型证据可通过检索键、作品 ID 回查本地 `entity_title_alias.csv`。该证据表包含多条来源记录，不参与统计。

## 例子与边界

输入“致命魔术”，原名路使用 `Entity.title_key CONTAINS $title_term`，别名路用 `TitleAlias.normalized_title = $alias_key`。在本次图中原名路返回 0 行，别名路通过索引和一条 `ALIAS_OF` 边命中 `EB000L212HC`。两路 `UNION` 按节点去重，再按评论数降序、商品数降序、作品 ID 升序排列并取前 N 条。唯一的 `Entity.entity_id` 保证一个实体只输出一次。

~~~cypher
MATCH (a:TitleAlias {normalized_title:'致命魔术'})-[r:ALIAS_OF]->(e:Entity)
      <-[:BELONGS_TO]-(p:Product)
RETURN a.normalized_title AS keyword, r.source AS source, e.entity_id AS entity_id,
       e.display_title AS title, p.asin AS asin,
       COUNT { (p)<-[:REVIEWED]-(:Reviewer) } AS reviews
ORDER BY asin
~~~

结果为 The Prestige，`B000L212HC` 有 0 条评论，`B000LC55F2` 有 497 条评论。两个页面都计入商品数。每个商品的评论用相关子查询统计，避免遗漏无评论的页面。该例选中的来源为 `manual`。另查“罗马假日”可核验扩展版新增的 IMDb 映射。

“哈利波特”在 `series_keyword.csv` 中先转成 Harry Potter，命中作品原始标题中的系列词。商品、合集和纪录片均可能出现在结果中。输入一部电影的完整中文别名时只处理该别名所连接的实体。部分译名仍未收录，系统不做通用翻译或自动跨实体合并。

- [接入、演示及验收步骤](../../warehouse/graph/TITLE_SEARCH.md)
- [主查询](../../warehouse/graph/queries/B05.cypher) 与 [商品路径查询](../../warehouse/graph/queries/B05_lineage.cypher)
- [本次验收摘要](../../warehouse/graph/quality/b05_9169.json)

Information courtesy of IMDb (https://www.imdb.com). Used with permission.
