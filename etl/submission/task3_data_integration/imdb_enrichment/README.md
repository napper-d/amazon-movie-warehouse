# IMDb补全资源

本目录是补全与人物辅助匹配的资源目录，算法代码位于../tools，PDI作业位于../etl。

- data/20261031：冻结的IMDb公开表、来源URL及哈希元数据、作品搜索和人物作品关系索引。
- vendor：按requirements-matching.lock.txt安装到项目内的匹配依赖。
- requirements-matching.lock.txt：匹配依赖版本清单。

原始数据与索引是重新匹配和来源核查的输入，应留在工作区。vendor可按依赖清单重建。大型数据、派生索引和vendor由.gitignore排除，不进入源码提交包；提交包只保留依赖清单。本目录不存放演示样本或正式补全结果。

正式补全结果位于../output/imdb_etl_full/enrichment.sqlite；运行入口为../启动入口/启动.cmd。IMDb基础表主要提供年份及主要演职员辅助信息，不据此宣称取得完整上映日期或全体演员。
