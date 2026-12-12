# reference

SQLite 参考 SQL。参数使用命名占位符，例如 `:year_from`、`:year_to`、`:year`、`:granularity`。

- 参考 SQL 只保证语义正确，不追求性能。
- 在抽样库上执行后生成 `../golden/<query_id>.json`。
- 三库实现可以改写 SQL，但输出列名、排序与口径必须与 `../queries.yaml` 一致。

当前覆盖 B01–B14、S01–S03。

```bash
python scripts/generate_golden.py --queries B01 B10 S01
```
