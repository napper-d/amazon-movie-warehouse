# Task 1 Pentaho 初步操作指引

> 适用目标：使用 Pentaho Data Integration（PDI/Spoon）完成全量评论抽取。
>
> 当前环境检查结果：
> - 已安装 Java 17（Temurin）。
> - 当前 PATH 中未发现 `spoon.bat`、`pan.bat`、`kitchen.bat`，因此需要先安装或解压 Pentaho Data Integration。
> - 原始文件为 `movies.txt.gz`，约 3.09 GiB。
>
> 先不要直接对全量文件反复试错。按“1,000 条样本 -> 100,000 条样本 -> 全量”的顺序推进。

## 1. Task 1 要完成什么

Task 1 的目标不是简单把文件打开，而是把压缩包中的非标准文本格式稳定地转换成一条评论一行的结构化数据。

输入格式如下：

```text
product/productId: B003AI2VGA
review/userId: A141HP4LYPWMSR
review/profileName: Brian E. Erland "Rainbow Sphinx"
review/helpfulness: 7/7
review/score: 3.0
review/time: 1182729600
review/summary: "There Is So Much Darkness Now ~ Come For The Miracle"
review/text: Synopsis: ...

product/productId: ...
```

关键点：

- 一条评论由多个字段行组成，记录之间用空行分隔。
- `review/text` 可能很长，也可能包含 HTML、冒号和换行。
- 不能简单按冒号切分整条记录，因为评论正文中也有冒号。
- 必须处理全量评论，不能只处理抽样数据。
- 必须保留原始文本和可追踪的来源定位。
- 最终核对目标为 7,911,684 条评论、253,059 个不同产品、889,176 个用户。

Task 1 的推荐输出是：

1. `staging.review_raw`：一条评论一行，保留原始字段和清洗后字段。
2. `staging.reviewer_stage`：按 `reviewer_id` 去重的用户暂存数据。
3. 评论总数、不同产品数、不同用户数及异常数统计。
4. 解析错误或缺失关键字段的记录清单。

## 2. 安装 Pentaho Data Integration

### 2.1 先确认课程版本

课程 PPT 或教师指定的 Pentaho 版本优先。下面步骤适用于常见的 PDI 9.x/10.x Spoon 界面，步骤名称基本一致。

### 2.2 安装位置

建议将 PDI 解压到不含中文和空格的路径，例如：

```text
C:\Pentaho\data-integration
```

不要将整个项目复制到 `C:\Program Files` 下。PDI 运行时需要写入日志和临时文件。

### 2.3 Java 设置

当前机器已有 Java 17。较新的 PDI 版本可以直接使用；如果课程指定的是较旧版本，应按课程版本要求安装对应的 Java 11 或 Java 8，并设置：

```text
PENTAHO_JAVA_HOME=C:\Program Files\Eclipse Adoptium\jdk-17.0.20.101-hotspot
```

具体路径以本机实际 Java 安装路径为准。

### 2.4 启动 Spoon

进入 PDI 目录，运行：

```text
Spoon.bat
```

首次启动后确认：

- 能看到 `View`、`Design`、`Transformation`、`Job` 等界面。
- 左侧 `Design` 面板能看到 `Input`、`Output`、`Transform`、`Scripting` 等分类。
- 如果启动失败，先检查 `PENTAHO_JAVA_HOME` 和 `spoon.bat` 的日志。

## 3. 建立 Task 1 工作目录

建议在当前作业目录下建立：

```text
task1_pentaho/
  transformations/
  sql/
  output/
  logs/
  udjc/
```

本指引已经准备了两个辅助文件：

- `task1_pentaho/udjc/ParseAmazonReviews.udjc`
- `task1_pentaho/sql/01_create_staging.sql`
- `task1_pentaho/sql/02_task1_checks.sql`

## 4. 第一阶段：只跑 1,000 条评论

这一阶段的目标是验证解析逻辑，不写入数据库，不处理全量。

### 4.1 新建转换

在 Spoon 中选择：

```text
File -> New -> Transformation
```

保存为：

```text
task1_pentaho/transformations/t1_parse_reviews_sample.ktr
```

### 4.2 添加 Generate Rows

从 `Input` 分类拖入 `Generate Rows`：

- 步骤名称：`gen_one_row`
- 限制：`1`
- 不添加字段

这个步骤只负责产生一行输入，用来触发后面的 Java 步骤。真正的评论数据由 Java 步骤直接读取 gzip 文件。

### 4.3 添加 User Defined Java Class

从 `Scripting` 分类拖入 `User Defined Java Class`，连接 `gen_one_row -> User Defined Java Class`。

步骤名称建议：

```text
parse_reviews_gz
```

#### Fields 页签

