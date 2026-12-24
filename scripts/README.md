# scripts

| 脚本 | 用途 |
| --- | --- |
| `config.py` | 读取 `.env` 与环境变量，统一解析路径 |
| `verify_package.py` | 校验交付包大小、SHA-256、quick_check 与行数 |
| `make_sample.py` | 生成抽样库与抽样实体清单 |
| `generate_golden.py` | 在抽样库上执行参考 SQL，生成 B01–B14、S01–S03 的 golden |
| `validate_counts.py` | 对照 manifest 校验各库装载行数 |
| `check_workbench.py` | 按查询契约默认参数比较本机 8787 桥接的三库结果（默认后端 26 项） |
| `package_submission.py` | 生成提交包 |

脚本可重复执行；大文件输出到 `data/`，不提交。

路径通过环境变量配置，先复制仓库根目录的 `.env.example` 为 `.env` 并填写 `MOVIE_DATA_DB`。优先级为命令行参数 > 环境变量 > 仓库默认值。

```bash
cp .env.example .env
python scripts/verify_package.py
python scripts/make_sample.py
python scripts/generate_golden.py
```

`make_sample.py` 只读挂载交付包，并且只对目标抽样库执行 `ANALYZE main`；交付包本身不会被写入。

`make_sample.py` 可显式覆盖路径：

```bash
python scripts/make_sample.py --source /path/to/电影数据交付包.sqlite
python scripts/generate_golden.py --db data/sample.sqlite
```

抽样 golden 的 `dataset_version` 使用 `<源版本>-sample`，并记录 `source_dataset_version`、`dataset_scope` 与 `source_db`。

## 行数校验

各库装载完成后输出 `warehouse/<store>/quality/counts.json`，模板见
`warehouse/<store>/quality/counts.example.json`：

```json
{
  "engine": "relational",
  "dataset_version": "20261202",
  "tables": {
    "product": 253059,
    "review": 1916021,
    "entity": 109402
  }
}
```

也可以直接使用 `quality_report.json` 的 `tables` 结构（读取每张表的 `rows`），模板见
`warehouse/<store>/quality/quality_report.example.json`。字段与检查项见 `docs/05_数据治理.md`。
然后运行：

```bash
python scripts/validate_counts.py --engine relational
python scripts/validate_counts.py --engine distributed --counts path/to/counts.json
```

本地抽样库可以直接查：

```bash
python scripts/validate_counts.py --db data/sample.sqlite
```

注意：抽样库的行数小于全量 manifest，`--db data/sample.sqlite` 会显示差异并以非零码退出，这是预期行为；它只用于确认脚本能正确读取行数。
