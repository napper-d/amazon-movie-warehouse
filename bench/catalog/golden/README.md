# golden

抽样库上的标准结果，由 `scripts/generate_golden.py` 生成。

- 文件格式：查询 ID、数据集版本、参数、列名、行数与 rows。
- 抽样 golden 使用 `dataset_version: <源版本>-sample`，并记录 `source_dataset_version`、`dataset_scope: sample`、`source_db`。
- B01–B14、S01–S03 默认参数见 `../queries.yaml`。
- B03 同时保留 `B03.json`（month）与 `B03.quarter.json`（quarter）。
- B14 同时保留 `B14.json`（Harry Potter）与 `B14.series.json`（Rocky，多实体排序）。
- golden 只用于语义校验；全量基准结果由 runner 写入 `bench/results/`。

重新生成：

```bash
python scripts/make_sample.py
python scripts/generate_golden.py
```