按下面顺序添加输出字段，名称必须完全一致：

| 字段名 | 类型 |
| --- | --- |
| `source_row_num` | Integer |
| `product_id` | String |
| `reviewer_id` | String |
| `profile_name` | String |
| `helpfulness_raw` | String |
| `helpfulness_numerator` | Integer |
| `helpfulness_denominator` | Integer |
| `review_score` | Number |
| `review_time_epoch` | Integer |
| `review_summary` | String |
| `review_text` | String |
| `record_status` | String |
| `error_message` | String |

#### Code 页签

打开：

```text
task1_pentaho/udjc/ParseAmazonReviews.udjc
```

将其中的全部代码复制到 UDJC 的代码区域。该文件是 PDI 代码片段，不是独立 Java 类，不要额外添加 `public class ...` 外壳。

如果 UDJC 报错 `Unknown variable or type "reader"`，说明当前 PDI 版本的代码编译器不接受 `try-with-resources` 写法。请确认使用的是最新版 `ParseAmazonReviews.udjc`，其中已经改为传统 `try/finally`，不需要重新配置字段。

如果 UDJC 报错 `A method named "append" is not declared...`，说明当前编译器不能推断 `record.get(currentKey).append(...)` 这类泛型链式调用。最新版文件已经改为先取得 `StringBuilder` 局部变量，再调用 `append`。

如果 UDJC 报错 `Assignment conversion not possible from type "java.lang.Object" to type "java.lang.StringBuilder"`，说明当前编译器没有正确处理 `Map.get()` 的泛型返回值。最新版文件已经加入显式 `(StringBuilder)` 类型转换。

在代码中先确认这两个默认值：

```java
String filePath = getVariable("RAW_FILE",
    "D:\\000folder\\000lessons\\数据存储与管理\\hw1\\movies.txt.gz");
long maxRecords = parseLong(getVariable("MAX_RECORDS", "1000"), 1000L);
```

第一次运行时：

- `RAW_FILE` 使用 `movies.txt.gz` 的绝对路径。
- `MAX_RECORDS` 保持 `1000`。

以后跑全量时再把默认值改为：

```java
long maxRecords = parseLong(getVariable("MAX_RECORDS", "0"), 0L);
```

`0` 表示不限制记录数。

### 4.4 添加文本输出

从 `Output` 分类拖入 `Text file output`，连接：

```text
parse_reviews_gz -> Text file output
```

设置：

- 文件名：`task1_pentaho/output/reviews_sample_1000.csv`
- 扩展名：`csv`
- 分隔符：逗号或制表符均可，建议制表符
- 编码：UTF-8
- 头部行：勾选
- 字段：使用上一步输出字段
- 对 `review_text` 和 `review_summary` 使用文本类型

### 4.5 运行并检查

点击 `Run`，然后检查：

- 输出文件是否存在。
- 是否约 1,000 条记录。
- `product_id` 是否正确。
- `review_summary` 是否保留引号。
- `review_text` 是否保留 HTML 和冒号。
- `helpfulness_numerator`、`helpfulness_denominator` 是否正确。
- `review_time_epoch` 是否为整数。
- 关键字段缺失的记录是否标记为 `QUARANTINE`，而不是消失。

如果这 1,000 条能够正确解析，再进入数据库阶段。

## 5. 第二阶段：100,000 条压力测试

把代码中的默认值改为：

```java
long maxRecords = parseLong(getVariable("MAX_RECORDS", "100000"), 100000L);
```

保持输出为 CSV，再运行一次。

这一阶段主要检查：

- 是否存在内存持续增长。
- 多行 `review/text` 是否被错误截断。
- 空行是否被错误地附加到正文。
- 记录编号是否连续。
- 运行速度是否可接受。

不要在这一步同时调试数据库连接和解析器。先把解析器稳定下来。

## 6. 第三阶段：建立 PostgreSQL staging 表

### 6.1 执行建表脚本

使用 PostgreSQL 或课程指定的数据库，执行：

```text
task1_pentaho/sql/01_create_staging.sql
```

这个脚本只负责建立：

- `staging.review_raw`
- `staging.reviewer_stage`

全量加载完成后，再执行：

```text
task1_pentaho/sql/02_task1_checks.sql
```

第二个脚本会生成用户暂存数据和 Task 1 验收统计。

### 6.2 在 Spoon 中建立数据库连接

在 Spoon 中选择：

```text
View -> Database Connections -> New
```

填写：

- Connection name：`hw1_postgres`
- Connection type：`PostgreSQL`
- Host name：`localhost`
- Database name：作业数据库名
- Port：`5432`
- User name：数据库用户名
- Password：数据库密码

点击 `Test` 确认连接成功。不要把真实密码提交到版本控制。

