# data

数据包不入库。本目录保留 manifest、数据说明与生成脚本。

- 数据包：路径由环境变量 `MOVIE_DATA_DB` 指定（2.29 GB，位于本仓库之外）
- SHA-256：`02289c6087519658fcf04b380589f92636dde0115a9860cc5cfe9dd7f875c5c4`
- 上游版本：v8 分类 20261130、电影关系库 20261201、评论清洗 v2_full
- 抽样库：路径由 `SAMPLE_DB` 指定，默认 `sample.sqlite`，由 `scripts/make_sample.py` 生成，不提交
- manifest：`manifest.example.json`，发布时复制为 `manifest.json`

配置方式见仓库根目录 README 的“配置”一节。行数以交付包同目录的 `校验信息.json` 为准。
