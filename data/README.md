# data

数据包不入库。本目录保留 manifest、数据说明与生成脚本。

- 数据包：路径由环境变量 `MOVIE_DATA_DB` 指定（2.29 GiB，位于本仓库之外）
- SHA-256：`9deb675a6f3d0bb60caf8b21e43f49e30ef87fae182e671b0ff38613e8f30414`
- 上游版本：v8 分类 20261130、电影关系库 20261201、评论清洗 v2_full
- manifest：`manifest.json` 是当前基线；`manifest.example.json` 是模板
- 下载与校验：`DOWNLOAD.md`；运行 `python scripts/verify_package.py`
- 只读约束：禁止对交付包执行 `ANALYZE`、`VACUUM`、`CREATE INDEX`、`INSERT/UPDATE/DELETE`；抽样与 golden 一律只读挂载
- 抽样库：路径由 `SAMPLE_DB` 指定，默认 `sample.sqlite`，由 `scripts/make_sample.py` 生成，不提交

配置方式见仓库根目录 README 的“配置”一节。行数以 `manifest.json` 与交付包同目录的 `校验信息.json` 为准。
