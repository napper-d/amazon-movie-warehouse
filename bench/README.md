# bench

| 路径 | 内容 |
| --- | --- |
| `catalog/queries.yaml` | 查询目录（机器可读） |
| `catalog/reference/` | SQLite 参考 SQL |
| `catalog/golden/` | 抽样库上的样例结果 |
| `catalog.py` | 查询目录解析与参数校验 |
| `base_adapter.py` | 适配器基类与 JSON Lines 服务循环 |
| `reference_adapter.py` | R1 的 SQLite 参考适配器 |
| `runner.py` | 批量执行、计时与结果归档 |
| `compare.py` | 结果规范化、哈希与 golden 对比 |
| `results/` | 运行结果，不手工修改 |

适配器实现位于 `warehouse/<store>/adapter.py`。

## B01–B14、S01–S03 当前状态

查询分两层：核心对比集（B01、B02、B05、B06、B07、B08、B09、B11）三库必做；特色集按存储优势分配，见 `docs/02` 第 3 节。`queries.yaml` 用 `tier` 和 `stores` 标记。

- 查询契约已补全：参数、输出列、排序与口径见 `catalog/queries.yaml`。
- 参考 SQL 已写入 `catalog/reference/`，覆盖 B01–B14 与 S01–S03。
- 抽样库上的 golden 已生成：`catalog/golden/`，B03 另有季度版本，B14 另有 `Rocky` 多实体变体。
- 生成方式：

```bash
python scripts/make_sample.py
python scripts/generate_golden.py
```

golden 只是抽样库上的标准答案；全量基准结果由 runner 写入 `results/`。

## B01 最小闭环

`bench/reference_adapter.py` 是 R1 的 SQLite 参考适配器，用于验证协议、runner 和结果归档；它不是 R2 的关系型数仓实现。

跑通 B01：

```bash
python bench/runner.py \
  --query B01 \
  --engine sqlite-reference \
  --adapter bench/reference_adapter.py \
  --db data/sample.sqlite \
  --dataset-version 20261202-sample \
  --golden bench/catalog/golden/B01.json
```

单次调试适配器：

```bash
python bench/reference_adapter.py \
  --once \
  --query B01 \
  --db data/sample.sqlite
```

产物：

- `bench/results/20261202-sample/sqlite-reference/B01.json`
- `bench/results/20261202-sample/summary.csv`

抽样结果当前不提交，`bench/results/` 仍按 `.gitignore` 忽略。全量运行使用 `--dataset-version 20261202`，不会覆盖抽样结果。

`--params` 可传 JSON 字符串或 JSON 文件；`--no-golden` 跳过 golden 对比；`--runs`、`--warmup`、`--timeout` 可覆盖默认的 5 次、1 次和 600 秒。
