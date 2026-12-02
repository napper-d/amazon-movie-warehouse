# scripts

| 脚本 | 用途 |
| --- | --- |
| `make_sample.py` | 生成抽样库与抽样实体清单 |
| `export_parquet.py` | 导出 Parquet 供 Hive 装载 |
| `export_csv.py` | 导出节点与关系 CSV 供 Neo4j 导入 |
| `validate_counts.py` | 对照 manifest 校验行数 |
| `package_submission.py` | 生成提交包 |

脚本可重复执行；大文件输出到 `data/`，不提交。