### 6.3 添加 Table Output

在样本转换中，把最后的 `Text file output` 替换或复制为：

```text
parse_reviews_gz -> Table output
```

设置：

- Connection：`hw1_postgres`
- Target schema：`staging`
- Target table：`review_raw`
- 勾选 `Specify database fields`
- 按 UDJC 输出字段顺序映射到表字段
- Commit size：建议先设为 `5000`
- 勾选 `Use batch updates`，如果当前数据库和驱动支持

先用 `MAX_RECORDS=1000` 运行，确认数据库中有 1,000 条记录，再改为 100,000。

## 7. 第四阶段：全量运行

全量运行前确认：

- 1,000 条和 100,000 条测试均通过。
- PostgreSQL 目标库有足够空间。建议至少预留数十 GB，具体取决于数据库索引和文本字段。
- PDI 使用流式读取，不需要把 3.09 GiB 文件全部载入内存。
- 日志目录可写。
- 不要在运行中反复启动多个 Spoon 实例。

将代码改为：

```java
long maxRecords = parseLong(getVariable("MAX_RECORDS", "0"), 0L);
```

将 Table output 的 Commit size 调整为 `10000` 或数据库测试后较稳定的值，然后执行全量转换。

建议同时记录：

- 开始时间
- 结束时间
- PDI 版本
- Java 版本
- 输入文件路径和文件大小
- 输出行数
- 数据库连接名称
- 运行日志路径

## 8. Task 1 结果核对

在数据库中执行：

```sql
SELECT
    COUNT(*) AS review_count,
    COUNT(DISTINCT product_id) AS product_count,
    COUNT(DISTINCT reviewer_id) AS user_count
FROM staging.review_raw;
```

目标值：

| 指标 | 目标 |
| --- | ---: |
| `review_count` | 7,911,684 |
| `product_count` | 253,059 |
| `user_count` | 889,176 |

如果数字不一致，不要直接修改结果。应按以下顺序排查：

1. 原始 gzip 文件是否完整。
2. 是否有记录被 UDJC 跳过。
3. `reviewer_id` 是否被错误截断。
4. `product_id` 是否包含空格或大小写差异。
5. 是否存在空 `productId` 或空 `userId`。
6. 目标值是否分别指原始记录数、不同产品和不同用户，需与教师确认。

## 9. 推荐的 Pentaho 文件结构

完成 Task 1 后，建议至少保留：

```text
task1_pentaho/
  transformations/
    t1_parse_reviews_sample.ktr
    t1_parse_reviews_full.ktr
    t1_quality_counts.ktr
  jobs/
    job_task1.kjb
  udjc/
    ParseAmazonReviews.udjc
  sql/
    01_create_staging.sql
    02_task1_checks.sql
  output/
  logs/
```

后续可以把转换放进一个 Job：

```text
Start -> t1_parse_reviews_full -> t1_quality_counts -> Success
```

## 10. 你现在应该先做的 5 件事

1. 确认课程要求的 Pentaho 版本。
2. 安装或解压 PDI 到 `C:\Pentaho\data-integration`。
3. 启动 `Spoon.bat`，新建转换并保存到 `task1_pentaho/transformations`。
4. 按本指引建立 `Generate Rows -> User Defined Java Class -> Text file output`，先用 `MAX_RECORDS=1000`。
5. 把第一次运行的结果和报错信息发给我，我继续帮你修正 UDJC 字段、PDI 步骤或数据库连接。

## 11. 常见问题

### 问题 1：PDI 能否直接读取 gzip？

本方案不依赖 PDI 的文本输入压缩选项。UDJC 使用 Java 的 `GZIPInputStream` 直接读取 `movies.txt.gz`，因此不需要先把 3.09 GiB 文件完整解压。

### 问题 2：为什么需要 Generate Rows？

UDJC 是转换步骤，先用 `Generate Rows` 产生一行输入，可以确保步骤被触发。真正的数据读取和输出由 UDJC 完成。

### 问题 3：为什么不能直接把 ASIN 当主键？

Task 1 中 ASIN 是产品标识，不是最终电影主实体标识。后续 Task 3 至 Task 5 还要处理版本、电影合并和人物实体，因此这里只保留 `product_id`，不要把它当成最终 `movie_id`。

### 问题 4：为什么先输出 CSV？

CSV 阶段只验证解析器和字段类型。解析稳定后再接数据库，可以避免同时排查解析错误、JDBC 驱动、事务和表结构问题。

### 问题 5：全量运行很慢怎么办？

先测量 100,000 条的平均耗时，再估算全量时间。不要通过增加过多并发来解决单文件流式解析问题；瓶颈通常可能在数据库写入、文本大小或磁盘 I/O。先用批提交和日志定位瓶颈。
