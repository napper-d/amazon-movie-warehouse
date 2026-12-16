## Task 1 工作总结

### 1. 目标与范围

Task 1 的目标是：

- 读取 `movies.txt.gz` 原始评论数据；
- 在 Pentaho Data Integration 中完成解析、字段拆分和类型转换；
- 对关键字段缺失的记录进行质量标记；
- 将结果写入 PostgreSQL staging 层；
- 通过记录数、产品数和用户数验收解析结果。

### 2. 已完成的技术工作

**数据解析层**

- 使用 `User Defined Java Class` 解析 gzip 文本。
- 支持 Amazon 评论的多字段前缀识别：
  `product/productId`、`review/userId`、`review/profileName`、`review/helpfulness`、`review/score`、`review/time`、`review/summary`、`review/text`。
- 处理空行和跨行文本，保留 HTML、冒号、引号等内容。
- 将 `helpfulness` 拆分为分子和分母。
- 将评分、时间等字段转换为可入库类型。
- 对缺失 `product_id` 或 `reviewer_id` 的记录设置 `QUARANTINE`，其余标记为 `VALID`。

**关键问题修复**

- 修复了 UDJC 动态编译的 `Stack map does not match` 错误。
- 将 PDI `Integer` 字段对应的值改为 `Long`，避免文本输出和数据库写入时的类型错误。
- 将原始文件字符集处理改为 `ISO-8859-1`，避免特殊字符被替换成 `�`。
- 修复 `Table output` 字段映射为空导致的：
  `INSERT INTO staging.review_raw () VALUES ()`。

**PostgreSQL 配置**

- 安装并初始化 PostgreSQL 17.11。
- 数据库：`hw1`
- 作业用户：`hw1_user`
- 端口：`5432`
- 已创建 `staging.review_raw` 和 `staging.reviewer_stage`。
- 已在 Spoon 中配置连接：`hw1_postgres`。
- 提供了启动、停止、状态检查、打开 psql 和运行验收 SQL 的脚本。

**转换文件**

- [t1_parse_reviews_sample.ktr](D:/your-path/hw1/task1_pentaho/transformation/t1_parse_reviews_sample.ktr)
- [ParseAmazonReviews.udjc](D:/your-path/hw1/task1_pentaho/udjc/ParseAmazonReviews.udjc)
- [01_create_staging.sql](D:/your-path/hw1/task1_pentaho/sql/01_create_staging.sql)
- [02_task1_checks.sql](D:/your-path/hw1/task1_pentaho/sql/02_task1_checks.sql)

### 3. 全量运行结果

PDI 全量运行日志：

```text
User defined Java class.0: W=7,911,684, E=0
Table output.0:            W=7,911,684, E=0
```

数据库验收结果：

```text
review_count   = 7,911,684
product_count  = 253,059
user_count     = 889,176

missing_product_id_count  = 0
missing_reviewer_id_count = 0
missing_review_time_count = 0

VALID      = 7,911,684
QUARANTINE = 0
```

这些结果与 `Task1_Pentaho_初步操作指引.md` 中的目标值完全一致。

### 4. 结论

可以认为 **Task 1 已完成**，满足进入后续步骤的条件。

理由：

- 原始数据已经全量解析，没有遗漏记录。
- 关键字段没有缺失。
- 数据库记录数、产品数、用户数与目标值完全一致。
- PDI 运行无错误。
- PostgreSQL staging 表已经建立并成功加载全量数据。

### 5. 进入后续步骤前需要注意

- 当前 `Table output` 的 `Truncate table` 已设为 `Y`。再次全量运行会先清空 `staging.review_raw`，这是符合当前全量加载逻辑的。
- PostgreSQL 是免安装版本，不是 Windows 服务。电脑重启后先运行：
  ```powershell
  .\postgresql\start-postgres.ps1
  ```
- 如果后续任务要基于当前全量数据继续处理，不要再执行 `01_create_staging.sql`，因为它会删除并重建 staging 表。
- 当前 `reviewer_stage` 已经根据全量 `review_raw` 生成，包含 `889,176` 个用户汇总记录。
- 目前 `QUARANTINE` 为 0，说明这份数据中没有缺失 `product_id` 或 `reviewer_id` 的记录；质量标记逻辑仍然保留，但本次全量数据没有触发它。

因此，**Task 1 可以判定为完成，下一步可以进入 Task 2 或后续的数据建模、字段血缘、清洗和规范化阶段。**