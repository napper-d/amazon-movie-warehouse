# golden

抽样库上的标准结果，由 `scripts/generate_golden.py` 生成。

- 文件格式：查询 ID、数据集版本、参数、列名、行数与 rows。
- B01–B04 默认参数见 `../queries.yaml`。
- B03 同时保留 `B03.json`（month）与 `B03.quarter.json`（quarter）。
- golden 只用于语义校验；全量基准结果由 runner 写入 `bench/results/`。

重新生成：

```bash
python scripts/make_sample.py
python scripts/generate_golden.py
```
