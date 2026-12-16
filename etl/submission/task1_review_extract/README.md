# Task1 评论抽取与批次恢复

从启动入口/启动.cmd进入，选项1使用正式staging.review_raw恢复入口。run-resumable.ps1默认Schema=staging、InputLimit=0，调用Python协调器校验来源并启动PDI转换；解析与每5,000行批量装载仍由PDI完成。

已提交且连续的source_row_num前缀构成检查点，恢复时跳过该前缀的输出。source_binding保存源文件和解析版本及完整记录数，review_source_identity视图提供“源文件SHA-256:记录号”组成的稳定来源ID；不向原始评论表增加或重写业务字段。完整数据再次运行时直接返回，不启动解析。

```powershell
.\task1_review_extract\run-resumable.ps1
```

同一入口既可用于空库首次装载，也可恢复已有绑定。首次装载创建原始表和用户汇总表；完整装载后生成用户汇总。原始表已有数据但未绑定时会拒绝自动接管；对本项目已核对的旧全量数据，通过一次显式--adopt-existing登记绑定，之后正常入口即可使用。不使用truncate或DROP，不自动替换数据。

源文件、解析器或转换指纹改变时拒绝混入已有运行，需明确规划新版本。gzip恢复仍需顺序解压前缀，但不会重复写入已提交记录。Python复用task2_page_collection/scrapy/.venv和该task的.env配置；Java及PDI路径由参数指定。运行时保持作业窗口打开。

验证或演示可显式指定-Schema task1_resume_demo -InputLimit 20000，与正式表隔离。TEST_FAIL_AFTER及kill-at仅供隔离schema故障测试，正式staging禁止故障注入。历史刷新转换t1_parse_reviews_sample.ktr保留作参考，不作为正常恢复入口。
