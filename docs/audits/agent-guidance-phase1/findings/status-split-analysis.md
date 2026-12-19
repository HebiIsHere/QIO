# `docs/status.md` 拆分与兼容性分析

基线 `7ca389f0506fe84f60d8b94fe630a7404df64c25`。结构统计由 [status_structure_check.py](../scripts/status_structure_check.py) 对冻结文件重算，原始数值见 [status-structure.json](../evidence/status-structure.json)；检查器实现行为来自 [check_docs.py](<../../../../scripts/check_docs.py>) 实读及该文件的 selftest。没有移动或改动任何正式文档。

## 1. 实测量、当前与历史

- [status.md](<../../../../docs/status.md>) 实测 **1,155,029 B**（Git blob 1,148,128 B）、**612,703** Python 字符含换行、**6,901** 行。全部 LF。文件首部是标题与链接，不是文首元数据；首行日期/最后核对结构从第 9–14 行开始，首「最后核对」出现于 **第 12 行**，全文 **136** 处；日期字面量 **470** 次、69 个日期，日期范围至 2026-12-19。`check_last_checked()` 仅取全文**首个**最后核对，再把所有不晚于今天的日期最大值与之比较；第 12 行是首个当前检查点，**第 14 行最终修复轮检查点更新、但顶部首日期仍为同日**，数值相等掩盖可能不同文本状态。拆走后不可随意留下一个旧日期在顶部使检查绿。
- [check_docs.py](<../../../../scripts/check_docs.py#L102-L128>) 的 `MILESTONE_HEADING` 仅匹配行首 `### M/P<number> —`，`STATUS_LINE` 匹配 `- **Status：** <word>` 并取下一枚举。全扫实际：**150** 个里程碑 H3（137 P + 13 M）与 **151** 条 Status 行（101 completed + 40 partial）；现行 dict 仅 **141** 个键。差额是：**9 个编号各出现两次**（18 个重复 H3），其中 **8 次后置 Status 覆盖先值**；2 条 Status 落在当前无法归属的位置；没有「有标题完全缺 Status」的未解析计数（逐字段以 [status-structure.json](../evidence/status-structure.json) 为证）。
  - 9 个重复编号：P73、P112、P114、P115、P116、P117、P118、P119、P120。例如 P73（5742 / 5833 两篇不同对话 v2 与 R9 统一授权）、P112（6505 / 6512 两篇 PM 记录/设置复核）、P114–P120（旧互动底部/发布 vs 模型拆分 M1、模型包、增量更新等）是**不同事件复用同一个里程碑号**。这是否是有意编号还不确定，不能自动重编号或当数据错误改历史。读取器遇到新的里程碑标题重新开始取 Status，故第 6514 行 P112 的 partial 可解析，看到后一个 P112 标题后，第 6531 行的 completed 被丢弃为无 current 的孤儿，不是碰撞覆盖。P73 从 completed 变 partial，P116–P118 由 completed 变 partial，其余 4 个碰撞覆盖同值（见 JSON `collisions` 的 8 项）。
  - 两条孤儿：第 4485 行的 partial 位于第 4483 行 H2 `## P37 — 统一文字卡…`；第 6531 行的 completed 位于重复 P112 H3 与另一个 Status 行之后。原因之一是解析器只认标准 H3 破折号，并在读到一个非里程碑标题或非匹配格式时把当前标题清空。Lead 完成的只是**独立 Python 重算**，没有运行或修改生产检查器，因此结论是静态可预测解析结果和对应数据，而非对仓库现有门禁的实际全量历史验证。
- 最前 P132（第 9 行）completed，`最后核对` 第 12 行讲 A1 原生产 S=`a66a…`、「其后仅测试与文档」；第 14 行讲修复轮最终生产 T=`0efb…`，新修复已发生。Top L14 后出现 R1–R5 修复记录（Git 0efb 是实际生产修改，前一个 d49adaef 是文档），因此第 12 行的“其后仅测试/文档”仅当时成立，不可当最终当前结论。不能推出现仍存在 F1–F3 缺陷；纯静态不能证完整运行绿。
- 当前有效记录集中在顶部最新轮次、当前口径 L341–353、`## 尚未完成` L2037–2140 的一部分（抽样有仍待办：真实模型人工验收、斜杠命令、内嵌记忆面板；有注明已修的历史项如 Trace 仿真时长、设置保存、审批成功；混写）。需逐条映射代码/独立验收后只迁真未完成或已知限制。历史部分：P0/P1…P130 多数带日期完成或部分结论、大两阶段性能轮、bring-up 详细报告以及验收数据。清洗旧名 `#历史记录（上一轮收尾…）` 仍在顶部可见但其中有 `partial/completed`/未验证限制。本轮只结构扫描与有目的抽样，未逐条确认每项历史问题是否已解决；不可把全份 status 当现状，也不可删掉未核验条目。
- 决策原因不可丢：如镜头 focus 2.25→2.6 的后撤留白（根 6 的冲突、status 536）；_IML F4 checked 由 participation 取代（B 报告）；性能后 P132 修复 T>初始 S 的继承、F1–F3 后续已按独立验证修复但仍有长期/全量限制；以及图片池目标与失败/恢复理由。迁移这些因果到不可变验收/合并说明并加索引，保留原文与提交出证。
## 2. 当前哪些依赖真正读它

入边以及类别见 [document-references.csv](../inventory/document-references.csv) 与 [文档结构报告](document-structure.md)。直接程序依赖：`scripts/check_docs.py:30` 固定 `STATUS_FILE`；`parse_status_milestones`/`check_milestone_refs`/`check_contradictions`/`check_hardcoded_numbers`/`check_referenced_paths`/`check_referenced_commands`/`check_last_checked` 在 `main()` L337–345 调用；其它路径存在检查对 status 全文扫描。`backend/tests/test_docs_check.py:60-65` 动态加载该脚本并 assert `check.main()==0`，正则形状另 3 测试。CI docs job（[ci.yml](<../../../../.github/workflows/ci.yml#L145-L189>)）在 eligible push/PR/dispatch 跑 check_docs 和 --selftest。本轮已实跑当前检查 exit0 `141 个里程碑条目`，selftest 只覆盖 6 个日期场景；[lead-docs-injection-v2.json](../evidence/lead-docs-injection-v2.json) 的临时验证显示登记在 `OTHER_DOCS` 的反引号坏链接、硬编码数字会检出；未登记文件/未反引号链/只改状态文本无对照检测。这些都是隔离模拟，未加到生产。

`AGENTS.md:11,13`、`status.md:348-353` 对外还需改/说明：docs 角色定位是历史与当前职责的入口（写「唯一事实源」比检查器实际保护强）；“三处里程碑状态一致由 check_docs 检查”的文档说法强于实际：只查 OTHER_DOCS 的编号出现和 completed 同行否定词，不分析 README/architecture 状态字段。本轮已修正错误路径探针干扰后给出控制 exit0，参考证据 JSON 原 `lead-docs-injection.json` 是调试失败记录，只保留作可追溯、不用于规则判断。

## 3. 可行的拆分方式与函数兼容（实施建议，不是本轮修改）

保留 `docs/status.md` 路径作为**当前入口**（不先重命名，避免 200+ 引用及历史链接立即全破）；将带日期原记录移到 `docs/history/status/<日期或事件>.md`，用索引链接；历史原文只搬不改，不属于当前窗口。只把 `status.md` 当前结论移到正文前一小节（约态手写摘要+最近条目），其余通过 history 索引查。不要为每篇创建摘要/复制原始规范，不要同时维持两个可编辑的综合 status。原始 status 最新快照可作为 archives 在历史目录保留唯一一份；原 GitHub 链接到 `status.md` 会看到当前入口，事件归档只迁唯一原件，被更新文档引用的精确行号需加迁移映射。

| 真实函数 | 短期兼容（建议） | 中长期更强约束（应另测） |
|---|---|---|
| `parse_status_milestones()` | 短期：仅解析当前摘要规范格式，历史档案不由函数自动全扫。要保留当前 `dict[str,str]` 的行为，避免两个源覆盖。 | 新建显式记录解析器（如结构化字段/ID+epoch），id 全局唯一或允许 `(id,epoch)`；当前摘要必须唯一，历史重复保留为不同记录并有等价/取代链；报告孤儿/重复/缺状态为错误，不能默默最后覆盖。 |
| `check_milestone_refs()` | 不依赖已迁出的历史 dict 键；把合法引用 ID 从当前摘要显式解析的 ID/历史索引规范化，`OTHER_DOCS` 与新增历史文档中的现行引用区分。短期迁移时对因原孤儿而缺的 P37/P112 等有可查映射，不让原编号因移动就报无该编号。 | 引用校验支持锚点/文档名与历史 ID；对移动的参考文献校验新目标存在，屏蔽范围需明确而非整行字符串 ignore。 |
| `check_contradictions()` | 保留现有“completed + 同行否定词”的保守告警用于当前声明；对搬迁后的历史报告不适用（全文有未实现描述是当时事实），代表当前声明的其他文档仍需过一遍。 | 分开“事实快照文本”与“现行声明”，对 active 正文警同义、跨轮次和范围表达；不能以历史时点词误判旧报告。 |
| `check_last_checked()` / `last_checked_problem(text)` | 只对新的当前 `docs/status.md` 调用，不对历史归档全文取首个日期；拆出的每条历史最后核对保留原标题日期，当前字段由发布者在本次修改日期更新；需保证顶部只有一个最后核对并供代码找到。对“同日多次修复”使用日期+修订/范围或取所有当前记录的最大日期，不依赖最早日期的值相同碰巧绿。 | 让当前来源声明明确修订/时区/生成方式；只有当前摘要受 date.today 限制。归档历史不可变日期是来源不是新鲜度，不报陈旧；`check_last_checked` 仍保持文本纯函数可测，拿到 explicit path/current section，而非全仓库。 |
| 其它数字/路径/命令检查 | `check_hardcoded_numbers` 只对当前声明仍需；历史原文有测试数量/事件数是历史证据，如迁移出检查清单即可保留（不简单白名单全库）；被引用的当前 docs 和 SETUP 入口保留；SETUP 与 README 中链接改到新目标。 | 若对历史文档逐文件抽检，区分快照数字和当前硬编码；docs index / archive redirect 有测试。 |

还需同步修改实际源码常量/列表：`scripts/check_docs.py:30,32-45,69,337-345`（当前 status 路径+纳入检查文档清单、文档名提示和打印名）；`backend/tests/test_docs_check.py`（行为/路径、增加合成用例）；`AGENTS.md:11,13`与`docs/status.md:348-353` 当前声明；历史文档和 checks 中固定 `docs/status.md` 的普通链接按类型留/迁（不要改历史证据措辞，仅必要链接/归档索引）。`docs/architecture.md` 引用与外部链接需下文。[ci.yml]目标只新增/移动检查测试在新的适用 job 既有入口运行，不在此轮编辑。

## 4. 约 10–20 KB 的可行性

可把**常驻当前摘要**目标压到约 10–20 KB 作为设计预算，当前仅正文总字节不能证明可行性；需先核实并迁走当前段的长叙述、把关键限制与未完成保留，避免为了数字丢仍有效约束。基于当前规模，1.15 MB 文件当前主体是追加的历史/验收，新摘要只应在当前有效事实，历史原文需独立存在；**不建议为凑大小删掉 P132 的已知限制、未验证边界、尚待办/近期变更决策**。该目标未实施、无新摘要实际大小与语义完整性验收，不能写已达标或直接按比例算每任务省 token。本轮只给结构模型及目标 justified 的验收测试。

## 5. 拆分后定向验收（后续）

一组合成 fixtures：标准 H3 Status 正常、同号不同事件、H2/H3 状态孤儿、缺 Status、最后核对在首/同日后文、一个当前声明与历史过时声明并存。保留 `check_docs --selftest` 当前六日期案例并额外测其他各函数真红；对现存当前文档实跑应有 `check.main()==0`。错误注入：当前站声明与唯一 ID 冲突应 fail，历史快照不误报；迁移当前文件某影响 path/command 应 fail，归档唯一路径可查。先用受限副本只执行检查器，不碰数据库/生产。此次不改任何这些函数；具体建议列第三阶段。