> 当前统一入口：本目录下 `启动入口/启动.cmd`。文中旧CMD入口已由菜单替代。

# 人物规则更新 ETL v2

> 入口位置更新（2026-11-04）：文中根目录CMD现统一位于项目的“启动入口”文件夹；双击其中同名文件。脚本与检查点位置保持不变。


正式流程是：已有补全 → 原电影/人物合并 Kitchen 作业 → `person_rule_update.kjb` → 新版人物结果库。
旧基线作业及其清单保持冻结；新增阶段同时用于从头复现和已有结果更新。两条入口调用相同规则模块 `tools/person_identity_rules.py`，不是事后手改结果。

## 当前全量入口

在项目根目录双击 **启动全量人物规则更新.cmd**。

另双击项目根目录 **查看人物规则更新进度.cmd**，每5秒只读刷新累计配对数、建议数、通过簇检查数、保留复核数及最近提交时间。可安全关闭监控窗口，原作业窗口须保持打开。初始化采用事务提交，完成前配对进度保持0；检查点本身不证明进程仍存活。
监控还显示本次刷新提交速率、近一分钟平均速率及预计剩余时间。速率按已提交配对计算，不足一分钟时按实际采样时长计算；初始化及近期无新增提交时不估算剩余时间。

- 基线：`output/entity_merge_full/integration.sqlite`，以只读方式打开。
- 新结果：`output/entity_merge_person_v2_full/integration.sqlite`。
- 运行日志：新结果目录中的 `kitchen_person_update_*.log` 和 `.stderr.log`。
- 完成及计数：同目录 `summary.json`，要求 `quality_ok=true`、`state.complete=1`。
- 必须保持双击打开的作业窗口。自动防睡眠仅防止自动睡眠；没有验证关闭 Codex 后由 Codex 启动的进程持续运行能力。本入口应由用户双击启动。
- 关闭作业窗口会中断计算；重新双击同一入口继续已提交检查点。不删除结果库、WAL/SHM 或清单。

仅检查前提、不执行更新：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\task3_data_integration\run-person-rule-update.ps1 -CheckOnly
```

## 从头复现

在已有补全结果的前提下，双击 **从头运行合并ETL_v2.cmd**。
此入口按顺序运行原 `run-merge-kitchen.ps1`（input、movie、person 三阶段）及新增 `run-person-rule-update.ps1`。
若基线已完成，沿用其检查点；若从空基线目录开始，则先完成原三个阶段，随后运行完全相同的人物规则更新阶段。

## 规则、版本与落库

姓名 Jaro-Winkler ≥ 0.97、不同建议作品、没有姓氏冲突、双方当前角色署名唯一对应同一 IMDb 人物标识、上游匹配有效且无警告时，允许新增合并建议。原有组织署名、簇级复核不被覆盖。
当前规则版本为 `person-cross-work-unique-nconst-v2-no-component-veto`。配对本身通过上述条件即执行合并，不再附加整个人物簇每个成员都必须有完整身份依据的否决条件。跨职业和动物演员均可判断。此规则会沿现有分组传播合并，组内其他缺依据成员也会随组保留。

每批在同一事务内写入决策修订、人物分组、别名、参演关系、旧新人物ID映射及检查点。批次失败整体回滚；提交后重启不重复装载。
`decision_revision` 保存旧判定完整数据、建议、最终处理、断言ID和规则版本；`update_run` 保存源绑定及代码散列；`update_batch` 保存批次提交；`person_redirect` 保存原人物ID到新人物ID。
一般规则或源变化时拒绝混入旧检查点。针对本次 v1 到 v2 的受控迁移，正式 `run` 阶段会校验冻结的旧代码、源绑定与已完成状态，仅重放此前被簇检查阻挡的建议；在同一事务中更新决策、分组、关系和迁移检查点。`rule_migration` 保留旧新签名及迁移前计数，`decision_revision_history` 保留被修改的旧修订。旧代码归档在 `tools/person_rules_archive/v1`。这不是跳过版本检查或无记录地覆盖清单。迁移完成后同一启动入口重复执行不会再次合并。

## 查询新版整合结果

新库完整保存人物、别名、人物分组和参演关系；电影、商品和原始证据继续复用基线库。两库须一起保留。
通过统一只读连接器查询，它会挂接基线，并提供包含修订的 `decision` / `effective_decision` 视图：

```powershell
.\task3_data_integration\.venv-recordlinkage-demo\Scripts\python.exe .\task3_data_integration\tools\open_entity_merge_v2.py --database .\task3_data_integration\output\entity_merge_person_v2_full\integration.sqlite --sql "SELECT count(*) FROM person"
```

## 固定1000对验证

`tests/verify_person_rule_update.py` 从已冻结的1000对建立隔离基线，并带入被抽中人物的完整原有分组与证据。只生成试验库，不对生产库运行更新。
验证共享规则、事务提交前回滚、提交后恢复、重复执行不重复实体/关系、不同批大小结果一致；再由实际 Kitchen 作业执行和核对质量。
结果位于 `output/person_rule_update_verification/verification.json`；实际 Kitchen 验证结果位于其 `kitchen/summary.json`。
抽样测试只证明本范围内的正确性与恢复行为，不代表已验证全量耗时或所有全量合并准确率。

## 取消整簇否决的验证

固定1000对验证：旧结果增量迁移与新版从基线重算的人物表、分组、别名、参演关系、ID重定向及最终配对判定一致；原先131条建议中的1条阻挡也得到处理。验证包括提交前回滚、提交后恢复与重复迁移，报告见 `output/person_rule_update_verification/relax_32fa2752/verification.json`。旧规则历史保留，因此审计记录不要求与从头执行时逐字相同。
