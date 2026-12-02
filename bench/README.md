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
