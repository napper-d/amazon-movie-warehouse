# scripts

| 脚本 | 用途 |
| --- | --- |
| `config.py` | 读取 `.env` 与环境变量，统一解析路径 |
| `verify_package.py` | 校验交付包大小、SHA-256、quick_check 与行数 |
| `make_sample.py` | 生成抽样库与抽样实体清单 |
| `generate_golden.py` | 在抽样库上执行参考 SQL，生成 B01–B04 的 golden |
| `validate_counts.py` | 对照 manifest 校验行数 |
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
