# bench

| 路径 | 内容 |
| --- | --- |
| `catalog/queries.yaml` | 查询目录（机器可读） |
| `catalog/reference/` | SQLite 参考 SQL |
| `catalog/golden/` | 抽样库上的样例结果 |
| `base_adapter.py` | 适配器基类与 JSON Lines 服务循环 |
| `runner.py` | 批量执行、计时与结果归档 |
| `compare.py` | 三库结果对比与汇总 |
| `results/` | 运行结果，不手工修改 |

适配器实现位于 `warehouse/<store>/adapter.py`。

## B01–B04 当前状态

- 查询契约已补全：参数、输出列、排序与口径见 `catalog/queries.yaml`。
- 参考 SQL 已写入 `catalog/reference/B01.sql`–`B04.sql`。
- 抽样库上的 golden 已生成：`catalog/golden/B01.json`–`B04.json`，B03 另有季度版本。
- 生成方式：

```bash
python scripts/make_sample.py
python scripts/generate_golden.py
```

golden 只是抽样库上的标准答案；全量基准结果由 runner 写入 `results/`。
