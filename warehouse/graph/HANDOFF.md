# R4 交接与联合验收清单

版本为 20261202。图仓本地复验日期为 2026 年 12 月 9 日。以下内容供小组集成时使用，尚未完成三库联调。

## R1 可直接调用的接口

从仓库根目录执行 python warehouse/graph/adapter.py --serve，保持进程存活。每行发送一个 UTF-8 JSON 对象并读取一行响应。查询成功取 ok、rows、row_count、engine_ms、engine_version；失败取 error.code 和 error.message，不能只看进程返回码。下列预期均针对全量库。

| 请求 | 验收条件 |
|---|---|
| `{"query_id":"B01","params":{}}` | 120 行，列为 year、entity_count |
| `{"query_id":"B10","params":{"top_n":1}}` | Joseph Kane 和 Roy Rogers 合作 41 部 |
| `{"query_id":"S01","params":{"entity_id":null,"tconst":"tt0036474"}}` | E0307554066，评论数 0，均分 null，前端不得显示为零分 |
| `{"query_id":"S01","params":{"tconst":"tt9425846"}}` | E0570088933，评论数 3，均分 5.0 |
| `{"query_id":"S01","params":{"tconst":"tt_NOT_FOUND"}}` | ok 为 true，返回空数组，界面清空上次结果 |
| `{"query_id":"G03","params":{"genre_id":"G_DRAMA","strict":true,"top_n":1}}` | 三人姓名均显示，评论总数 864，仅在图库扩展入口使用 |
| `{"query_id":"B01","params":{"bogus":1}}` | ok 为 false，随后再查 B01 仍能成功 |

R4 优先解析非空 tconst，解决共享 runner 自动带入默认 entity_id 的歧义。R1 在界面应让两个编号互斥，使用 tconst 时将 entity_id 置 null。共同的查询目录和标准答案均未修改。G03 仅作为图库扩展，保持 S02 的二人结果和列定义。演示页的 render(rows,q) 使用文本节点绘制结果和前八组条形图，序列化数组见 S01 的 genres、directors、cast 三列。

## 联合验收的待办

1. R1 在同一版本、同一参数下调用 R2、R3、R4 的 8 条核心查询。核对行数和规范化结果哈希，差异记录到治理台账。图仓哈希位于 quality/acceptance.json 的 full 下。SQLite 参考结果仅供校验。
2. 三库界面展示参数、实际结果、毫秒数、同一标尺的耗时图及失败状态。只实现图库的查询应明确其他库不参与。不可用静态示例或 0 ms 填充。
3. 组内报告对比使用同一台机器或注明硬件差异，预热 1 次后正式运行 5 次。记录 engine_ms 和 wall_ms，按中位数比较。组长统稿时补齐姓名、分工比例、总查询数及常见查询的计算口径。
4. R1 统一决定是否保留 tvMovie。当前按组内电影标签统计，含 4,253 个 tvMovie 实体。R3 需把按评论日期聚合与按作品上映日期聚合分开说明。R2 的 B14 按标题包含 Harry Potter 逐实体列出，不能区分系列正片与衍生版本，需复核正片清单和页面归并；代表性作品可先检查 tt0241527。
5. 本地核验完成后由组员共同确认三个引擎的表现、报告和演示。当前没有向外部推送、发起 PR 或代表其他成员确认结果。

## 答辩演示建议

先展示 S01 默认结果，再输入 tt0036474 演示无评论作品。切换 B10 观察首组合作 41 次，将阈值改成 1 解释为何回到原始演职关系。最后比较 S02 与 G03 的剧情类排名，指出演员组合的关注度取共同作品评论数。优化图采用独立五轮实验的中位数，不能用现场单次耗时代替。
