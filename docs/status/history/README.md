# QIO 历史开发记录索引

> **这是历史资料入口，不是现行状态或指令。** 本目录的归档原文主要来自基线 `docs/status.md`（提交 `64f0f01bb2c9fe5d06a7a46c664f6c6e82f401f6`，6,905 行）；**A20** 是之后从性能冻结提交 `6d0031cabcc106349fb5bdc9b21156497b25edd6` 的 `docs/status.md` 新增连续块补入的历史分卷。历史中的命令、分工、路径、约束、测试数量、性能数字、完成情况和“尚未完成”结论只属于对应日期、版本或提交；不能据此判断当前实现或恢复已过期的默认效力。当前状态看 [当前状态入口](../../status.md)、[当前功能实现状态](../features.md)、[当前限制与未完成事项](../limitations.md)；设计依据看 [产品规范入口](../../product/README.md)。

最后核对：2026-12-28（历史材料从原状态入口拆分后的索引；A20 增补 P133/P134 迁移，原文保持当时事实，不据后续实现回改历史状态。）

## 一、怎样使用这份索引

- **默认开发不必通读本目录。** 只有需要追溯旧编号、旧版本、历史性能/验收证据或旧决策时才按本索引定向进入。
- 每个归档是同一时期/专题的原文连续块；**原始标题、原编号、原状态和正文句子未改写**。只新增了文件头、显式 HTML 锚点和必要的相对链接前缀修正（见 §八）。归档开头的“历史资料”说明和本索引不是原文。
- **事件标识不是新编号。** 同一原 M/P 编号可能对应不同时期的多个业务事件；下文用稳定 ASCII 标识（如 `ev-p116-release-v034`、`ev-p116-incremental-m3a1`）和显式 `<a id=...>` 锚点定位。没有给任何事件重新分配正式编号，也不把重复编号合并成一条状态。
- **旧深层链接的边界。** 原 `docs/status.md` 上的 GitHub 自动标题锚点不会自动重定向到新文件；原文档的旧书签可能失效。请按原编号/标题经本索引找到事件标识；无法消歧时查该编号的全部事件。无歧义的裸编号旧位置仍可用基线提交原文件永久链接核对：<https://github.com/HebiIsHere/QIO/blob/64f0f01bb2c9fe5d06a7a46c664f6c6e82f401f6/docs/status.md>。本仓库维护中文档未发现指向原 status 具体 `#` 锚点的有效深层链接。

## 二、归档文件导航（A01–A20）

归档按原文物理行号覆盖基线 `docs/status.md` 第 1–6905 行、互不重叠；**P97 回迁后** A16 为 6187–6301、A17 为 6303–6556（两档之间的原 6302 空行作为空白分隔，不归入任一归档）。A01 与 A04 同时承接了原顶部题名/最新滚动或状态口径段，因此范围比 Agent B 初稿更连续；所有原始文本行/非空原文无遗漏。**P97 回迁与空白边界（2026-12-21 修正）：** A17 开头原属 P97 的原 6291–6301 行（Status、正文与验收结果）连同原 6290 行空行移回 A16，接在原位 P97 标题之后；A17 从原 6303 行 P98 标题开始。归档原文、标题、状态、顺序未改写，仅位置、文件头与索引导航随之更新；A16 现物理 141 行、A17 现物理 297 行（各含迁移新增的文件头与显式锚点，不是原范围跨度）。其余 15 个归档末尾在原块内带有 1–2 个空行（合计 17 个空白分隔行：A15/A18 各 2 个，其余 13 档各 1 个），迁移时统一去掉并以单个换行结束，以便 `git diff --check` 不留新末尾空白；原文内容与顺序不变。分档导航的“行数”列保留原范围跨度，非归档物理行数。

| 归档 | 原行范围 | 行数 | 主题与内容边界 | 可定位入口 |
| --- | ---: | ---: | --- | --- |
| **A01** | 1–127 | 127 | 顶部近期滚动日志（2026-12-03 至 12-15，0.3.8 各阶段/重置引导/性能优化等）；原 1–8 题名与 P132/P131 最新记录、P131 后历史滚动也完整并入；旧状态维护规则不再现行 | [文件开头](rollup-2026-12-03-to-12-15.md) · [顶部日志首条](rollup-2026-12-03-to-12-15.md#rollup-35) · [P132](rollup-2026-12-03-to-12-15.md#ev-p132) · [P131](rollup-2026-12-03-to-12-15.md#ev-p131) |
| **A02** | 128–240 | 113 | 顶部滚动日志（2026-11-11 至 11-17：#46 后期、0.3.3、凭据厂商、记录/反馈、设置/外壳摘要） | [文件开头](rollup-2026-11-11-to-11-17-pm032.md) |
| **A03** | 241–342 | 102 | 顶部滚动日志（2026-10-14 至 11-12：0.3.1/0.3.2、话题 R17–R19、0.3.0 等早先摘要） | [文件开头](rollup-2026-10-14-to-11-12-releases.md) |
| **A04** | 343–564 | 222 | 原状态口径表与硬性规则、产品里程碑 M0–M12（13 条）；旧规则原文仅历史，不能恢复“每次改动必须同步大型状态文件/已完整语义校验”等过期要求 | [文件开头](milestones-product-M0-M12.md) · [旧口径](milestones-product-M0-M12.md#h2-status-rules) · [M0](milestones-product-M0-M12.md#ev-m0) |
| **A05** | 565–1532 | 968 | 早期工程强化 P1–P24（原文档无 P6）；含各轮状态、测试与限制 | [文件开头](milestones-engineering-P1-P24.md) · [P1](milestones-engineering-P1-P24.md#ev-p1) |
| **A06** | 1533–2040 | 508 | 互动线旧号并入说明（原 P16–P24 改名 P25–P33）、P25–P35（P34 主线可靠性、P35 真实模型整合编号） | [文件开头](milestones-interactive-P25-P35.md) |
| **A07** | 2041–2172 | 132 | 旧“尚未完成”快照与核对方法；属早期快照，多个问题已被后续修复或目标变更，不是当前待办清单 | [文件开头](snapshot-unfinished-and-method.md) · [旧尚未完成](snapshot-unfinished-and-method.md#snapshot-unfinished) |
| **A08** | 2173–2938 | 766 | 无编号开发日志 2026-09-21 至 10-02：Fragment、工具调用历史、启动/审批/授权/检索/工作区等；含可靠性收敛 | [文件开头](log-2026-09-21-to-10-02-reliability.md) |
| **A09** | 2939–3657 | 719 | 无编号日志 2026-10-02 至 10-05：产品化收尾第二/三阶段、放弃任务、卡顿竞态与回到最新消息等 | [文件开头](log-2026-10-02-to-10-05-product-closeout.md) |
| **A10** | 3658–4303 | 646 | 无编号日志 2026-10-09 至 10-11：main 可靠性/记忆/预算、历史数据恢复、附件边界、F01–F10、流式与互动两线并入 main | [文件开头](log-2026-10-09-to-10-11-main-integrations.md) |
| **A11** | 4304–4639 | 336 | 互动材料线：h2 P36 材料解析/草稿/预览（无 Status）、h2 P37 统一文字卡等（partial）、h2 P38 图片交付（无 Status） | [文件开头](h2-P36-P37-P38-interactive-materials.md) |
| **A12** | 4640–5526 | 887 | h3 P36 自由尺寸（completed，随连续范围落于本档开头）与互动密集轮次 P39–P67（保留原文非单调编号顺序） | [文件开头](interactive-P39-to-P67.md) · [P39](interactive-P39-to-P67.md#ev-p39) |
| **A13** | 5527–5581 | 55 | h2 P68 第三方声明与分发合规（无独立 Status，仅验收结论与边界） | [文件开头](compliance-P68.md) |
| **A14** | 5582–5836 | 255 | 整体改造 P69–P72；P73 对话页 v2 对话工作台（completed） | [文件开头](refactor-P69-P72-and-dialog-v2-P73.md) · [P69](refactor-P69-P72-and-dialog-v2-P73.md#ev-p69) |
| **A15** | 5837–6186 | 350 | P73 R9 统一授权/源文件引用/桌面退出（partial）；P74–P88 R9-F 至 R9-H13 审批授权修复 | [文件开头](r9-P73-to-P88-authorization.md) |
| **A16** | 6187–6301 | 115 | 三分支整合 P89、合并后修复 P90–P92、UI 修复 P93–P94、P95 星球改版、P96–P97 设置改版与视觉（P97 标题、Status、正文与验收结果完整同档） | [文件开头](integration-P89-to-P97-ui.md) · [P89](integration-P89-to-P97-ui.md#ev-p89) · [P97](integration-P89-to-P97-ui.md#ev-p97) |
| **A17** | 6303–6556 | 254 | 话题 P98–P113 与 0.3.3 发布（从原 6303 行 P98 标题开始）；P112 两业务事件交错原文同文件保留（见 §五） | [文件开头](topics-settings-releases-P98-to-P113.md) · [ev-p112-pm-records](topics-settings-releases-P98-to-P113.md#ev-p112-pm-records) · [ev-p112-settings-review](topics-settings-releases-P98-to-P113.md#ev-p112-settings-review) |
| **A18** | 6557–6813 | 257 | 原文后半互动底部操作区 P114a–P124（按原文顺序）及模型拆分/增量更新 P114b–P120b 等第二组重号记录；两种状态并存 | [文件开头](interactive-tail-and-model-split-P114-to-P124.md) · [P114 CI](interactive-tail-and-model-split-P114-to-P124.md#ev-p114-ci-regression) · [P114 M1](interactive-tail-and-model-split-P114-to-P124.md#ev-p114-model-split-m1) |
| **A19** | 6814–6905 | 92 | 术语/引用 P125–P130（P130 partial）与原文末尾三条无标题最后核对记录 | [文件开头](terminology-P125-to-P130-and-tail.md) · [P125](terminology-P125-to-P130-and-tail.md#ev-p125) |
| **A20** | 性能冻结原 9–22 | 14 | 第三阶段 C P134（分段正式回答/增量 SSE/Markdown 调度）及其 R1–R5、最终优化续段；P133 4A3 轻量收尾与 T6Pan 补测/更正 | [文件开头](performance-P133-to-P134.md) · [P134](performance-P133-to-P134.md#ev-p134) · [P133](performance-P133-to-P134.md#ev-p133) |

**A20 增补（2026-12-28）：** 在基线归档之外，把性能冻结提交 `6d0031ca` 的 `docs/status.md` 相对共同基线 `5996e4a4` 新增的连续块（性能冻结原文件第 9–22 行，共 14 行跨度，含空白行；9 行非空原文，含 2 条标题/Status）原样迁入 `performance-P133-to-P134.md`，覆盖 P134（含 R1–R5 与最终优化续段）和 P133。它不属于 64f0f01b 的 6,905 行归档范围，也不扩写上述 A01–A19 的原行覆盖；只同样新增文件头、说明、显式锚点与必要的相对链接前缀。A20 导航“行数”14 是原第 9–22 行的范围跨度，与 A01–A19 列口径一致；该块含 9 行非空原文。

每个归档开头另有历史说明与显式锚点；渲染后的锚点可以直接用归档文件 URL + `#event-id` 访问。

## 三、有 M/P 编号的里程碑与历史事件（按原文位置）

下表每个真实标题一行，原编号保留。“原Status”取自原文对应 Status 行；**多事件同编号时状态分别归属**；仅正文有验证结论而没有 Status 行的，不补造状态。标题中的日期为原文所写；未注日期的写作“未注日期”。

### A01 — 顶部近期滚动日志（2026-12-03 至 12-15，0.3.8 各阶段/重置引导/性能优化等）；原 1–8 题名与 P132/P131 最新记录、P131 后历史滚动也完整并入；旧状态维护规则不再现行（rollup-2026-12-03-to-12-15.md）

| 原编号 / 事件标识 | 原标题与日期 | 原Status | 定位 | 歧义/说明 |
| --- | --- | --- | --- | --- |
| P132 / `ev-p132` | P132 — 互动板图片资源共享（Phase 4A1）（2026-12-19） | `completed`（原行 10） | [P132 — 互动板图片资源共享（Phase 4A1）（2026-12-19）](rollup-2026-12-03-to-12-15.md#ev-p132) |  |
| P131 / `ev-p131` | P131 — 互动板视口裁剪、动态细节与大规模板面性能（2026-12-17） | `completed`（原行 21） | [P131 — 互动板视口裁剪、动态细节与大规模板面性能（2026-12-17）](rollup-2026-12-03-to-12-15.md#ev-p131) |  |

### A04 — 原状态口径表与硬性规则、产品里程碑 M0–M12（13 条）；旧规则原文仅历史，不能恢复“每次改动必须同步大型状态文件/已完整语义校验”等过期要求（milestones-product-M0-M12.md）

| 原编号 / 事件标识 | 原标题与日期 | 原Status | 定位 | 歧义/说明 |
| --- | --- | --- | --- | --- |
| M0 / `ev-m0` | M0 — 骨架与事件协议 | `completed`（原行 365） | [M0 — 骨架与事件协议](milestones-product-M0-M12.md#ev-m0) |  |
| M1 / `ev-m1` | M1 — 存储层 | `completed`（原行 373） | [M1 — 存储层](milestones-product-M0-M12.md#ev-m1) |  |
| M2 / `ev-m2` | M2 — 凭据层（BYOK） | `completed`（原行 381） | [M2 — 凭据层（BYOK）](milestones-product-M0-M12.md#ev-m2) |  |
| M3 / `ev-m3` | M3 — 模型适配层 | `completed`（原行 412） | [M3 — 模型适配层](milestones-product-M0-M12.md#ev-m3) |  |
| M4 / `ev-m4` | M4 — 主循环 | `completed`（原行 420） | [M4 — 主循环](milestones-product-M0-M12.md#ev-m4) |  |
| M5 / `ev-m5` | M5 — 选择器与工具路由 | `completed`（原行 428） | [M5 — 选择器与工具路由](milestones-product-M0-M12.md#ev-m5) |  |
| M6 / `ev-m6` | M6 — 记忆域 | `completed`（原行 436） | [M6 — 记忆域](milestones-product-M0-M12.md#ev-m6) |  |
| M7 / `ev-m7` | M7 — 知识域 | `completed`（原行 446） | [M7 — 知识域](milestones-product-M0-M12.md#ev-m7) |  |
| M8 / `ev-m8` | M8 — 图导航层 | `completed`（原行 456） | [M8 — 图导航层](milestones-product-M0-M12.md#ev-m8) |  |
| M9 / `ev-m9` | M9 — 注入与检索 | `completed`（原行 468） | [M9 — 注入与检索](milestones-product-M0-M12.md#ev-m9) |  |
| M10 / `ev-m10` | M10 — 工具创建生命周期 | `completed`（原行 476） | [M10 — 工具创建生命周期](milestones-product-M0-M12.md#ev-m10) |  |
| M11 / `ev-m11` | M11 — 前端 | `completed`（原行 500） | [M11 — 前端](milestones-product-M0-M12.md#ev-m11) |  |
| M12 / `ev-m12` | M12 — 离线维护任务 | `completed`（原行 557） | [M12 — 离线维护任务](milestones-product-M0-M12.md#ev-m12) |  |

### A05 — 早期工程强化 P1–P24（原文档无 P6）；含各轮状态、测试与限制（milestones-engineering-P1-P24.md）

| 原编号 / 事件标识 | 原标题与日期 | 原Status | 定位 | 歧义/说明 |
| --- | --- | --- | --- | --- |
| P1 / `ev-p1` | P1 — Turn Runtime 边界与并发契约 | `completed`（原行 571） | [P1 — Turn Runtime 边界与并发契约](milestones-engineering-P1-P24.md#ev-p1) |  |
| P2 / `ev-p2` | P2 — Trace 与可观测性 | `completed`（原行 580） | [P2 — Trace 与可观测性](milestones-engineering-P1-P24.md#ev-p2) |  |
| P3 / `ev-p3` | P3 — Context 预算、衰减策略与 Eval 框架 | `completed`（原行 588） | [P3 — Context 预算、衰减策略与 Eval 框架](milestones-engineering-P1-P24.md#ev-p3) |  |
| P4 / `ev-p4` | P4 — 工具能力安全、沙箱与执行策略 | `completed`（原行 596） | [P4 — 工具能力安全、沙箱与执行策略](milestones-engineering-P1-P24.md#ev-p4) |  |
| P5 / `ev-p5` | P5 — Provider 边界、依赖锁定与 CI | `completed`（原行 606） | [P5 — Provider 边界、依赖锁定与 CI](milestones-engineering-P1-P24.md#ev-p5) |  |
| P7 / `ev-p7` | P7 — 集成验收（Dogfooding / E2E / 视觉） | `completed`（原行 614） | [P7 — 集成验收（Dogfooding / E2E / 视觉）](milestones-engineering-P1-P24.md#ev-p7) |  |
| P8 / `ev-p8` | P8 — 本机 API 边界与 turn 生命周期协议 | `completed`（原行 622） | [P8 — 本机 API 边界与 turn 生命周期协议](milestones-engineering-P1-P24.md#ev-p8) |  |
| P9 / `ev-p9` | P9 — 第四阶段：视觉统一、交互收口与动效语言 | `partial`（原行 630） | [P9 — 第四阶段：视觉统一、交互收口与动效语言](milestones-engineering-P1-P24.md#ev-p9) |  |
| P10 / `ev-p10` | P10 — 全工程稳定性、逻辑一致性与性能修复 | `completed`（原行 701） | [P10 — 全工程稳定性、逻辑一致性与性能修复](milestones-engineering-P1-P24.md#ev-p10) |  |
| P11 / `ev-p11` | P11 — 稳定性第二轮收敛：恢复协议与生命周期 | `completed`（原行 784） | [P11 — 稳定性第二轮收敛：恢复协议与生命周期](milestones-engineering-P1-P24.md#ev-p11) |  |
| P12 / `ev-p12` | P12 — 稳定性最终收尾：RESYNC 闭环、快照核对与组合更新 | `completed`（原行 835） | [P12 — 稳定性最终收尾：RESYNC 闭环、快照核对与组合更新](milestones-engineering-P1-P24.md#ev-p12) |  |
| P13 / `ev-p13` | P13 — 工具终态可恢复：过程可丢，结论不可丢 | `completed`（原行 878） | [P13 — 工具终态可恢复：过程可丢，结论不可丢](milestones-engineering-P1-P24.md#ev-p13) |  |
| P14 / `ev-p14` | P14 — Execution Narrative（执行叙事层，2026-09-22） | `completed`（原行 921） | [P14 — Execution Narrative（执行叙事层，2026-09-22）](milestones-engineering-P1-P24.md#ev-p14) |  |
| P15 / `ev-p15` | P15 — 应用内联网更新（Updater，2026-09-22） | `completed`（原行 963） | [P15 — 应用内联网更新（Updater，2026-09-22）](milestones-engineering-P1-P24.md#ev-p15) |  |
| P16 / `ev-p16` | P16 — 统一执行过程 / 真实流式回答 / 文件附件 / 耗时口径（2026-10-06） | `partial`（原行 998） | [P16 — 统一执行过程 / 真实流式回答 / 文件附件 / 耗时口径（2026-10-06）](milestones-engineering-P1-P24.md#ev-p16) |  |
| P17 / `ev-p17` | P17 — 审计七项修复（统一过程区 / 流式输出 / 附件，2026-10-06） | `partial`（原行 1055） | [P17 — 审计七项修复（统一过程区 / 流式输出 / 附件，2026-10-06）](milestones-engineering-P1-P24.md#ev-p17) |  |
| P18 / `ev-p18` | P18 — 三项剩余问题修复（正式回答真流式 / 附件重试复用 / 上传失败收敛，2026-10-07） | `partial`（原行 1111） | [P18 — 三项剩余问题修复（正式回答真流式 / 附件重试复用 / 上传失败收敛，2026-10-07）](milestones-engineering-P1-P24.md#ev-p18) |  |
| P19 / `ev-p19` | P19 — 收尾三项：上传终态 / 回答重复 / 附件复制阻塞（2026-10-07） | `partial`（原行 1166） | [P19 — 收尾三项：上传终态 / 回答重复 / 附件复制阻塞（2026-10-07）](milestones-engineering-P1-P24.md#ev-p19) |  |
| P20 / `ev-p20` | P20 — 四项剩余问题：附件就绪放行 / 声明解析 / 长正文退路 / 失败原因保留（2026-10-08） | `partial`（原行 1213） | [P20 — 四项剩余问题：附件就绪放行 / 声明解析 / 长正文退路 / 失败原因保留（2026-10-08）](milestones-engineering-P1-P24.md#ev-p20) |  |
| P21 / `ev-p21` | P21 — 取消确认 / 附件就绪 / 暂存故障交付 / 等待者收尾（2026-10-08） | `partial`（原行 1261） | [P21 — 取消确认 / 附件就绪 / 暂存故障交付 / 等待者收尾（2026-10-08）](milestones-engineering-P1-P24.md#ev-p21) |  |
| P22 / `ev-p22` | P22 — 带附件发送 CORS / 精确取消目标 / 兼容路径整体拒绝 / 暂存完整性（2026-10-09） | `partial`（原行 1313） | [P22 — 带附件发送 CORS / 精确取消目标 / 兼容路径整体拒绝 / 暂存完整性（2026-10-09）](milestones-engineering-P1-P24.md#ev-p22) |  |
| P23 / `ev-p23` | P23 — 对话过程区/流式/附件审计集中修复（F01—F24，2026-10-09） | `partial`（原行 1350） | [P23 — 对话过程区/流式/附件审计集中修复（F01—F24，2026-10-09）](milestones-engineering-P1-P24.md#ev-p23) |  |
| P24 / `ev-p24` | P24 — 七项残留边界问题收尾（R1—R7，2026-10-10） | `partial`（原行 1490） | [P24 — 七项残留边界问题收尾（R1—R7，2026-10-10）](milestones-engineering-P1-P24.md#ev-p24) |  |

### A06 — 互动线旧号并入说明（原 P16–P24 改名 P25–P33）、P25–P35（P34 主线可靠性、P35 真实模型整合编号）（milestones-interactive-P25-P35.md）

| 原编号 / 事件标识 | 原标题与日期 | 原Status | 定位 | 歧义/说明 |
| --- | --- | --- | --- | --- |
| P25 / `ev-p25` | P25 — 互动模式第一阶段（2026-10-06） | `partial`（原行 1541） | [P25 — 互动模式第一阶段（2026-10-06）](milestones-interactive-P25-P35.md#ev-p25) |  |
| P26 / `ev-p26` | P26 — 互动板前端改版（2026-10-07） | `partial`（原行 1594） | [P26 — 互动板前端改版（2026-10-07）](milestones-interactive-P25-P35.md#ev-p26) |  |
| P27 / `ev-p27` | P27 — 互动板状态恢复收尾轮：F1–F3 / N1–N6 / V1 与证据缺口（2026-10-10 第八轮） | `partial`（原行 1669） | [P27 — 互动板状态恢复收尾轮：F1–F3 / N1–N6 / V1 与证据缺口（2026-10-10 第八轮）](milestones-interactive-P25-P35.md#ev-p27) |  |
| P28 / `ev-p28` | P28 — 互动板收尾后续轮：六条反例与前端验收收尾（2026-10-10 第七轮） | `partial`（原行 1700） | [P28 — 互动板收尾后续轮：六条反例与前端验收收尾（2026-10-10 第七轮）](milestones-interactive-P25-P35.md#ev-p28) |  |
| P29 / `ev-p29` | P29 — 互动模式收尾轮：二十项可靠性与界面收口（2026-10-09 第六轮） | `partial`（原行 1727） | [P29 — 互动模式收尾轮：二十项可靠性与界面收口（2026-10-09 第六轮）](milestones-interactive-P25-P35.md#ev-p29) |  |
| P30 / `ev-p30` | P30 — 内容保护与界面精修（2026-10-09 第五轮） | `partial`（原行 1769） | [P30 — 内容保护与界面精修（2026-10-09 第五轮）](milestones-interactive-P25-P35.md#ev-p30) |  |
| P31 / `ev-p31` | P31 — 草稿恢复补齐与失败处理（2026-10-08 第四轮） | `partial`（原行 1793） | [P31 — 草稿恢复补齐与失败处理（2026-10-08 第四轮）](milestones-interactive-P25-P35.md#ev-p31) |  |
| P32 / `ev-p32` | P32 — 草稿竞态修复与界面收敛（2026-10-08 第三轮） | `partial`（原行 1844） | [P32 — 草稿竞态修复与界面收敛（2026-10-08 第三轮）](milestones-interactive-P25-P35.md#ev-p32) |  |
| P33 / `ev-p33` | P33 — 互动板修复与前端审美优化（2026-10-07 第二轮） | `partial`（原行 1894） | [P33 — 互动板修复与前端审美优化（2026-10-07 第二轮）](milestones-interactive-P25-P35.md#ev-p33) |  |
| P34 / `ev-p34` | P34 — 主线可靠性审计修复（F01—F12，2026-10-11） | `completed`（原行 1951） | [P34 — 主线可靠性审计修复（F01—F12，2026-10-11）](milestones-interactive-P25-P35.md#ev-p34) |  |
| P35 / `ev-p35` | P35 — 互动模式真实模型理解与真实执行（2026-10-11 第九轮，整合编号） | `partial`（原行 1991） | [P35 — 互动模式真实模型理解与真实执行（2026-10-11 第九轮，整合编号）](milestones-interactive-P25-P35.md#ev-p35) |  |

### A11 — 互动材料线：h2 P36 材料解析/草稿/预览（无 Status）、h2 P37 统一文字卡等（partial）、h2 P38 图片交付（无 Status）（h2-P36-P37-P38-interactive-materials.md）

| 原编号 / 事件标识 | 原标题与日期 | 原Status | 定位 | 歧义/说明 |
| --- | --- | --- | --- | --- |
| P36 / `h2-p36-materials` | P36 — 互动模式可用性修复：材料解析、草稿提升与附件预览（2026-10-12） | 原题下无 Status（仅正文验收结论） | [P36 — 互动模式可用性修复：材料解析、草稿提升与附件预览（2026-10-12）](h2-P36-P37-P38-interactive-materials.md#h2-p36-materials) | 二级标题；无机器 Status，仅验收结论 |
| P37 / `h2-p37-unified-cards-media` | P37 — 统一文字卡 · 持续许可 · 卡片内真实预览 · 多媒体对话（2026-10-12） | `partial`（原行 4489） | [P37 — 统一文字卡 · 持续许可 · 卡片内真实预览 · 多媒体对话（2026-10-12）](h2-P36-P37-P38-interactive-materials.md#h2-p37-unified-cards-media) | 二级标题；原 partial 不被旧解析器归属，见 §五 |
| P38 / `h2-p38-image-delivery` | P38 — 会话模式的图片交付缺口修复（2026-10-13） | 原题下无 Status（仅正文验收结论） | [P38 — 会话模式的图片交付缺口修复（2026-10-13）](h2-P36-P37-P38-interactive-materials.md#h2-p38-image-delivery) | 二级标题；无机器 Status，仅验收结论 |

### A12 — h3 P36 自由尺寸（completed，随连续范围落于本档开头）与互动密集轮次 P39–P67（保留原文非单调编号顺序）（interactive-P39-to-P67.md）

| 原编号 / 事件标识 | 原标题与日期 | 原Status | 定位 | 歧义/说明 |
| --- | --- | --- | --- | --- |
| P36 / `ev-p36` | P36 — 互动空间结构与自由尺寸调整（2026-10-13 第十一轮） | `completed`（原行 4642） | [P36 — 互动空间结构与自由尺寸调整（2026-10-13 第十一轮）](interactive-P39-to-P67.md#ev-p36) |  |
| P39 / `ev-p39` | P39 — 统一滚动体验 / 对话不横向滚动 / 表格适配（2026-10-14 第十二轮） | `completed`（原行 4685） | [P39 — 统一滚动体验 / 对话不横向滚动 / 表格适配（2026-10-14 第十二轮）](interactive-P39-to-P67.md#ev-p39) |  |
| P40 / `ev-p40` | P40 — 0.2.5 互动模式两处回归修复：附件成功提示常驻 / 连接点被尺寸热区遮挡（2026-10-14） | `completed`（原行 4726） | [P40 — 0.2.5 互动模式两处回归修复：附件成功提示常驻 / 连接点被尺寸热区遮挡（2026-10-14）](interactive-P39-to-P67.md#ev-p40) |  |
| P41 / `ev-p41` | P41 — 板面操作提示不再常驻；说明并入帮助（2026-10-14 第十三轮） | `completed`（原行 4762） | [P41 — 板面操作提示不再常驻；说明并入帮助（2026-10-14 第十三轮）](interactive-P39-to-P67.md#ev-p41) |  |
| P64 / `ev-p64` | P64 — 底部功能栏布局重构：按实际可用宽度分档 + 两行主栏 + 三类互斥展开面板（2026-10-15 第三十六轮） | `completed`（原行 4790） | [P64 — 底部功能栏布局重构：按实际可用宽度分档 + 两行主栏 + 三类互斥展开面板（2026-10-15 第三十六轮）](interactive-P39-to-P67.md#ev-p64) |  |
| P63 / `ev-p63` | P63 — 卡片表面收敛（文字卡 / 文件卡）+ 西·北把手拉不动修复（2026-10-14 第三十五轮） | `completed`（原行 4845） | [P63 — 卡片表面收敛（文字卡 / 文件卡）+ 西·北把手拉不动修复（2026-10-14 第三十五轮）](interactive-P39-to-P67.md#ev-p63) |  |
| P62 / `ev-p62` | P62 — 局部工具栏与卡片不再分离：独立不缩放浮层 + 真实 DOM 外框锚点（2026-10-14 第三十四轮） | `completed`（原行 4893） | [P62 — 局部工具栏与卡片不再分离：独立不缩放浮层 + 真实 DOM 外框锚点（2026-10-14 第三十四轮）](interactive-P39-to-P67.md#ev-p62) |  |
| P61 / `ev-p61` | P61 — 画布向左上也无限：原点重定位（方案 B 第二步）（2026-10-14 第三十三轮） | `completed`（原行 4952） | [P61 — 画布向左上也无限：原点重定位（方案 B 第二步）（2026-10-14 第三十三轮）](interactive-P39-to-P67.md#ev-p61) |  |
| P60 / `ev-p60` | P60 — 板面改为「随内容增长的画布」（方案 B 第一步）（2026-10-14 第三十二轮） | `completed`（原行 4970） | [P60 — 板面改为「随内容增长的画布」（方案 B 第一步）（2026-10-14 第三十二轮）](interactive-P39-to-P67.md#ev-p60) |  |
| P59 / `ev-p59` | P59 — 工具栏准确跟随卡片（拖动中 / 恢复选中都不再漂移）（2026-10-14 第三十一轮） | `completed`（原行 4990） | [P59 — 工具栏准确跟随卡片（拖动中 / 恢复选中都不再漂移）（2026-10-14 第三十一轮）](interactive-P39-to-P67.md#ev-p59) |  |
| P58 / `ev-p58` | P58 — 宽高按钮不再出现；提示条浮在板面上；对话按钮固定右下角（2026-10-14 第三十轮） | `completed`（原行 5005） | [P58 — 宽高按钮不再出现；提示条浮在板面上；对话按钮固定右下角（2026-10-14 第三十轮）](interactive-P39-to-P67.md#ev-p58) |  |
| P57 / `ev-p57` | P57 — 只移动位置不再弹提示（2026-10-14 第二十九轮） | `completed`（原行 5027） | [P57 — 只移动位置不再弹提示（2026-10-14 第二十九轮）](interactive-P39-to-P67.md#ev-p57) |  |
| P56 / `ev-p56` | P56 — 展开卡片拖动时白框归零；工具栏在平移/缩放后跟随（2026-10-14 第二十八轮） | `completed`（原行 5038） | [P56 — 展开卡片拖动时白框归零；工具栏在平移/缩放后跟随（2026-10-14 第二十八轮）](interactive-P39-to-P67.md#ev-p56) |  |
| P55 / `ev-p55` | P55 — 卡片不允许叠放（2026-10-14 第二十七轮） | `completed`（原行 5054） | [P55 — 卡片不允许叠放（2026-10-14 第二十七轮）](interactive-P39-to-P67.md#ev-p55) |  |
| P54 / `ev-p54` | P54 — 展开卡片拖动时不再留下白色底框（进行中：偏移已缩小，未归零）（2026-10-14 第二十六轮） | `completed`（原行 5073） | [P54 — 展开卡片拖动时不再留下白色底框（进行中：偏移已缩小，未归零）（2026-10-14 第二十六轮）](interactive-P39-to-P67.md#ev-p54) |  |
| P53 / `ev-p53` | P53 — 修回归：文件与图片合并后，图片预览整块消失（2026-10-14 第二十五轮） | `completed`（原行 5090） | [P53 — 修回归：文件与图片合并后，图片预览整块消失（2026-10-14 第二十五轮）](interactive-P39-to-P67.md#ev-p53) |  |
| P52 / `ev-p52` | P52 — 按用户要求删除一批界面解释文案（2026-10-14 第二十四轮） | `completed`（原行 5111） | [P52 — 按用户要求删除一批界面解释文案（2026-10-14 第二十四轮）](interactive-P39-to-P67.md#ev-p52) |  |
| P51 / `ev-p51` | P51 — 窄窗口下工具栏不再被压塌（「详情压住查看过程」）（2026-10-14 第二十三轮） | `completed`（原行 5135） | [P51 — 窄窗口下工具栏不再被压塌（「详情压住查看过程」）（2026-10-14 第二十三轮）](interactive-P39-to-P67.md#ev-p51) |  |
| P50 / `ev-p50` | P50 — 板面 chrome 不再启动原生选择拖拽（画布不再被「Ctrl+拖拽」滚走）（2026-10-14 第二十二轮） | `completed`（原行 5153） | [P50 — 板面 chrome 不再启动原生选择拖拽（画布不再被「Ctrl+拖拽」滚走）（2026-10-14 第二十二轮）](interactive-P39-to-P67.md#ev-p50) |  |
| P42 / `ev-p42` | P42 — 对话窗口在短窗口下不再把输入框裁掉（2026-10-14 第十四轮） | `completed`（原行 5176） | [P42 — 对话窗口在短窗口下不再把输入框裁掉（2026-10-14 第十四轮）](interactive-P39-to-P67.md#ev-p42) |  |
| P43 / `ev-p43` | P43 — 卡片局部工具栏不再压住卡片（2026-10-14 第十五轮） | `completed`（原行 5200） | [P43 — 卡片局部工具栏不再压住卡片（2026-10-14 第十五轮）](interactive-P39-to-P67.md#ev-p43) |  |
| P44 / `ev-p44` | P44 — 星球不再为空槽画融合环（2026-10-14 第十六轮） | `completed`（原行 5222） | [P44 — 星球不再为空槽画融合环（2026-10-14 第十六轮）](interactive-P39-to-P67.md#ev-p44) |  |
| P45 / `ev-p45` | P45 — 图片卡改为「以图为主」的封面式呈现（2026-10-14 第十七轮） | `completed`（原行 5244） | [P45 — 图片卡改为「以图为主」的封面式呈现（2026-10-14 第十七轮）](interactive-P39-to-P67.md#ev-p45) |  |
| P46 / `ev-p46` | P46 — 卡片坐标夹在画布范围内（页眉不再「吃掉」卡片顶部）（2026-10-14 第十八轮） | `completed`（原行 5270） | [P46 — 卡片坐标夹在画布范围内（页眉不再「吃掉」卡片顶部）（2026-10-14 第十八轮）](interactive-P39-to-P67.md#ev-p46) |  |
| P47 / `ev-p47` | P47 — 对话窗口随窗口恢复；底部工具栏左对齐让出右下角（2026-10-14 第十九轮） | `completed`（原行 5294） | [P47 — 对话窗口随窗口恢复；底部工具栏左对齐让出右下角（2026-10-14 第十九轮）](interactive-P39-to-P67.md#ev-p47) |  |
| P48 / `ev-p48` | P48 — 文件与图片合并成同一种材料卡（2026-10-14 第二十轮） | `completed`（原行 5321） | [P48 — 文件与图片合并成同一种材料卡（2026-10-14 第二十轮）](interactive-P39-to-P67.md#ev-p48) |  |
| P49 / `ev-p49` | P49 — 详情默认收起；新建文字卡默认提交给 QIO（2026-10-14 第二十一轮） | `completed`（原行 5348） | [P49 — 详情默认收起；新建文字卡默认提交给 QIO（2026-10-14 第二十一轮）](interactive-P39-to-P67.md#ev-p49) |  |
| P65 / `ev-p65` | P65 — 图片展示简化：图片统一为文件卡附件、常态即完整展示（2026-10-15 第三十七轮） | `completed`（原行 5370） | [P65 — 图片展示简化：图片统一为文件卡附件、常态即完整展示（2026-10-15 第三十七轮）](interactive-P39-to-P67.md#ev-p65) |  |
| P66 / `ev-p66` | P66 — 结果卡 Markdown、几何权威化与续用协作（2026-10-15 第三十八轮） | `completed`（原行 5439） | [P66 — 结果卡 Markdown、几何权威化与续用协作（2026-10-15 第三十八轮）](interactive-P39-to-P67.md#ev-p66) |  |
| P67 / `ev-p67` | P67 — v0.2.9 打包台账（2026-10-15 第三十九轮） | `completed`（原行 5505） | [P67 — v0.2.9 打包台账（2026-10-15 第三十九轮）](interactive-P39-to-P67.md#ev-p67) |  |

### A13 — h2 P68 第三方声明与分发合规（无独立 Status，仅验收结论与边界）（compliance-P68.md）

| 原编号 / 事件标识 | 原标题与日期 | 原Status | 定位 | 歧义/说明 |
| --- | --- | --- | --- | --- |
| P68 / `h2-p68-third-party-compliance` | P68 — 第三方组件声明与分发合规（2026-10-17） | 原题下无 Status（仅正文验收结论） | [P68 — 第三方组件声明与分发合规（2026-10-17）](compliance-P68.md#h2-p68-third-party-compliance) | 二级标题；无机器 Status，仅验收结论 |

### A14 — 整体改造 P69–P72；P73 对话页 v2 对话工作台（completed）（refactor-P69-P72-and-dialog-v2-P73.md）

| 原编号 / 事件标识 | 原标题与日期 | 原Status | 定位 | 歧义/说明 |
| --- | --- | --- | --- | --- |
| P69 / `ev-p69` | P69 — QIO 整体改造第一阶段：提示词 / 消息组装 / 记忆记录基础（2026-10-21） | `partial`（原行 5584） | [P69 — QIO 整体改造第一阶段：提示词 / 消息组装 / 记忆记录基础（2026-10-21）](refactor-P69-P72-and-dialog-v2-P73.md#ev-p69) |  |
| P70 / `ev-p70` | P70 — QIO 整体改造第二阶段：独立后台维护 / 记忆待确认入口 / 安全恢复（2026-10-21） | `partial`（原行 5627） | [P70 — QIO 整体改造第二阶段：独立后台维护 / 记忆待确认入口 / 安全恢复（2026-10-21）](refactor-P69-P72-and-dialog-v2-P73.md#ev-p70) |  |
| P71 / `ev-p71` | P71 — QIO 整体改造第三阶段：互动模式接入完整主循环（2026-10-21） | `partial`（原行 5668） | [P71 — QIO 整体改造第三阶段：互动模式接入完整主循环（2026-10-21）](refactor-P69-P72-and-dialog-v2-P73.md#ev-p71) |  |
| P72 / `ev-p72` | P72 — QIO 整体改造第四阶段（最终阶段）：子任务续作 / 凭据 / 工具闭环 / 集中验收（2026-10-21） | `partial`（原行 5709） | [P72 — QIO 整体改造第四阶段（最终阶段）：子任务续作 / 凭据 / 工具闭环 / 集中验收（2026-10-21）](refactor-P69-P72-and-dialog-v2-P73.md#ev-p72) |  |
| P73 / `ev-p73-dialog-v2` | P73 — 对话页 v2：对话工作台（2026-10-22） | `completed`（原行 5748） | [P73 — 对话页 v2：对话工作台（2026-10-22）](refactor-P69-P72-and-dialog-v2-P73.md#ev-p73-dialog-v2) | 重号；另一事件见 §四 |

### A15 — P73 R9 统一授权/源文件引用/桌面退出（partial）；P74–P88 R9-F 至 R9-H13 审批授权修复（r9-P73-to-P88-authorization.md）

| 原编号 / 事件标识 | 原标题与日期 | 原Status | 定位 | 歧义/说明 |
| --- | --- | --- | --- | --- |
| P73 / `ev-p73-r9-auth` | P73 — R9 统一授权 / 源文件引用 / 桌面关闭与退出（2026-10-22） | `partial`（原行 5839） | [P73 — R9 统一授权 / 源文件引用 / 桌面关闭与退出（2026-10-22）](r9-P73-to-P88-authorization.md#ev-p73-r9-auth) | 重号；另一事件见 §四 |
| P74 / `ev-p74` | P74 — R9-F 授权与执行修复 / 受限模式模型审查（2026-10-22） | `partial`（原行 5907） | [P74 — R9-F 授权与执行修复 / 受限模式模型审查（2026-10-22）](r9-P73-to-P88-authorization.md#ev-p74) |  |
| P75 / `ev-p75` | P75 — R9-G 审批与授权机制修复（2026-10-23） | `partial`（原行 5941） | [P75 — R9-G 审批与授权机制修复（2026-10-23）](r9-P73-to-P88-authorization.md#ev-p75) |  |
| P76 / `ev-p76` | P76 — R9-H 审批与授权第三轮修复（2026-10-23） | `completed`（原行 5978） | [P76 — R9-H 审批与授权第三轮修复（2026-10-23）](r9-P73-to-P88-authorization.md#ev-p76) |  |
| P77 / `ev-p77` | P77 — R9-H2 第三轮后续补修（2026-10-23） | `completed`（原行 6013） | [P77 — R9-H2 第三轮后续补修（2026-10-23）](r9-P73-to-P88-authorization.md#ev-p77) |  |
| P78 / `ev-p78` | P78 — R9-H3 第三轮后续补修（2026-10-23） | `completed`（原行 6036） | [P78 — R9-H3 第三轮后续补修（2026-10-23）](r9-P73-to-P88-authorization.md#ev-p78) |  |
| P79 / `ev-p79` | P79 — R9-H4 审批与授权机制大修（2026-10-24） | `completed`（原行 6060） | [P79 — R9-H4 审批与授权机制大修（2026-10-24）](r9-P73-to-P88-authorization.md#ev-p79) |  |
| P80 / `ev-p80` | P80 — R9-H5 审批与授权补修（2026-10-24） | `completed`（原行 6073） | [P80 — R9-H5 审批与授权补修（2026-10-24）](r9-P73-to-P88-authorization.md#ev-p80) |  |
| P81 / `ev-p81` | P81 — R9-H6 审批与授权补修（2026-10-24） | `completed`（原行 6086） | [P81 — R9-H6 审批与授权补修（2026-10-24）](r9-P73-to-P88-authorization.md#ev-p81) |  |
| P82 / `ev-p82` | P82 — R9-H7 审批与授权补修（2026-10-24） | `completed`（原行 6098） | [P82 — R9-H7 审批与授权补修（2026-10-24）](r9-P73-to-P88-authorization.md#ev-p82) |  |
| P83 / `ev-p83` | P83 — R9-H8 根因修复（2026-10-24） | `completed`（原行 6109） | [P83 — R9-H8 根因修复（2026-10-24）](r9-P73-to-P88-authorization.md#ev-p83) |  |
| P84 / `ev-p84` | P84 — R9-H9 共享规则修复（2026-10-24） | `completed`（原行 6123） | [P84 — R9-H9 共享规则修复（2026-10-24）](r9-P73-to-P88-authorization.md#ev-p84) |  |
| P85 / `ev-p85` | P85 — R9-H10 程序限制绑定生命周期修复（2026-10-24） | `completed`（原行 6136） | [P85 — R9-H10 程序限制绑定生命周期修复（2026-10-24）](r9-P73-to-P88-authorization.md#ev-p85) |  |
| P86 / `ev-p86` | P86 — R9-H11 程序对象状态判定与跨操作一致性修复（2026-10-25） | `completed`（原行 6147） | [P86 — R9-H11 程序对象状态判定与跨操作一致性修复（2026-10-25）](r9-P73-to-P88-authorization.md#ev-p86) |  |
| P87 / `ev-p87` | P87 — R9-H12 审批与授权补修（2026-10-25） | `completed`（原行 6157） | [P87 — R9-H12 审批与授权补修（2026-10-25）](r9-P73-to-P88-authorization.md#ev-p87) |  |
| P88 / `ev-p88` | P88 — R9-H13 审批与授权统一补修（2026-10-25） | `completed`（原行 6169） | [P88 — R9-H13 审批与授权统一补修（2026-10-25）](r9-P73-to-P88-authorization.md#ev-p88) |  |

### A16 — 三分支整合 P89、合并后修复 P90–P92、UI 修复 P93–P94、P95 星球改版、P96–P97 设置改版与视觉（integration-P89-to-P97-ui.md）

| 原编号 / 事件标识 | 原标题与日期 | 原Status | 定位 | 歧义/说明 |
| --- | --- | --- | --- | --- |
| P89 / `ev-p89` | P89 — 三分支整合：对话页 v2 + 互动页 v2 + R9-H13（2026-10-25） | `partial`（原行 6189） | [P89 — 三分支整合：对话页 v2 + 互动页 v2 + R9-H13（2026-10-25）](integration-P89-to-P97-ui.md#ev-p89) |  |
| P90 / `ev-p90` | P90 — 合并后前后端漏接修复与旧代码清理（2026-10-26） | `completed`（原行 6201） | [P90 — 合并后前后端漏接修复与旧代码清理（2026-10-26）](integration-P89-to-P97-ui.md#ev-p90) |  |
| P91 / `ev-p91` | P91 — 后续修复轮：续作话题归属、审批闭环与通知可靠投递（2026-10-26 后续轮） | `completed`（原行 6214） | [P91 — 后续修复轮：续作话题归属、审批闭环与通知可靠投递（2026-10-26 后续轮）](integration-P89-to-P97-ui.md#ev-p91) |  |
| P92 / `ev-p92` | P92 — 第二轮定向修复：审批读取失败、CI 派发提交、过期相位、补读竞态、通知话题（2026-10-26 后续轮） | `completed`（原行 6227） | [P92 — 第二轮定向修复：审批读取失败、CI 派发提交、过期相位、补读竞态、通知话题（2026-10-26 后续轮）](integration-P89-to-P97-ui.md#ev-p92) |  |
| P93 / `ev-p93` | P93 — FU4：权限模式移到全局栏、互动搜索内联、权限模式切换 422 修复（2026-10-26） | `completed`（原行 6239） | [P93 — FU4：权限模式移到全局栏、互动搜索内联、权限模式切换 422 修复（2026-10-26）](integration-P89-to-P97-ui.md#ev-p93) |  |
| P94 / `ev-p94` | P94 — FU5：空态居中、模式切换直连、收起任务栏圆角对齐、互动输入列居中（2026-10-26） | `completed`（原行 6250） | [P94 — FU5：空态居中、模式切换直连、收起任务栏圆角对齐、互动输入列居中（2026-10-26）](integration-P89-to-P97-ui.md#ev-p94) |  |
| P95 / `ev-p95` | P95 — 记忆星球页改版：布局 / 三标签管理区 / 星球过渡 / 管理流程 / 全局搜索（2026-10-27） | `completed`（原行 6262） | [P95 — 记忆星球页改版：布局 / 三标签管理区 / 星球过渡 / 管理流程 / 全局搜索（2026-10-27）](integration-P89-to-P97-ui.md#ev-p95) |  |
| P96 / `ev-p96` | P96 — 设置页改版与模型/用途接入（2026-10-28） | `partial`（原行 6275） | [P96 — 设置页改版与模型/用途接入（2026-10-28）](integration-P89-to-P97-ui.md#ev-p96) |  |
| P97 / `ev-p97` | P97 — 设置页视觉修复：去灰底 / 去药丸描边 / 删多余解释 + 对话页话题卡间距（2026-10-28） | `completed`（原行 6291） | [P97 — 设置页视觉修复：去灰底 / 去药丸描边 / 删多余解释 + 对话页话题卡间距（2026-10-28）](integration-P89-to-P97-ui.md#ev-p97) |  |

### A17 — 话题 P98–P113 与 0.3.3 发布；P112 两业务事件交错原文同文件保留（见 §五）（topics-settings-releases-P98-to-P113.md）

| 原编号 / 事件标识 | 原标题与日期 | 原Status | 定位 | 歧义/说明 |
| --- | --- | --- | --- | --- |
| P98 / `ev-p98` | P98 — 实体提炼证据目录修复（2026-11-09） | `completed`（原行 6305） | [P98 — 实体提炼证据目录修复（2026-11-09）](topics-settings-releases-P98-to-P113.md#ev-p98) |  |
| P99 / `ev-p99` | P99 — 输入区入口按钮在消息区与输入胶囊之间垂直居中（2026-11-09） | `completed`（原行 6314） | [P99 — 输入区入口按钮在消息区与输入胶囊之间垂直居中（2026-11-09）](topics-settings-releases-P98-to-P113.md#ev-p99) |  |
| P100 / `ev-p100` | P100 — 0.3.0 UI 与状态一致性修复（2026-11-09） | `completed`（原行 6322） | [P100 — 0.3.0 UI 与状态一致性修复（2026-11-09）](topics-settings-releases-P98-to-P113.md#ev-p100) |  |
| P101 / `ev-p101` | P101 — 话题判断与申请流程重构 + 全量后端测试提速（2026-11-10） | `partial`（原行 6356） | [P101 — 话题判断与申请流程重构 + 全量后端测试提速（2026-11-10）](topics-settings-releases-P98-to-P113.md#ev-p101) |  |
| P102 / `ev-p102` | P102 — 话题重构审查五项 P1 修复（2026-11-10 同日第二轮） | `partial`（原行 6365） | [P102 — 话题重构审查五项 P1 修复（2026-11-10 同日第二轮）](topics-settings-releases-P98-to-P113.md#ev-p102) |  |
| P103 / `ev-p103` | P103 — 话题重构审查十四项修复（2026-11-10 同日第三轮） | `partial`（原行 6389） | [P103 — 话题重构审查十四项修复（2026-11-10 同日第三轮）](topics-settings-releases-P98-to-P113.md#ev-p103) |  |
| P104 / `ev-p104` | P104 — 话题系统复核补修 R1—R4（2026-11-11 第四轮） | `partial`（原行 6406） | [P104 — 话题系统复核补修 R1—R4（2026-11-11 第四轮）](topics-settings-releases-P98-to-P113.md#ev-p104) |  |
| P105 / `ev-p105` | P105 — 话题系统结构整理：统一位置状态、导航命令身份与逻辑答案生命周期（2026-11-11 第五轮） | `partial`（原行 6420） | [P105 — 话题系统结构整理：统一位置状态、导航命令身份与逻辑答案生命周期（2026-11-11 第五轮）](topics-settings-releases-P98-to-P113.md#ev-p105) |  |
| P106 / `ev-p106` | P106 — 话题系统复核补修 R17：轮次受理依据 / 取消目标身份 / 原子导航 / 普通回答统一答案身份（2026-11-11 第六轮） | `completed`（原行 6436） | [P106 — 话题系统复核补修 R17：轮次受理依据 / 取消目标身份 / 原子导航 / 普通回答统一答案身份（2026-11-11 第六轮）](topics-settings-releases-P98-to-P113.md#ev-p106) |  |
| P107 / `ev-p107` | P107 — 话题系统复核补修 R18：互动板提交受理依据 / 普通回答保存失败可重试（2026-11-11 第七轮） | `completed`（原行 6453） | [P107 — 话题系统复核补修 R18：互动板提交受理依据 / 普通回答保存失败可重试（2026-11-11 第七轮）](topics-settings-releases-P98-to-P113.md#ev-p107) |  |
| P108 / `ev-p108` | P108 — 话题系统复核补修 R19：首次互动板默认话题 / 保存失败恢复清单可见性（2026-11-11 第八轮） | `completed`（原行 6467） | [P108 — 话题系统复核补修 R19：首次互动板默认话题 / 保存失败恢复清单可见性（2026-11-11 第八轮）](topics-settings-releases-P98-to-P113.md#ev-p108) |  |
| P109 / `ev-p109` | P109 — v0.3.1 发布（2026-11-11 第八轮之后的正式发布） | `completed`（原行 6480） | [P109 — v0.3.1 发布（2026-11-11 第八轮之后的正式发布）](topics-settings-releases-P98-to-P113.md#ev-p109) |  |
| P110 / `ev-p110` | P110 — v0.3.1 应用内更新 522 故障修复（2026-11-11） | `completed`（原行 6491） | [P110 — v0.3.1 应用内更新 522 故障修复（2026-11-11）](topics-settings-releases-P98-to-P113.md#ev-p110) |  |
| P111 / `ev-p111` | P111 — Windows 20px 自绘圆角窗口（0.3.2） | `partial`（原行 6500） | [P111 — Windows 20px 自绘圆角窗口（0.3.2）](topics-settings-releases-P98-to-P113.md#ev-p111) |  |
| P112 / `ev-p112-pm-records` | P112 — 0.3.2 PM 记录/反馈组：#12 / #57 / #68 / #69 / #91（2026-11-13） | `completed`（原行 6535） | [P112 — 0.3.2 PM 记录/反馈组：#12 / #57 / #68 / #69 / #91（2026-11-13）](topics-settings-releases-P98-to-P113.md#ev-p112-pm-records) | 重号；另一事件见 §四 |
| P112 / `ev-p112-settings-review` | P112 — 设置页逐项复核修复（2026-11-12 第十轮） | `partial`（原行 6518） | [P112 — 设置页逐项复核修复（2026-11-12 第十轮）](topics-settings-releases-P98-to-P113.md#ev-p112-settings-review) | 重号；partial 明确属设置组，见 §五 |
| P113 / `ev-p113` | P113 — v0.3.3 发布（2026-11-16） | `completed`（原行 6548） | [P113 — v0.3.3 发布（2026-11-16）](topics-settings-releases-P98-to-P113.md#ev-p113) |  |

### A18 — 原文后半互动底部操作区 P114a–P124（按原文顺序）及模型拆分/增量更新 P114b–P120b 等第二组重号记录；两种状态并存（interactive-tail-and-model-split-P114-to-P124.md）

| 原编号 / 事件标识 | 原标题与日期 | 原Status | 定位 | 歧义/说明 |
| --- | --- | --- | --- | --- |
| P114 / `ev-p114-ci-regression` | P114 — v0.3.3 CI 回归修复（首屏板面规范化 / 陈旧断言 / Linux 窗口层隔离）（2026-11-16） | `completed`（原行 6559） | [P114 — v0.3.3 CI 回归修复（首屏板面规范化 / 陈旧断言 / Linux 窗口层隔离）（2026-11-16）](interactive-tail-and-model-split-P114-to-P124.md#ev-p114-ci-regression) | 重号；另一事件见 §四 |
| P115 / `ev-p115-credential-billing` | P115 — 凭据厂商新增 Command Code / OpenCode，区分套餐与 API 调用（2026-11-17） | `completed`（原行 6568） | [P115 — 凭据厂商新增 Command Code / OpenCode，区分套餐与 API 调用（2026-11-17）](interactive-tail-and-model-split-P114-to-P124.md#ev-p115-credential-billing) | 重号；另一事件见 §四 |
| P116 / `ev-p116-release-v034` | P116 — v0.3.4 发布（2026-11-17） | `completed`（原行 6582） | [P116 — v0.3.4 发布（2026-11-17）](interactive-tail-and-model-split-P114-to-P124.md#ev-p116-release-v034) | 重号；另一事件见 §四 |
| P117 / `ev-p117-interactive-action-area` | P117 — 互动模式底部操作区重做（常驻把手 / 线框弧长揭示 / 玻璃面板 / 工具栏 rail）（2026-11-17） | `completed`（原行 6593） | [P117 — 互动模式底部操作区重做（常驻把手 / 线框弧长揭示 / 玻璃面板 / 工具栏 rail）（2026-11-17）](interactive-tail-and-model-split-P114-to-P124.md#ev-p117-interactive-action-area) | 重号；另一事件见 §四 |
| P118 / `ev-p118-bottom-area-motion` | P118 — 互动底部操作区动效修订：线框出现/消失同速非线性 + 消息随把手同步/下沉虚化（2026-11-22） | `completed`（原行 6607） | [P118 — 互动底部操作区动效修订：线框出现/消失同速非线性 + 消息随把手同步/下沉虚化（2026-11-22）](interactive-tail-and-model-split-P114-to-P124.md#ev-p118-bottom-area-motion) | 重号；另一事件见 §四 |
| P119 / `ev-p119-bottom-area-overflow` | P119 — 互动底部操作区：消息/滚动条溢到边框外修复 + 操作行左右对齐与右侧按钮统一（2026-11-22） | `completed`（原行 6623） | [P119 — 互动底部操作区：消息/滚动条溢到边框外修复 + 操作行左右对齐与右侧按钮统一（2026-11-22）](interactive-tail-and-model-split-P114-to-P124.md#ev-p119-bottom-area-overflow) | 重号；另一事件见 §四 |
| P120 / `ev-p120-bottom-area-inset` | P120 — 互动底部操作区：左右按钮组再向内收，外缘落进输入胶囊两端半圆（2026-11-23） | `completed`（原行 6637） | [P120 — 互动底部操作区：左右按钮组再向内收，外缘落进输入胶囊两端半圆（2026-11-23）](interactive-tail-and-model-split-P114-to-P124.md#ev-p120-bottom-area-inset) | 重号；另一事件见 §四 |
| P121 / `ev-p121` | P121 — 互动底部操作区：左右按钮统一为 28px 同款样式，按钮缩小换来与输入胶囊的间距（2026-11-24） | `completed`（原行 6650） | [P121 — 互动底部操作区：左右按钮统一为 28px 同款样式，按钮缩小换来与输入胶囊的间距（2026-11-24）](interactive-tail-and-model-split-P114-to-P124.md#ev-p121) |  |
| P122 / `ev-p122` | P122 — 对话页间距 v1：卡片/区块统一 12px、消息上下 12px、composer 两侧 gap 相等（2026-11-24） | `completed`（原行 6665） | [P122 — 对话页间距 v1：卡片/区块统一 12px、消息上下 12px、composer 两侧 gap 相等（2026-11-24）](interactive-tail-and-model-split-P114-to-P124.md#ev-p122) |  |
| P123 / `ev-p123` | P123 — 记忆星球页背景与对话页同色；互动把手改为默认洋红 / 选中白底洋红边（2026-11-24） | `completed`（原行 6684） | [P123 — 记忆星球页背景与对话页同色；互动把手改为默认洋红 / 选中白底洋红边（2026-11-24）](interactive-tail-and-model-split-P114-to-P124.md#ev-p123) |  |
| P124 / `ev-p124` | P124 — 星球页四项修复：打开不再弹「全局搜索」、管理态收起补左侧回归、窄窗模式按钮保持完整、开关稍慢（2026-11-24） | `completed`（原行 6700） | [P124 — 星球页四项修复：打开不再弹「全局搜索」、管理态收起补左侧回归、窄窗模式按钮保持完整、开关稍慢（2026-11-24）](interactive-tail-and-model-split-P114-to-P124.md#ev-p124) |  |
| P114 / `ev-p114-model-split-m1` | P114 — 模型拆分 M1：安装包去模型 + 内容寻址模型包（2026-11-30） | `completed`（原行 6722） | [P114 — 模型拆分 M1：安装包去模型 + 内容寻址模型包（2026-11-30）](interactive-tail-and-model-split-P114-to-P124.md#ev-p114-model-split-m1) | 重号；另一事件见 §四 |
| P115 / `ev-p115-model-pack-m2` | P115 — 模型包下载器与首启安装（2026-12-01） | `completed`（原行 6736） | [P115 — 模型包下载器与首启安装（2026-12-01）](interactive-tail-and-model-split-P114-to-P124.md#ev-p115-model-pack-m2) | 重号；另一事件见 §四 |
| P116 / `ev-p116-incremental-m3a1` | P116 — 增量更新 M3a-1：清单 v2、验签与 staging 下载（2026-12-01） | `partial`（原行 6749） | [P116 — 增量更新 M3a-1：清单 v2、验签与 staging 下载（2026-12-01）](interactive-tail-and-model-split-P114-to-P124.md#ev-p116-incremental-m3a1) | 重号；另一事件见 §四 |
| P117 / `ev-p117-incremental-m3a2` | P117 — 增量更新 M3a-2：替换/回滚/自愈 + qio-update-helper（2026-12-01） | `partial`（原行 6761） | [P117 — 增量更新 M3a-2：替换/回滚/自愈 + qio-update-helper（2026-12-01）](interactive-tail-and-model-split-P114-to-P124.md#ev-p117-incremental-m3a2) | 重号；另一事件见 §四 |
| P118 / `ev-p118-incremental-publish` | P118 — 增量更新发布流水线：清单 v2 生成、独立签名与上传（2026-12-01） | `partial`（原行 6778） | [P118 — 增量更新发布流水线：清单 v2 生成、独立签名与上传（2026-12-01）](interactive-tail-and-model-split-P114-to-P124.md#ev-p118-incremental-publish) | 重号；另一事件见 §四 |
| P119 / `ev-p119-incremental-m3b-fastcdc` | P119 — 增量更新 M3b：FastCDC 补丁的生成与应用（2026-12-01） | `completed`（原行 6790） | [P119 — 增量更新 M3b：FastCDC 补丁的生成与应用（2026-12-01）](interactive-tail-and-model-split-P114-to-P124.md#ev-p119-incremental-m3b-fastcdc) | 重号；另一事件见 §四 |
| P120 / `ev-p120-incremental-e2e-controlled` | P120 — 增量更新受控端到端（本地 HTTP + 一次性密钥，未发布）（2026-12-01） | `completed`（原行 6805） | [P120 — 增量更新受控端到端（本地 HTTP + 一次性密钥，未发布）（2026-12-01）](interactive-tail-and-model-split-P114-to-P124.md#ev-p120-incremental-e2e-controlled) | 重号；另一事件见 §四 |

### A19 — 术语/引用 P125–P130（P130 partial）与原文末尾三条无标题最后核对记录（terminology-P125-to-P130-and-tail.md）

| 原编号 / 事件标识 | 原标题与日期 | 原Status | 定位 | 歧义/说明 |
| --- | --- | --- | --- | --- |
| P125 / `ev-p125` | P125 — OpenCode 网关会话头：添加模型不再被 400 MissingSessionID 拦住（2026-12-03） | `completed`（原行 6816） | [P125 — OpenCode 网关会话头：添加模型不再被 400 MissingSessionID 拦住（2026-12-03）](terminology-P125-to-P130-and-tail.md#ev-p125) |  |
| P126 / `ev-p126` | P126 — v0.3.6 准备：合并 main、版本号与发布说明（2026-12-03） | `completed`（原行 6831） | [P126 — v0.3.6 准备：合并 main、版本号与发布说明（2026-12-03）](terminology-P125-to-P130-and-tail.md#ev-p126) |  |
| P127 / `ev-p127` | P127 — 安装 E2E 契约跟上模型拆分（2026-12-03） | `completed`（原行 6842） | [P127 — 安装 E2E 契约跟上模型拆分（2026-12-03）](terminology-P125-to-P130-and-tail.md#ev-p127) |  |
| P128 / `ev-p128` | P128 — 增量补丁自动接线：发布时自动找上一版树（2026-12-03） | `completed`（原行 6852） | [P128 — 增量补丁自动接线：发布时自动找上一版树（2026-12-03）](terminology-P125-to-P130-and-tail.md#ev-p128) |  |
| P129 / `ev-p129` | P129 — v0.3.6 发布完成；发布工具链两处缺陷（2026-12-03） | `completed`（原行 6862） | [P129 — v0.3.6 发布完成；发布工具链两处缺陷（2026-12-03）](terminology-P125-to-P130-and-tail.md#ev-p129) |  |
| P130 / `ev-p130` | P130 — QIO 0.3.6 四页前端改造：互动 / 对话 / 记忆星球 / 设置（PDF 01–14）（2026-12-05） | `partial`（原行 6871） | [P130 — QIO 0.3.6 四页前端改造：互动 / 对话 / 记忆星球 / 设置（PDF 01–14）（2026-12-05）](terminology-P125-to-P130-and-tail.md#ev-p130) |  |

### A20 — 性能冻结提交 6d0031ca 的 P134 与 P133 新增块（performance-P133-to-P134.md）

| 原编号 / 事件标识 | 原标题与日期 | 原Status | 定位 | 歧义/说明 |
| --- | --- | --- | --- | --- |
| P134 / `ev-p134` | P134 — 第三阶段 C：分段正式回答与长回复增量传输 / 渲染（2026-12-27） | `completed`（原行 10） | [P134 — 第三阶段 C：分段正式回答与长回复增量传输 / 渲染（2026-12-27）](performance-P133-to-P134.md#ev-p134) | R1–R5 与最终优化为同事件续段，均无第二个标准 Status |
| P133 / `ev-p133` | P133 — 第四阶段 4A 收尾与 4A3 实际性能瓶颈排查（2026-12-21） | `completed`（原行 18） | [P133 — 第四阶段 4A 收尾与 4A3 实际性能瓶颈排查（2026-12-21）](performance-P133-to-P134.md#ev-p133) | T6Pan 补测与 2026-12-28 最后核对同属 P133 |

### 3.1 编号说明与容易混淆的写法

- 上表是原文档所有带 M/P 编号的真实标题；各唯一编号仍保留一个正常条目，重号条目拆为各自标识。**原始编号未重新分配**。
- P25–P33 原属互动线的旧 P16–P24 轮次，并入 main 时改为 P25–P33；原通知保留在 [A06 的 `note-1533-interactive-renumbering`](milestones-interactive-P25-P35.md#note-1533-interactive-renumbering)。按旧号查互动线时不要跳到现 main 同号其他事件。P34 主线可靠性保留，真实模型旧稿的 P34 在整合时为 P35（见 A06）。
- 模型拆分/增量更新中的 `M1`、`M2`、`M3a-1`、`M3a-2`、`M3b` 是阶段名，不是产品里程碑 M0–M12（如模型拆分 M1=`ev-p114-model-split-m1`，产品 M1=存储层 `ev-m1`）。`P1-04`、`P1-1`、`P2-3` 等是话题修复子项，`#12`、`#46` 等是用户反馈/轮次项，不是里程碑 P1/P2 或 P12。

## 四、九组重复编号：各业务事件分别保留（P133/P134 不在此列）

事件索引转发锚点（供当前状态页按稳定事件标识直接定位本节两行的说明）：<a id="ev-p116-release-v034"></a><a id="ev-p116-incremental-m3a1"></a>

这九组是原文中编号被不同业务事件再次使用的真实记录，不是同一事件的状态更新；下表两行分别指向不同事件锚点。裸写 `P116` 等而没有上下文的旧引用无法确定唯一事件时，应同时看待该编号下的全部事件，不得任选其一。

| 编号 | 第一项事件（标识·原题·原Status·定位） | 第二项事件（标识·原题·原Status·定位） | 说明 |
| --- | --- | --- | --- |
| **P73** | `ev-p73-dialog-v2` · P73 — 对话页 v2：对话工作台（2026-10-22） · `completed`（原行 5748） · [定位](refactor-P69-P72-and-dialog-v2-P73.md#ev-p73-dialog-v2) | `ev-p73-r9-auth` · P73 — R9 统一授权 / 源文件引用 / 桌面关闭与退出（2026-10-22） · `partial`（原行 5839） · [定位](r9-P73-to-P88-authorization.md#ev-p73-r9-auth) | 见 A14 与 A15；裸 P73 常指对话页 v2，授权轮请带 R9/ev-p73-r9-auth 上下文 |
| **P112** | `ev-p112-pm-records` · P112 — 0.3.2 PM 记录/反馈组：#12 / #57 / #68 / #69 / #91（2026-11-13） · `completed`（原行 6535）；正文在 6535–6544 · [定位](topics-settings-releases-P98-to-P113.md#ev-p112-pm-records) | `ev-p112-settings-review` · P112 — 设置页逐项复核修复（2026-11-12 第十轮） · `partial`（原行 6518） · [定位](topics-settings-releases-P98-to-P113.md#ev-p112-settings-review) | 两业务事件原文交错同文件，归属证据与分段见 §五 |
| **P114** | `ev-p114-ci-regression` · P114 — v0.3.3 CI 回归修复（首屏板面规范化 / 陈旧断言 / Linux 窗口层隔离）（2026-11-16） · `completed`（原行 6559） · [定位](interactive-tail-and-model-split-P114-to-P124.md#ev-p114-ci-regression) | `ev-p114-model-split-m1` · P114 — 模型拆分 M1：安装包去模型 + 内容寻址模型包（2026-11-30） · `completed`（原行 6722） · [定位](interactive-tail-and-model-split-P114-to-P124.md#ev-p114-model-split-m1) | 同号不同主题；后者仅 M1 |
| **P115** | `ev-p115-credential-billing` · P115 — 凭据厂商新增 Command Code / OpenCode，区分套餐与 API 调用（2026-11-17） · `completed`（原行 6568） · [定位](interactive-tail-and-model-split-P114-to-P124.md#ev-p115-credential-billing) | `ev-p115-model-pack-m2` · P115 — 模型包下载器与首启安装（2026-12-01） · `completed`（原行 6736） · [定位](interactive-tail-and-model-split-P114-to-P124.md#ev-p115-model-pack-m2) | 同号不同主题；后者为 M2 |
| **P116** | `ev-p116-release-v034` · P116 — v0.3.4 发布（2026-11-17） · `completed`（原行 6582） · [定位](interactive-tail-and-model-split-P114-to-P124.md#ev-p116-release-v034) | `ev-p116-incremental-m3a1` · P116 — 增量更新 M3a-1：清单 v2、验签与 staging 下载（2026-12-01） · `partial`（原行 6749） · [定位](interactive-tail-and-model-split-P114-to-P124.md#ev-p116-incremental-m3a1) | 发布与增量更新开发是两项独立事件；裸 P116 指向两者，不合并状态 |
| **P117** | `ev-p117-interactive-action-area` · P117 — 互动模式底部操作区重做（常驻把手 / 线框弧长揭示 / 玻璃面板 / 工具栏 rail）（2026-11-17） · `completed`（原行 6593） · [定位](interactive-tail-and-model-split-P114-to-P124.md#ev-p117-interactive-action-area) | `ev-p117-incremental-m3a2` · P117 — 增量更新 M3a-2：替换/回滚/自愈 + qio-update-helper（2026-12-01） · `partial`（原行 6761） · [定位](interactive-tail-and-model-split-P114-to-P124.md#ev-p117-incremental-m3a2) | 两主题独立；后项原 Status 括注与正文有张力，原文均保留 |
| **P118** | `ev-p118-bottom-area-motion` · P118 — 互动底部操作区动效修订：线框出现/消失同速非线性 + 消息随把手同步/下沉虚化（2026-11-22） · `completed`（原行 6607） · [定位](interactive-tail-and-model-split-P114-to-P124.md#ev-p118-bottom-area-motion) | `ev-p118-incremental-publish` · P118 — 增量更新发布流水线：清单 v2 生成、独立签名与上传（2026-12-01） · `partial`（原行 6778） · [定位](interactive-tail-and-model-split-P114-to-P124.md#ev-p118-incremental-publish) | 两项独立 |
| **P119** | `ev-p119-bottom-area-overflow` · P119 — 互动底部操作区：消息/滚动条溢到边框外修复 + 操作行左右对齐与右侧按钮统一（2026-11-22） · `completed`（原行 6623） · [定位](interactive-tail-and-model-split-P114-to-P124.md#ev-p119-bottom-area-overflow) | `ev-p119-incremental-m3b-fastcdc` · P119 — 增量更新 M3b：FastCDC 补丁的生成与应用（2026-12-01） · `completed`（原行 6790） · [定位](interactive-tail-and-model-split-P114-to-P124.md#ev-p119-incremental-m3b-fastcdc) | 两项独立 |
| **P120** | `ev-p120-bottom-area-inset` · P120 — 互动底部操作区：左右按钮组再向内收，外缘落进输入胶囊两端半圆（2026-11-23） · `completed`（原行 6637） · [定位](interactive-tail-and-model-split-P114-to-P124.md#ev-p120-bottom-area-inset) | `ev-p120-incremental-e2e-controlled` · P120 — 增量更新受控端到端（本地 HTTP + 一次性密钥，未发布）（2026-12-01） · `completed`（原行 6805） · [定位](interactive-tail-and-model-split-P114-to-P124.md#ev-p120-incremental-e2e-controlled) | 两项独立；后者未发布 |

两组 P114–P120 在原文 A18 中先出现 v0.3.3 CI/互动底部操作线，P121–P124 后才出现模型拆分/增量更新组；这是原文顺序，未按日期重排。P115 第一事件提到 OpenCode 会话头当时尚未发送，其后续事实在 P125（2026-12-03），不回溯改写旧状态。

## 五、异常状态归属：P37、P112 与无机器 Status 的二级记录

### 5.1 P37（原 h2，确实有 Status：partial）

- [P37 — 统一文字卡 · 持续许可 · 卡片内真实预览 · 多媒体对话（2026-10-12）](h2-P36-P37-P38-interactive-materials.md#h2-p37-unified-cards-media)，原文第 4487–4553 行，`- **Status：** partial` 在原第 4489 行。
- 旧解析器只识别 `### M/P —` 标题，所以该二级标题没有建立 current，4489 这条真实 Status 未被消费。拆分后保留其独立事件和 `partial` 原词；不补造其他字段，不因后续可能的变化改判历史状态。当前功能情况看[当前功能实现状态](../features.md)。

### 5.2 二级 P36、P38、P68（有验收结论，无 Status 行；不补造）

- [h2 P36 — 互动模式可用性修复：材料解析、草稿提升与附件预览（2026-10-12）](h2-P36-P37-P38-interactive-materials.md#h2-p36-materials)：原文第 4304–4486 行；无 Status，正文六/八节有验证、未验证项与结论。
- [h3 P36 — 互动空间结构与自由尺寸调整（2026-10-13 第十一轮）](interactive-P39-to-P67.md#ev-p36)：原文第 4640–4682 行（按连续范围归档在 A12 开头），`completed` 在原第 4642 行；与上面的 h2 P36 是不同事件，不得合并。
- [h2 P38 — 会话模式的图片交付缺口修复（2026-10-13）](h2-P36-P37-P38-interactive-materials.md#h2-p38-image-delivery)：原文第 4554–4639 行；无 Status，第八节验证及后续复验边界属当时验收结论。
- [h2 P68 — 第三方组件声明与分发合规（2026-10-17）](compliance-P68.md#h2-p68-third-party-compliance)：原文第 5527–5581 行；无 Status，第三节为验证结果、第四节为边界。

### 5.3 P112 两段交错的归属与结构处理（已确认）

- 原文结构：6509 是 **PM 记录/反馈组** 标题，随后 6516 出现 **设置页逐项复核** 标题；设置块到 6534 含 `partial`（原 6518，限定 Windows 实装安装/更新时序、真实 Tauri 窗口层待核对）；6535 出现单独 `completed`，6536–6544 却是记录/反馈组的基线、分支、#12/#57/#68/#69/#91、验证与证据。
- 归属证据（定向 `git blame`，基线 `64f0f01b`）：提交 `40593613a54686c918482d7f7863219438f454a8`（「docs(status): P112 设置页逐项复核修复…」，2026-11-13 00:19）只引入 6516–6534 设置块；提交 `30575cebcf942b7c0a4f137996554c962d35a8de`（「docs(status): 0.3.2 PM 记录/反馈组 #12/#57/#68/#69/#91 本地交付与边界」，同日 12:55）同时引入 6509 记录组标题、6535 `completed` 与 6536–6544 记录组正文。该提交 diff 确认将原先独立完整的记录组「标题+completed+正文」改成标题留在前、正文移到设置块之后。因此 **`partial` 属设置组（`ev-p112-settings-review`），`completed` 属 PM 记录/反馈组（`ev-p112-pm-records`）**。
- 原状态全部保留：旧解析器先读取设置组 `partial` 后清空 current，后面的 `completed` 无新标准标题可归属而被丢弃；旧字典的 P112=partial 只来自设置组，并不表示设置组被后续状态改判，也不表示记录组没有状态。详见 [A17 的 P112 段落](topics-settings-releases-P98-to-P113.md#ev-p112-pm-records)。
- 迁移方式：**不改写、不移动原文、不补造作者未写的 Status**。A17 中保持原物理顺序；索引将一个记录组事件映射到两段原文范围 `[6509..6514]`（原空标题与空行）与 `[6535..6544]`（原 completed、正文），设置组映射 `[6516..6534]`。A17 在第 6509 原行前放 `ev-p112-pm-records`，在第 6535 原行前加 `ev-p112-pm-records-status`，在第 6516 原行前放 `ev-p112-settings-review`。两事件可分别定位，不需要按标题机械切块。
- 这属于依据原提交的归属校正，不改两条原始结论、不改变其验证边界，也不把当时 `partial`/`completed` 提升为当前产品验收结论。

### 5.4 A20 的 P134 续段（R1–R5、最终优化）

- 性能冻结的 `docs/status.md` 中 R1–R5 与最终优化是 P134 标题后的两个粗体日期段，原文无新标题、无新编号、无第二个标准 Status 字段；它们不是两个新事件，也不另造重复编号表或历史状态。归档中以辅助锚点 `ev-p134-r1-r5`、`ev-p134-final-optimization` 定位，属于 `ev-p134` 事件块内的续段。
- P133 的 T6Pan 补测与最后核对同属 `ev-p133`；T6Pan 是 P133 已记录的历史补测，不是本次新增实验。
- A20 的 2026-12-28 改动来自性能分支自身的收尾记录，与文档治理 A19 的 2026-12-12 原文不是同一事件，也不以 A19 替代 A20。

## 六、无 M/P 编号的历史记录与尾注

### 6.1 有真实 ## 二级标题的历史日志／专题（按原文位置）

| 原行号与显式锚点 | 原真实标题 | 归档定位 |
| --- | --- | --- |
| 原行 2041 · `snapshot-unfinished` | 尚未完成 | [尚未完成](snapshot-unfinished-and-method.md#snapshot-unfinished) |
| 原行 2147 · `snapshot-check-method` | 核对方法 | [核对方法](snapshot-unfinished-and-method.md#snapshot-check-method) |
| 原行 2173 · `log-fragment-redesign-20260921` | 本轮变更：Fragment 重设计（2026-09-21 起） | [本轮变更：Fragment 重设计（2026-09-21 起）](log-2026-09-21-to-10-02-reliability.md#log-fragment-redesign-20260921) |
| 原行 2229 · `log-tool-call-history-20260924` | 本轮变更：工具调用历史（2026-09-24） | [本轮变更：工具调用历史（2026-09-24）](log-2026-09-21-to-10-02-reliability.md#log-tool-call-history-20260924) |
| 原行 2271 · `log-borderless-window-20261013` | 本轮变更：无边框窗口与自定义标题条（2026-10-13） | [本轮变更：无边框窗口与自定义标题条（2026-10-13）](log-2026-09-21-to-10-02-reliability.md#log-borderless-window-20261013) |
| 原行 2307 · `log-windows-rounded-window-20261112` | 本轮变更：Windows 20px 自绘圆角窗口（0.3.2，2026-11-12） | [本轮变更：Windows 20px 自绘圆角窗口（0.3.2，2026-11-12）](log-2026-09-21-to-10-02-reliability.md#log-windows-rounded-window-20261112) |
| 原行 2333 · `log-startup-hardening-20260925` | 本轮变更：启动加固（2026-09-25） | [本轮变更：启动加固（2026-09-25）](log-2026-09-21-to-10-02-reliability.md#log-startup-hardening-20260925) |
| 原行 2366 · `log-tool-failures-20260924` | 本轮变更：工具失败与静默失败加固（2026-09-24） | [本轮变更：工具失败与静默失败加固（2026-09-24）](log-2026-09-21-to-10-02-reliability.md#log-tool-failures-20260924) |
| 原行 2400 · `log-secret-confirm-overflow-20260929` | 本轮变更：确认之前不外发已存的 Key 与摘要超限（2026-09-29） | [本轮变更：确认之前不外发已存的 Key 与摘要超限（2026-09-29）](log-2026-09-21-to-10-02-reliability.md#log-secret-confirm-overflow-20260929) |
| 原行 2422 · `log-windows-check-usage-cancel-20260929` | 本轮变更：Windows 检查、用量累计与「停止」真取消（2026-09-29） | [本轮变更：Windows 检查、用量累计与「停止」真取消（2026-09-29）](log-2026-09-21-to-10-02-reliability.md#log-windows-check-usage-cancel-20260929) |
| 原行 2445 · `log-tool-dev-reliability-phase1-20260929` | 本轮变更：工具开发规范与可靠性修复 · 第一阶段（2026-09-29） | [本轮变更：工具开发规范与可靠性修复 · 第一阶段（2026-09-29）](log-2026-09-21-to-10-02-reliability.md#log-tool-dev-reliability-phase1-20260929) |
| 原行 2469 · `log-tool-worker-mode-20260929` | 本轮变更：工具 worker 模式（2026-09-29） | [本轮变更：工具 worker 模式（2026-09-29）](log-2026-09-21-to-10-02-reliability.md#log-tool-worker-mode-20260929) |
| 原行 2498 · `log-phase1-closeout-trust-protocol-20260930` | 本轮变更：第一阶段收尾 · 可信状态与执行协议（2026-09-30） | [本轮变更：第一阶段收尾 · 可信状态与执行协议（2026-09-30）](log-2026-09-21-to-10-02-reliability.md#log-phase1-closeout-trust-protocol-20260930) |
| 原行 2528 · `log-final-conclusion-fact-correction-20260930` | 本轮变更：最终结论的事实校正（2026-09-30） | [本轮变更：最终结论的事实校正（2026-09-30）](log-2026-09-21-to-10-02-reliability.md#log-final-conclusion-fact-correction-20260930) |
| 原行 2552 · `log-conclusion-marks-created-wording-20260930` | 本轮变更：结论标记与「已创建」文案（2026-09-30） | [本轮变更：结论标记与「已创建」文案（2026-09-30）](log-2026-09-21-to-10-02-reliability.md#log-conclusion-marks-created-wording-20260930) |
| 原行 2568 · `log-approval-across-restart-20260930` | 本轮变更：审批跨重启（2026-09-30，B 批前半） | [本轮变更：审批跨重启（2026-09-30，B 批前半）](log-2026-09-21-to-10-02-reliability.md#log-approval-across-restart-20260930) |
| 原行 2632 · `log-test-preauthorization-20260930` | 本轮变更：测试前授权（2026-09-30） | [本轮变更：测试前授权（2026-09-30）](log-2026-09-21-to-10-02-reliability.md#log-test-preauthorization-20260930) |
| 原行 2657 · `log-saved-conversation-fulltext-search-20260930` | 本轮变更：已保存对话的原文检索（2026-09-30） | [本轮变更：已保存对话的原文检索（2026-09-30）](log-2026-09-21-to-10-02-reliability.md#log-saved-conversation-fulltext-search-20260930) |
| 原行 2684 · `log-multi-file-project-dependency-contract-20260930` | 本轮变更：多文件项目与依赖契约（2026-09-30） | [本轮变更：多文件项目与依赖契约（2026-09-30）](log-2026-09-21-to-10-02-reliability.md#log-multi-file-project-dependency-contract-20260930) |
| 原行 2711 · `log-dev-conventions-injection-20260930` | 本轮变更：开发规范分节注入（2026-09-30） | [本轮变更：开发规范分节注入（2026-09-30）](log-2026-09-21-to-10-02-reliability.md#log-dev-conventions-injection-20260930) |
| 原行 2730 · `log-scope-auth-query-revoke-20260930` | 本轮变更：范围授权的查询与撤销（2026-09-30） | [本轮变更：范围授权的查询与撤销（2026-09-30）](log-2026-09-21-to-10-02-reliability.md#log-scope-auth-query-revoke-20260930) |
| 原行 2753 · `log-evidence-progress-no-progress-pause-20260930` | 本轮变更：有证据的进展判断与无进展暂停（2026-09-30） | [本轮变更：有证据的进展判断与无进展暂停（2026-09-30）](log-2026-09-21-to-10-02-reliability.md#log-evidence-progress-no-progress-pause-20260930) |
| 原行 2782 · `log-project-python-env-20260930` | 本轮变更：项目级依赖环境（按需受管的 Python）（2026-09-30） | [本轮变更：项目级依赖环境（按需受管的 Python）（2026-09-30）](log-2026-09-21-to-10-02-reliability.md#log-project-python-env-20260930) |
| 原行 2808 · `log-real-ui-acceptance-20261002` | 真机界面验收（2026-10-02） | [真机界面验收（2026-10-02）](log-2026-09-21-to-10-02-reliability.md#log-real-ui-acceptance-20261002) |
| 原行 2840 · `log-frozen-artifact-check-20261002` | 冻结产物验证（2026-10-02） | [冻结产物验证（2026-10-02）](log-2026-09-21-to-10-02-reliability.md#log-frozen-artifact-check-20261002) |
| 原行 2863 · `log-reliability-convergence-20261002` | 本轮变更：可靠性收敛（2026-10-02） | [本轮变更：可靠性收敛（2026-10-02）](log-2026-09-21-to-10-02-reliability.md#log-reliability-convergence-20261002) |
| 原行 2939 · `log-product-closeout-phase2-20261002` | 本轮变更：产品化收尾（2026-10-02 第二阶段） | [本轮变更：产品化收尾（2026-10-02 第二阶段）](log-2026-10-02-to-10-05-product-closeout.md#log-product-closeout-phase2-20261002) |
| 原行 3062 · `log-product-closeout-phase3-20261003` | 本轮变更：第三阶段（2026-10-03）——把「已知但没答案」的问题变成有答案 | [本轮变更：第三阶段（2026-10-03）——把「已知但没答案」的问题变成有答案](log-2026-10-02-to-10-05-product-closeout.md#log-product-closeout-phase3-20261003) |
| 原行 3324 · `log-abandon-unfinished-dev-tasks-20261004` | 本轮变更：放弃未完成的开发任务 + 未完成任务列表滚动（2026-10-04） | [本轮变更：放弃未完成的开发任务 + 未完成任务列表滚动（2026-10-04）](log-2026-10-02-to-10-05-product-closeout.md#log-abandon-unfinished-dev-tasks-20261004) |
| 原行 3453 · `log-abandon-dev-gaps-20261004` | 本轮变更：放弃开发的两个缺口（2026-10-04） | [本轮变更：放弃开发的两个缺口（2026-10-04）](log-2026-10-02-to-10-05-product-closeout.md#log-abandon-dev-gaps-20261004) |
| 原行 3536 · `log-jank-race-return-latest-20261005` | 本轮变更：卡顿竞态与「回到最新消息」按钮（2026-10-05） | [本轮变更：卡顿竞态与「回到最新消息」按钮（2026-10-05）](log-2026-10-02-to-10-05-product-closeout.md#log-jank-race-return-latest-20261005) |
| 原行 3658 · `log-main-reliability-memory-budget-20261009` | 本轮变更：main 可靠性、记忆一致性与预算记账（2026-10-09） | [本轮变更：main 可靠性、记忆一致性与预算记账（2026-10-09）](log-2026-10-09-to-10-11-main-integrations.md#log-main-reliability-memory-budget-20261009) |
| 原行 3808 · `log-history-data-recovery-source-protection-close-20261010` | 本轮变更：历史数据可恢复、来源保护与关闭真实性（2026-10-10） | [本轮变更：历史数据可恢复、来源保护与关闭真实性（2026-10-10）](log-2026-10-09-to-10-11-main-integrations.md#log-history-data-recovery-source-protection-close-20261010) |
| 原行 3953 · `log-attachments-send-boundary-20261010` | 本轮变更：附件与发送边界收口（2026-10-10） | [本轮变更：附件与发送边界收口（2026-10-10）](log-2026-10-09-to-10-11-main-integrations.md#log-attachments-send-boundary-20261010) |
| 原行 4050 · `log-closeout-recovery-entry-source-protection-20261010` | 本轮收口：恢复入口、来源保护与前端一致性（F01–F10，2026-10-10） | [本轮收口：恢复入口、来源保护与前端一致性（F01–F10，2026-10-10）](log-2026-10-09-to-10-11-main-integrations.md#log-closeout-recovery-entry-source-protection-20261010) |
| 原行 4164 · `log-permissions-real-behavior-errors-send-state-20261009` | 本轮变更：权限与真实行为一致、报错不泄漏、失败如实收尾、发送状态不被迟到消息改错（2026-10-09） | [本轮变更：权限与真实行为一致、报错不泄漏、失败如实收尾、发送状态不被迟到消息改错（2026-10-09）](log-2026-10-09-to-10-11-main-integrations.md#log-permissions-real-behavior-errors-send-state-20261009) |
| 原行 4190 · `log-integration-streaming-main-20261011` | 集成：流式回复修复线并入 main（2026-10-11） | [集成：流式回复修复线并入 main（2026-10-11）](log-2026-10-09-to-10-11-main-integrations.md#log-integration-streaming-main-20261011) |
| 原行 4280 · `log-integration-interactive-main-20261011` | 集成：互动模式线并入 main（2026-10-11） | [集成：互动模式线并入 main（2026-10-11）](log-2026-10-09-to-10-11-main-integrations.md#log-integration-interactive-main-20261011) |

标为容器/旧口径的 [`h2-status-rules`](milestones-product-M0-M12.md#h2-status-rules)、[`container-product-milestones`](milestones-product-M0-M12.md#container-product-milestones)、[`container-engineering-strengthening`](milestones-engineering-P1-P24.md#container-engineering-strengthening) 只是原文档的组织标题，不是独立开发事件。

### 6.2 原文顶部无编号滚动日志与续段

顶部原 35–342 行的大量「最后核对」摘要和被挤出的无标题续段未附 M/P 编号；它们没有单独原 Status，本索引按**真实日期/首句与原行号**提供入口。首句摘录只是检索线索，完整原文见对应归档锚点（不把首段续号误当作完整事件边界）。未标日期的续段保留在原归档中并注明“续段”。

**A01 · [rollup-2026-12-03-to-12-15.md](rollup-2026-12-03-to-12-15.md)**（1–127）

- [原行 35](rollup-2026-12-03-to-12-15.md#rollup-35) — 2026-12-15 · 0.3.8 第二阶段收尾修复 R1—R4 交付
- [原行 37](rollup-2026-12-03-to-12-15.md#rollup-37) — 2026-12-15 · 0.3.8 第二阶段收尾 P1：历史页补齐缺失的后续执行记录；只做定向回归与
- [原行 39](rollup-2026-12-03-to-12-15.md#rollup-39) — 2026-12-15 · 0.3.8 第二阶段：互动板保存路径与对象版本计算、长对话历史消息分页、历史
- [原行 41](rollup-2026-12-03-to-12-15.md#rollup-41) — 2026-12-14 · 0.3.8 第一阶段最后一轮定向修复：重连触发的待答读取不再覆盖「之后才到达
- [原行 43](rollup-2026-12-03-to-12-15.md#rollup-43) — 2026-12-14 · 0.3.8 第一阶段收尾：待答通知服务端丢失后的恢复核对、Windows 流
- [原行 45](rollup-2026-12-03-to-12-15.md#rollup-45) — 2026-12-14 · 0.3.8 第一阶段：成果卡迟到失败漏刷修复 + 话题指纹/检索、互动板逐卡
- [原行 47](rollup-2026-12-03-to-12-15.md#rollup-47) — 2026-12-13 · 0.3.8 #2 成果卡自动同步的最后两个缺陷：读取失败的同一版本事件可重新
- [原行 48](rollup-2026-12-03-to-12-15.md#rollup-48) — 2026-12-13 · 0.3.8 实测 17 项问题修复：成果卡与引用实时出现、重启后文件卡可读、
- [原行 50](rollup-2026-12-03-to-12-15.md#rollup-50) — 2026-12-13 · 逐卡引用回执合并修复：同一轮里 `references` 显式版本与 `ca
- [原行 52](rollup-2026-12-03-to-12-15.md#rollup-52) — 2026-12-12 · 统一提问工具与待回答流程：ask_user 弹窗整组问答、实例级待答门禁、普
- [原行 54](rollup-2026-12-03-to-12-15.md#rollup-54) — 2026-12-12 · 命令默认落在本轮临时目录；本轮结束删除，删除前把未保存清单交给模型，模型可用
- [原行 55](rollup-2026-12-03-to-12-15.md#rollup-55) — 2026-12-12 · 材料副本搬出用户工作区：浏览器上传/剪贴板材料落到应用数据目录的 mater
- [原行 56](rollup-2026-12-03-to-12-15.md#rollup-56) — 2026-12-12 · 提交消息与改动摘要改说「文字卡」：模型不再把 note_added 理解成「
- [原行 57](rollup-2026-12-03-to-12-15.md#rollup-57) — 2026-12-11 · 互动程序轮（板面提交 / 意图续作）失败后「重试」不再掉回内部原文：按原轮已
- [原行 58](rollup-2026-12-03-to-12-15.md#rollup-58) — 2026-12-11 · 成果卡（kind="reply"）原位富文本编辑接通：在已排版的 Markd
- [原行 59](rollup-2026-12-03-to-12-15.md#rollup-59) — 2026-12-08 · v0.3.8 已发布：修复 0.3.6/0.3.7 的增量更新中断，并暂时下
- [原行 60](rollup-2026-12-03-to-12-15.md#rollup-60) — 2026-12-08 · v0.3.7 已发布（无 Authenticode，与 0.3.5/0.3.
- [原行 62](rollup-2026-12-03-to-12-15.md#rollup-62) — 2026-12-08 · 0.3.7 发布前剩余三项：增量版本核对（客户端）、发布闸门覆盖增量清单 +
- [原行 64](rollup-2026-12-03-to-12-15.md#rollup-64) — 2026-12-08 · 本地语义检索模型热接：模型包下完即可用，不再要求重启应用；首启不阻塞、向导内
- [原行 66](rollup-2026-12-03-to-12-15.md#rollup-66) — 2026-12-08 · 合入 main 前的 R29/0.3.6 尾巴：首次引导布局与门禁、凭据草稿
- [原行 68](rollup-2026-12-03-to-12-15.md#rollup-68) — 2026-12-08 · R29 卡片引用清理状态同步：分页已反映改绑时以服务端最新状态为准；只做定向
- [原行 70](rollup-2026-12-03-to-12-15.md#rollup-70) — 2026-12-08 · R29 卡片引用跨页同步：星球页改绑 / 移除后已加载聊天立即跟随；只做定向
- [原行 72](rollup-2026-12-03-to-12-15.md#rollup-72) — 2026-12-08 · QIO 四页 UI 改版 × R29 多互动板集成分支完成合并、交叉定向、唯
- [原行 73](rollup-2026-12-03-to-12-15.md#rollup-73) — 2026-12-07 · R29 修复轮：目标板展开可见性 / 引用版本锁定 / 改绑 / 移除同步；
- [原行 75](rollup-2026-12-03-to-12-15.md#rollup-75) — 2026-12-07 · R29 多板与话题转场：一话题一板、三段非线性转场与卡片级历史引用实现完成；
- [原行 77](rollup-2026-12-03-to-12-15.md#rollup-77) — 2026-12-06 · QIO 0.3.6 四页前端改造第三轮返修（文字卡保存恢复 / 删除提交详情
- [原行 79](rollup-2026-12-03-to-12-15.md#rollup-79) — 2026-12-05 · QIO 0.3.6 四页前端改造（PDF 01–14）完成实现、定向回归与真
- [原行 81](rollup-2026-12-03-to-12-15.md#rollup-81) — 2026-12-05 · 首次引导与重置 QIO 集成分支已同步 main `584412fd`，两个
- [原行 83](rollup-2026-12-03-to-12-15.md#rollup-83) — 2026-12-05 · 互动模式「模式切换」位置修正
- [原行 85](rollup-2026-12-03-to-12-15.md#rollup-85) — 2026-12-05 · #14 第二轮：交互卸载在关闭实例前确认
- [原行 87](rollup-2026-12-03-to-12-15.md#rollup-87) — 2026-12-05 · #11 Windows Authenticode 签名与「最终字节验签」按行
- [原行 88](rollup-2026-12-03-to-12-15.md#rollup-88) — 2026-12-04 · #14 卸载控制流从 0.3.5 按提交移植
- [原行 90](rollup-2026-12-03-to-12-15.md#rollup-90) — 2026-12-04 · 从 0.3.5 回归分支按提交移植 #7/#9 建卡与 #10「查看全部」
- [原行 92](rollup-2026-12-03-to-12-15.md#rollup-92) — 2026-12-04 · 集成分支 `integrate/qio036-conversation-se
- [原行 94](rollup-2026-12-03-to-12-15.md#rollup-94) — 2026-12-04 · 对话界面与设置页定向修复（01–07、09–12）完成实现、定向回归、类型检
- [原行 97](rollup-2026-12-03-to-12-15.md#rollup-97) — 2026-12-04 · 重置恢复与追问知识去重三项返修完成；开发壳隔离数据域 E2E 通过；Wind
- [原行 98](rollup-2026-12-03-to-12-15.md#rollup-98) — 2026-12-03 · 完整重置与首次引导复查五项返修完成；开发壳隔离数据域 E2E 通过；Wind
- [原行 99](rollup-2026-12-03-to-12-15.md#rollup-99) — 2026-12-03 · 首次引导追问答案保存 + 新增「重置 QIO」实现与开发壳真机验收完成
- [原行 100](rollup-2026-12-03-to-12-15.md#rollup-100) — 2026-12-03 · 模型包下载器已落地（M2）：多源 + Range 续传 + 整包/逐文件 s
- [原行 102](rollup-2026-12-03-to-12-15.md#rollup-102) — 续段 · ① **本轮发布内容**：互动板面从「有限滚动模型」换成「视口 + 世界
- [原行 104](rollup-2026-12-03-to-12-15.md#rollup-104) — 续段 · ② **发布过程中修掉的三条测试脆弱点（都不是产品缺陷）**：**(1)
- [原行 106](rollup-2026-12-03-to-12-15.md#rollup-106) — 续段 · ③ **本轮实际跑过的验证**：`cd frontend`；定向三批 `
- [原行 108](rollup-2026-12-03-to-12-15.md#rollup-108) — 续段 · ④ **本地窗口验收（真实 Edge + CDP + 真实后端）**：空
- [原行 110](rollup-2026-12-03-to-12-15.md#rollup-110) — 续段 · ⑤ **发布产物与闸门**：`QIO_0.3.5_x64-setup.e
- [原行 112](rollup-2026-12-03-to-12-15.md#rollup-112) — 续段 · ⑥ **诚实边界**：发布闸门只覆盖本地可判定的项目；**安装 → 首次
- [原行 114](rollup-2026-12-03-to-12-15.md#rollup-114) — 续段 · ① **替换有限滚动模型**：`InteractiveWorkspace
- [原行 116](rollup-2026-12-03-to-12-15.md#rollup-116) — 续段 · ② **统一坐标换算**：复用 `interactive/viewpor
- [原行 118](rollup-2026-12-03-to-12-15.md#rollup-118) — 续段 · ③ **点阵 / 卡片 / 新卡落点接到同一视野**：点阵铺在 `.bo
- [原行 120](rollup-2026-12-03-to-12-15.md#rollup-120) — 续段 · ④ **「查看全部」**：`BoardToolbar` 新增常驻按钮 `
- [原行 122](rollup-2026-12-03-to-12-15.md#rollup-122) — 续段 · ⑤ **本轮实际跑过的本地验证（只定向，未跑全量 / 未触发 CI /
- [原行 124](rollup-2026-12-03-to-12-15.md#rollup-124) — 续段 · ⑥ **本地窗口验收（真实 Edge + CDP，正式互动页 `/int
- [原行 126](rollup-2026-12-03-to-12-15.md#rollup-126) — 续段 · ⑦ **诚实边界**：本轮按用户要求**只做本地定向回归与相邻逻辑测试*

**A02 · [rollup-2026-11-11-to-11-17-pm032.md](rollup-2026-11-11-to-11-17-pm032.md)**（128–240）

- [原行 128](rollup-2026-11-11-to-11-17-pm032.md#rollup-128) — 2026-11-17 · 凭据厂商新增 Command Code / OpenCode（套餐 vs A
- [原行 130](rollup-2026-11-11-to-11-17-pm032.md#rollup-130) — 2026-11-16 · QIO 0.3.2 · #46 第十轮返修（正式构建固定产品锁名 / 查证成
- [原行 132](rollup-2026-11-11-to-11-17-pm032.md#rollup-132) — 续段 · ① **本轮三项修复**：**(1) 正式构建固定产品锁名** —— `
- [原行 133](rollup-2026-11-11-to-11-17-pm032.md#rollup-133) — 续段 · ② **逐项结果（先红后绿；红基线 = _q46-r10-baselin
- [原行 134](rollup-2026-11-11-to-11-17-pm032.md#rollup-134) — 续段 · ③ **本轮实际跑过的本地验证**：`cd frontend`；`npx
- [原行 135](rollup-2026-11-11-to-11-17-pm032.md#rollup-135) — 续段 · ④ **Windows 安装版验收（本轮另构造 0.3.3 未签名测试产
- [原行 136](rollup-2026-11-11-to-11-17-pm032.md#rollup-136) — 续段 · ⑤ **已知限制 / 未验证**：未跑前后端全量、未触发 CI、未合并
- [原行 138](rollup-2026-11-11-to-11-17-pm032.md#rollup-138) — 2026-11-16 · QIO 0.3.2 · #46 第九轮修复（桌面全机单实例 / 删除跨标签页
- [原行 140](rollup-2026-11-11-to-11-17-pm032.md#rollup-140) — 续段 · ① **本轮修复**：**(1) 桌面全机单实例** —— 新增 `fr
- [原行 142](rollup-2026-11-11-to-11-17-pm032.md#rollup-142) — 续段 · ② **逐项结果（先红后绿；红基线独立 worktree、产品代码零改动
- [原行 143](rollup-2026-11-11-to-11-17-pm032.md#rollup-143) — 续段 · ③ **本地定向测试与类型检查（本轮实际跑过的命令与结果）**：`cd
- [原行 144](rollup-2026-11-11-to-11-17-pm032.md#rollup-144) — 续段 · ④ **Windows 安装版真机验收（在 0.3.2 安装目录上替换为
- [原行 145](rollup-2026-11-11-to-11-17-pm032.md#rollup-145) — 续段 · ⑤ **已知限制 / 未验证**：未跑前后端全量、未触发 CI、未合并
- [原行 147](rollup-2026-11-11-to-11-17-pm032.md#rollup-147) — 2026-11-16 · QIO 0.3.2 · #46 第八轮修复（提交归属原板 / 草稿清除与读取
- [原行 149](rollup-2026-11-11-to-11-17-pm032.md#rollup-149) — 续段 · ① **本轮修复（主要入口 `frontend/src/stores/i
- [原行 151](rollup-2026-11-11-to-11-17-pm032.md#rollup-151) — 续段 · ② **逐项结果（先红后绿；红基线在 c9fedc60 的独立 deta
- [原行 153](rollup-2026-11-11-to-11-17-pm032.md#rollup-153) — 续段 · ③ **本地定向测试与类型检查（本轮实际跑过的命令与结果）**：`cd
- [原行 155](rollup-2026-11-11-to-11-17-pm032.md#rollup-155) — 续段 · ④ **真实浏览器验收（隔离本地后端 + 系统 Edge headles
- [原行 157](rollup-2026-11-11-to-11-17-pm032.md#rollup-157) — 续段 · ⑤ **推送与边界**：本轮实现 + 定向用例 + 证据已提交 `cf1
- [原行 159](rollup-2026-11-11-to-11-17-pm032.md#rollup-159) — 2026-11-15 · QIO 0.3.2 · #46 第七轮修复（草稿版本归属 / 后台保存上限
- [原行 161](rollup-2026-11-11-to-11-17-pm032.md#rollup-161) — 续段 · ① **本轮修复（主要入口 `frontend/src/stores/i
- [原行 163](rollup-2026-11-11-to-11-17-pm032.md#rollup-163) — 续段 · ② **逐项结果（store / 组件层，红 → 绿；红基线在 0dbc
- [原行 165](rollup-2026-11-11-to-11-17-pm032.md#rollup-165) — 续段 · ③ **本地定向测试与类型检查（本轮实际跑过的命令与结果）**：`cd
- [原行 167](rollup-2026-11-11-to-11-17-pm032.md#rollup-167) — 续段 · ④ **真实浏览器验收（隔离本地后端 + 系统 Edge headles
- [原行 169](rollup-2026-11-11-to-11-17-pm032.md#rollup-169) — 续段 · \| 项 \| 场景 \| 基线 → 最终 \| 关键事实（最终运行） \|
- [原行 170](rollup-2026-11-11-to-11-17-pm032.md#rollup-170) — 续段 · \| --- \| --- \| --- \| --- \|
- [原行 171](rollup-2026-11-11-to-11-17-pm032.md#rollup-171) — 续段 · \| 1 \| 草稿双窗口并发 \| FAIL → **PASS** \| 请求
- [原行 172](rollup-2026-11-11-to-11-17-pm032.md#rollup-172) — 续段 · \| 2 \| 正式保存后台成功清旧草稿 \| PASS → **PASS**
- [原行 173](rollup-2026-11-11-to-11-17-pm032.md#rollup-173) — 续段 · \| 3 \| 后台冲突计入上限 \| FAIL → **PASS** \| 恰
- [原行 174](rollup-2026-11-11-to-11-17-pm032.md#rollup-174) — 续段 · \| 4 \| 预判乱序（三种顺序） \| OBSERVE → **PASS*
- [原行 175](rollup-2026-11-11-to-11-17-pm032.md#rollup-175) — 续段 · \| 5 \| 确认提示不串板 \| PASS → **PASS** \| B
- [原行 176](rollup-2026-11-11-to-11-17-pm032.md#rollup-176) — 续段 · \| 6 \| 撤回重试 \| FAIL → **PASS** \| 回读失败后
- [原行 177](rollup-2026-11-11-to-11-17-pm032.md#rollup-177) — 续段 · \| 6b \| B 撤回失败晚于 A 撤回开始 \| PASS → **PA
- [原行 178](rollup-2026-11-11-to-11-17-pm032.md#rollup-178) — 续段 · \| 7 \| 任务隔离 \| PASS → **PASS** \| B 有运行
- [原行 179](rollup-2026-11-11-to-11-17-pm032.md#rollup-179) — 续段 · \| 8 \| 附件状态与重试 \| FAIL → **PASS** \| 上传
- [原行 180](rollup-2026-11-11-to-11-17-pm032.md#rollup-180) — 续段 · \| 9 \| 批量导入 \| FAIL → **PASS** \| 写入失败时
- [原行 181](rollup-2026-11-11-to-11-17-pm032.md#rollup-181) — 续段 · \| 10 \| 原始路径回归 \| PASS → **PASS** \| 上传
- [原行 183](rollup-2026-11-11-to-11-17-pm032.md#rollup-183) — 续段 · 浏览器用例均断言按钮**真实出现、可点击**并从该按钮完成重试；失败注入
- [原行 185](rollup-2026-11-11-to-11-17-pm032.md#rollup-185) — 续段 · ⑤ **推送与边界**：推送前核对 `.github/workflows
- [原行 187](rollup-2026-11-11-to-11-17-pm032.md#rollup-187) — 2026-11-15 · QIO 0.3.2 · #46 互动板面切换与保存修复（实际切板 12 项）
- [原行 189](rollup-2026-11-11-to-11-17-pm032.md#rollup-189) — 续段 · ① **本轮修复（主要入口 `frontend/src/stores/i
- [原行 191](rollup-2026-11-11-to-11-17-pm032.md#rollup-191) — 续段 · ② **12 项逐条结果（真实浏览器 + 隔离本地后端：uvicorn
- [原行 193](rollup-2026-11-11-to-11-17-pm032.md#rollup-193) — 续段 · ③ **本地定向测试与类型检查**：`cd frontend`；`npx
- [原行 195](rollup-2026-11-11-to-11-17-pm032.md#rollup-195) — 续段 · ④ **诚实边界与事故披露**：未跑全量测试、未触发 CI；分支已按用户
- [原行 197](rollup-2026-11-11-to-11-17-pm032.md#rollup-197) — 2026-11-14 · QIO 0.3.2 集成分支 #46 第五轮返修（保存冲突恢复：整轮自动重试
- [原行 199](rollup-2026-11-11-to-11-17-pm032.md#rollup-199) — 续段 · ① **两个反例的修复前后**（同一份新用例在旧代码 `41bd09c1
- [原行 201](rollup-2026-11-11-to-11-17-pm032.md#rollup-201) — 续段 · ② **实现（`frontend/src/stores/interact
- [原行 203](rollup-2026-11-11-to-11-17-pm032.md#rollup-203) — 续段 · ③ **定向验收（同时核对请求目标、候选版本 / 内容、请求次数、A /
- [原行 205](rollup-2026-11-11-to-11-17-pm032.md#rollup-205) — 续段 · ④ **本地定向验证（本轮实际跑过的命令与结果）**：`cd front
- [原行 207](rollup-2026-11-11-to-11-17-pm032.md#rollup-207) — 续段 · ⑤ **推送与边界**：推送前核对 `.github/workflows
- [原行 209](rollup-2026-11-11-to-11-17-pm032.md#rollup-209) — 2026-11-14 · QIO 0.3.2 集成分支 #46 第四轮返修（跨板保存全流程：保存归属贯
- [原行 211](rollup-2026-11-11-to-11-17-pm032.md#rollup-211) — 续段 · ① **三个已知反例的修复前后**（同一份回归用例在旧代码 `5cb50
- [原行 213](rollup-2026-11-11-to-11-17-pm032.md#rollup-213) — 续段 · ② **实现（主要入口 `frontend/src/stores/int
- [原行 215](rollup-2026-11-11-to-11-17-pm032.md#rollup-215) — 续段 · ③ **每个切板时点的实测结论**（同一用例同时核对请求目标、候选版本
- [原行 217](rollup-2026-11-11-to-11-17-pm032.md#rollup-217) — 续段 · ④ **本地定向验证（本轮实际跑过的命令与结果）**：`cd front
- [原行 219](rollup-2026-11-11-to-11-17-pm032.md#rollup-219) — 续段 · ⑤ **推送与边界**：推送前核对 `.github/workflows
- [原行 221](rollup-2026-11-11-to-11-17-pm032.md#rollup-221) — 2026-11-14 · QIO 0.3.2 集成分支 #46 第三轮返修（保存归属与在途请求）：实现
- [原行 223](rollup-2026-11-11-to-11-17-pm032.md#rollup-223) — 续段 · ① **两个反例的修复前后**（同一组回归用例在旧代码 `8714870
- [原行 225](rollup-2026-11-11-to-11-17-pm032.md#rollup-225) — 续段 · ② **修法**（主要入口 `frontend/src/stores/i
- [原行 227](rollup-2026-11-11-to-11-17-pm032.md#rollup-227) — 续段 · ③ **本地定向验证（本轮实际跑过的命令与结果）**：`cd front
- [原行 229](rollup-2026-11-11-to-11-17-pm032.md#rollup-229) — 续段 · ④ **推送与边界**：推送前核对 `.github/workflows
- [原行 231](rollup-2026-11-11-to-11-17-pm032.md#rollup-231) — 2026-11-14 · QIO 0.3.2 集成分支第二轮返修（跨板保存串数据 / 取消附件核验残留
- [原行 232](rollup-2026-11-11-to-11-17-pm032.md#rollup-232) — 2026-11-14 · QIO 0.3.2 集成验收返修轮（#28 附件版本 / #46 跨板回执
- [原行 233](rollup-2026-11-11-to-11-17-pm032.md#rollup-233) — 2026-11-14 · QIO 0.3.2 五分支集成 · 三项返修 · 文案清理（本轮只做本地定向
- [原行 234](rollup-2026-11-11-to-11-17-pm032.md#rollup-234) — 2026-11-13 · PM-QIO032 互动模式修复第三轮：E2E 遗留缺陷已修复并复测，② A
- [原行 235](rollup-2026-11-11-to-11-17-pm032.md#rollup-235) — 2026-11-13 · PM-QIO032 互动模式修复：6 个子分支已合入父分支，定向验收与前端全
- [原行 236](rollup-2026-11-11-to-11-17-pm032.md#rollup-236) — 2026-11-13 · 星球管理区修复组（#29/#30/#31/#32/#33/#34/#35/#
- [原行 237](rollup-2026-11-11-to-11-17-pm032.md#rollup-237) — 2026-11-13 · 0.3.2 PM 记录/反馈组（#12 / #57 / #68 / #69
- [原行 238](rollup-2026-11-11-to-11-17-pm032.md#rollup-238) — 2026-11-12 · 0.3.2 审计修复 · 交互外壳组（pm-qio032-shell）：实现
- [原行 239](rollup-2026-11-11-to-11-17-pm032.md#rollup-239) — 2026-11-12 · 设置页逐项复核修复（#21–#25、#63–#65、#70、#82、#87、

**A03 · [rollup-2026-10-14-to-11-12-releases.md](rollup-2026-10-14-to-11-12-releases.md)**（241–342）

- [原行 241](rollup-2026-10-14-to-11-12-releases.md#rollup-241) — 2026-11-12 · Windows 20px 自绘圆角窗口（0.3.2）：实现完成、带签名安装包
- [原行 242](rollup-2026-10-14-to-11-12-releases.md#rollup-242) — 2026-11-11 · QIO 0.3.1 应用内更新 522 故障已定位并修复：第三方加速节点 `
- [原行 243](rollup-2026-10-14-to-11-12-releases.md#rollup-243) — 2026-11-11 · v0.3.1 已发布：main 合并并推送、tag v0.3.1 与 Git
- [原行 244](rollup-2026-10-14-to-11-12-releases.md#rollup-244) — 2026-11-11 · 话题系统复核补修 R19（承接 9de91bb 复核确认的两个剩余缺口）：实
- [原行 246](rollup-2026-10-14-to-11-12-releases.md#rollup-246) — 2026-11-11 · 话题系统复核补修 R18（承接 2384a0af 复核确认的两个剩余缺口）：
- [原行 248](rollup-2026-10-14-to-11-12-releases.md#rollup-248) — 2026-11-11 · 话题系统复核补修 R17（承接 929e8d7c 复核的四项问题 + 双连接
- [原行 249](rollup-2026-10-14-to-11-12-releases.md#rollup-249) — 2026-11-11 · 话题系统结构整理 R16：实现、集成、定向验证与独立评审完成；唯一一次全量本
- [原行 250](rollup-2026-10-14-to-11-12-releases.md#rollup-250) — 2026-11-11 · 话题系统复核补修 R1—R4：实现、集成、定向验证与独立评审完成；按本轮纪律
- [原行 251](rollup-2026-10-14-to-11-12-releases.md#rollup-251) — 2026-11-10 · 话题重构审查十四项修复（F01—F14）：实现完成、定向检查与独立复核通过，
- [原行 252](rollup-2026-10-14-to-11-12-releases.md#rollup-252) — 2026-11-10 · 话题重构审查五项 P1 修复：实现完成、定向检查通过，首轮冻结提交的完整批次
- [原行 253](rollup-2026-10-14-to-11-12-releases.md#rollup-253) — 2026-11-10 · 话题判断与申请流程重构 + 全量后端测试提速：实现完成、定向检查通过，唯一全
- [原行 254](rollup-2026-10-14-to-11-12-releases.md#rollup-254) — 2026-11-09 · 对话页 0.3.0 开发与修复完成实现、定向验证与真实虚拟列表浏览器回归；未
- [原行 256](rollup-2026-10-14-to-11-12-releases.md#rollup-256) — 2026-10-30 · v0.3.0 发布包按用户要求换包：应用图标换为粉色轨道品牌标志
- [原行 257](rollup-2026-10-14-to-11-12-releases.md#rollup-257) — 2026-10-30 · v0.3.0 已发布：main 已合并、标签已推送、GitHub Relea
- [原行 258](rollup-2026-10-14-to-11-12-releases.md#rollup-258) — 2026-10-29 · 发布前第六轮 Windows 候选安装包与真实服务验证完成；未合并 main
- [原行 259](rollup-2026-10-14-to-11-12-releases.md#rollup-259) — 2026-10-29 · 发布前第五轮补充：互动页直接进入时执行记录自动出现（R5b）完成；未合并 m
- [原行 260](rollup-2026-10-14-to-11-12-releases.md#rollup-260) — 2026-10-29 · 发布前第五轮合并前集成验证完成；未合并 main、未打标签、未发布、未触发
- [原行 261](rollup-2026-10-14-to-11-12-releases.md#rollup-261) — 2026-10-29 · 发布前第四轮死代码清理完成实现与定向验证；未合并 main、未打标签、未发布
- [原行 262](rollup-2026-10-14-to-11-12-releases.md#rollup-262) — 2026-10-29 · 发布前第三轮返修五完成实现与定向验证；未合并 main、未打标签、未发布、未
- [原行 263](rollup-2026-10-14-to-11-12-releases.md#rollup-263) — 2026-10-29 · 发布前第三轮返修四完成实现与定向验证；未合并 main、未打标签、未发布、未
- [原行 264](rollup-2026-10-14-to-11-12-releases.md#rollup-264) — 2026-10-29 · 发布前第三轮返修三完成实现与定向验证；未合并 main、未打标签、未发布、未
- [原行 265](rollup-2026-10-14-to-11-12-releases.md#rollup-265) — 2026-10-29 · 发布前第三轮返修二完成实现与定向验证；未合并 main、未打标签、未发布、未
- [原行 266](rollup-2026-10-14-to-11-12-releases.md#rollup-266) — 2026-10-29 · 发布前第三轮设置可靠性返修完成实现与定向验证；未合并 main、未打标签、未
- [原行 267](rollup-2026-10-14-to-11-12-releases.md#rollup-267) — 2026-10-29 · 发布前第三轮设置可靠性修复完成实现与定向验证；未合并 main、未打标签、未
- [原行 268](rollup-2026-10-14-to-11-12-releases.md#rollup-268) — 2026-10-29 · 发布前第二轮返修三完成实现与定向验证；未合并 main、未打标签、未发布、未
- [原行 269](rollup-2026-10-14-to-11-12-releases.md#rollup-269) — 2026-10-29 · 发布前第二轮返修（验收遗漏）完成实现与定向验证；未合并 main、未打标签、
- [原行 270](rollup-2026-10-14-to-11-12-releases.md#rollup-270) — 2026-10-29 · 发布前第二轮 UI 一致性修复完成实现与本地定向验证；未合并 main、未打
- [原行 271](rollup-2026-10-14-to-11-12-releases.md#rollup-271) — 2026-10-29 · 发布前第一轮模型可靠性修复完成实现与本地验证；未合并 main、未打标签、未
- [原行 272](rollup-2026-10-14-to-11-12-releases.md#rollup-272) — 2026-10-28 · 设置页视觉修复（P97）完成实现与定向验证，未合并基线分支、未打包、未发布
- [原行 273](rollup-2026-10-14-to-11-12-releases.md#rollup-273) — 2026-10-28 · 设置页改版与模型/用途接入（P96）完成实现、集成与定向验收，未合并基线分支
- [原行 274](rollup-2026-10-14-to-11-12-releases.md#rollup-274) — 2026-10-27 · 记忆星球页改版（P95）完成实现、集成与验收
- [原行 275](rollup-2026-10-14-to-11-12-releases.md#rollup-275) — 2026-10-27 · 全应用提示/通知/弹窗统一改造完成实现与集成，未合并 main、未发布、未打
- [原行 276](rollup-2026-10-14-to-11-12-releases.md#rollup-276) — 2026-10-26 · 后续修复轮（P91）已完成
- [原行 277](rollup-2026-10-14-to-11-12-releases.md#rollup-277) — 2026-10-26 · 合并后前后端漏接修复与旧代码清理完成
- [原行 278](rollup-2026-10-14-to-11-12-releases.md#rollup-278) — 2026-10-25 · 三分支整合（对话页 v2 / 互动页 v2 / R9-H13）完成实现、合并
- [原行 279](rollup-2026-10-14-to-11-12-releases.md#rollup-279) — 2026-10-25 · 互动页 v2 前端操作逻辑修复（F01–F10）完成并集成
- [原行 280](rollup-2026-10-14-to-11-12-releases.md#rollup-280) — 2026-10-25 · 互动页 v2 交互修复第三批完成
- [原行 281](rollup-2026-10-14-to-11-12-releases.md#rollup-281) — 2026-10-25 · 互动页 v2 交互修复第二批完成
- [原行 282](rollup-2026-10-14-to-11-12-releases.md#rollup-282) — 2026-10-25 · 互动页 v2 交互修复第一批完成
- [原行 283](rollup-2026-10-14-to-11-12-releases.md#rollup-283) — 2026-10-24 · 互动页 v2 卡片交互最终稿完成
- [原行 284](rollup-2026-10-14-to-11-12-releases.md#rollup-284) — 2026-10-24 · 互动页 v2 卡片交互与板面背景收口
- [原行 285](rollup-2026-10-14-to-11-12-releases.md#rollup-285) — 2026-10-24 · 互动页 v2 第二迭代实现完成
- [原行 286](rollup-2026-10-14-to-11-12-releases.md#rollup-286) — 2026-10-24 · 互动页 v2 已完成四阶段开发与本地集成
- [原行 287](rollup-2026-10-14-to-11-12-releases.md#rollup-287) — 2026-10-22 · 对话页 v6 品牌与反馈修订完成
- [原行 288](rollup-2026-10-14-to-11-12-releases.md#rollup-288) — 2026-10-22 · 对话页 v5 视觉细节修订完成
- [原行 289](rollup-2026-10-14-to-11-12-releases.md#rollup-289) — 2026-10-22 · 对话页 v4 视觉修订完成
- [原行 290](rollup-2026-10-14-to-11-12-releases.md#rollup-290) — 2026-10-22 · 对话页 v3 视觉修订完成
- [原行 291](rollup-2026-10-14-to-11-12-releases.md#rollup-291) — 2026-10-22 · 对话页 v2（对话工作台）已完成实现、集成、本地验收与完整 CI
- [原行 292](rollup-2026-10-14-to-11-12-releases.md#rollup-292) — 2026-10-25 · R9-H13 审批与授权统一补修已完成实现与真实流程回归
- [原行 293](rollup-2026-10-14-to-11-12-releases.md#rollup-293) — 2026-10-25 · R9-H12 审批与授权补修已完成实现与真实流程回归
- [原行 294](rollup-2026-10-14-to-11-12-releases.md#rollup-294) — 2026-10-25 · R9-H11 程序对象状态判定与跨操作一致性修复已完成实现与真实流程回归
- [原行 295](rollup-2026-10-14-to-11-12-releases.md#rollup-295) — 2026-10-24 · R9-H10 程序限制绑定生命周期修复已完成实现与真实流程回归
- [原行 296](rollup-2026-10-14-to-11-12-releases.md#rollup-296) — 2026-10-24 · R9-H9 共享规则修复已完成实现与真实流程回归
- [原行 297](rollup-2026-10-14-to-11-12-releases.md#rollup-297) — 2026-10-24 · R9-H8 根因修复已完成实现与真实流程回归
- [原行 298](rollup-2026-10-14-to-11-12-releases.md#rollup-298) — 2026-10-24 · R9-H7 四类审批授权补修已完成实现与真实流程回归
- [原行 299](rollup-2026-10-14-to-11-12-releases.md#rollup-299) — 2026-10-24 · R9-H6 五项审批授权补修已完成实现与真实流程回归
- [原行 300](rollup-2026-10-14-to-11-12-releases.md#rollup-300) — 2026-10-24 · R9-H5 六项审批授权补修已完成实现与真实流程回归
- [原行 301](rollup-2026-10-14-to-11-12-releases.md#rollup-301) — 2026-10-24 · R9-H4 审批与授权大修已完成实现、集成与定向验证
- [原行 302](rollup-2026-10-14-to-11-12-releases.md#rollup-302) — 2026-10-23 · R9-H3 第三轮后续补修已完成实现、集成与定向验证
- [原行 303](rollup-2026-10-14-to-11-12-releases.md#rollup-303) — 2026-10-23 · R9-H2 第三轮后续补修已完成实现、集成与定向验证
- [原行 304](rollup-2026-10-14-to-11-12-releases.md#rollup-304) — 2026-10-23 · R9-H 审批与授权第三轮修复已完成实现与集成
- [原行 305](rollup-2026-10-14-to-11-12-releases.md#rollup-305) — 2026-10-23 · R9-G 审批与授权机制修复已完成实现与集成
- [原行 306](rollup-2026-10-14-to-11-12-releases.md#rollup-306) — 2026-10-22 · R9-F 授权与执行修复 / 受限模式模型审查已完成实现与定向验证
- [原行 307](rollup-2026-10-14-to-11-12-releases.md#rollup-307) — 2026-10-22 · R9 统一授权 / 源文件引用 / 桌面关闭与退出已完成实现、集成与定向/真
- [原行 308](rollup-2026-10-14-to-11-12-releases.md#rollup-308) — 2026-10-21 · v0.2.10 已从 main 打包并发布：tag/release `v0.
- [原行 309](rollup-2026-10-14-to-11-12-releases.md#rollup-309) — 2026-10-21 · QIO 整体改造第三阶段（P71）已完成实现与定向验证
- [原行 310](rollup-2026-10-14-to-11-12-releases.md#rollup-310) — 2026-10-21 · QIO 整体改造第二阶段（P70）已完成实现与定向验证
- [原行 311](rollup-2026-10-14-to-11-12-releases.md#rollup-311) — 2026-10-21 · QIO 整体改造第一阶段（P69）已完成实现与定向验证
- [原行 312](rollup-2026-10-14-to-11-12-releases.md#rollup-312) — 2026-10-17 · 最后核对：2026-10-17（本轮补齐
- [原行 313](rollup-2026-10-14-to-11-12-releases.md#rollup-313) — 续段 · **2026-10-14 第十三轮：板面操作提示不再常驻**（改为「本机
- [原行 314](rollup-2026-10-14-to-11-12-releases.md#rollup-314) — 续段 · **第十四轮：对话窗口在短窗口下不再把输入框裁掉**（见 P42）；
- [原行 315](rollup-2026-10-14-to-11-12-releases.md#rollup-315) — 续段 · **第十五轮：卡片局部工具栏不再压住卡片**（见 P43）；
- [原行 316](rollup-2026-10-14-to-11-12-releases.md#rollup-316) — 续段 · **第十六轮：星球不再为空槽画融合环**（见 P44）；
- [原行 317](rollup-2026-10-14-to-11-12-releases.md#rollup-317) — 续段 · **第十七轮：图片卡改为以图为主的封面式呈现**（见 P45）；
- [原行 318](rollup-2026-10-14-to-11-12-releases.md#rollup-318) — 续段 · **第十八轮：卡片坐标夹在画布范围内**（页眉不再吃掉卡片顶部，见 P4
- [原行 319](rollup-2026-10-14-to-11-12-releases.md#rollup-319) — 续段 · **第十九轮：对话窗口随窗口恢复 + 底部工具栏左对齐让出右下角**（见
- [原行 320](rollup-2026-10-14-to-11-12-releases.md#rollup-320) — 续段 · **第二十轮：文件与图片合并成同一种材料卡**（样式与标签按文件类型决定
- [原行 321](rollup-2026-10-14-to-11-12-releases.md#rollup-321) — 续段 · **第二十一轮：详情默认收起 + 新建文字卡默认提交给 QIO**（见
- [原行 322](rollup-2026-10-14-to-11-12-releases.md#rollup-322) — 续段 · **第二十二轮：板面 chrome 不再启动原生选择拖拽**（画布不再被
- [原行 323](rollup-2026-10-14-to-11-12-releases.md#rollup-323) — 续段 · **第二十三轮：窄窗口下工具栏不再被压塌**（「详情压住查看过程」的收口
- [原行 324](rollup-2026-10-14-to-11-12-releases.md#rollup-324) — 续段 · **第二十四轮：按用户要求删除一批界面解释文案**（见 P52）；
- [原行 325](rollup-2026-10-14-to-11-12-releases.md#rollup-325) — 续段 · **第二十五轮：修回归——合并文件/图片后图片预览消失**（见 P53）
- [原行 326](rollup-2026-10-14-to-11-12-releases.md#rollup-326) — 续段 · **第二十六轮：展开卡片拖动不再留白框**（偏移 122px → 46p
- [原行 327](rollup-2026-10-14-to-11-12-releases.md#rollup-327) — 续段 · **第二十七轮：卡片不允许叠放**（方案 A：落点被占就挪到最近空位，见
- [原行 328](rollup-2026-10-14-to-11-12-releases.md#rollup-328) — 续段 · **第二十八轮：展开卡片拖动白框归零 + 工具栏在平移/缩放后跟随**（
- [原行 329](rollup-2026-10-14-to-11-12-releases.md#rollup-329) — 续段 · **第二十九轮：只移动位置不再弹提示**（见 P57）；
- [原行 330](rollup-2026-10-14-to-11-12-releases.md#rollup-330) — 续段 · **第三十轮：宽高按钮不再出现 + 提示条浮在板面上 + 对话按钮固定右
- [原行 331](rollup-2026-10-14-to-11-12-releases.md#rollup-331) — 续段 · **第三十一轮：工具栏准确跟随卡片**（拖动中与恢复选中都不再漂移，见
- [原行 332](rollup-2026-10-14-to-11-12-releases.md#rollup-332) — 续段 · **第三十二轮：画布随内容增长**（方案 B 第一步，见 P60）；**
- [原行 333](rollup-2026-10-14-to-11-12-releases.md#rollup-333) — 续段 · **第三十四轮：局部工具栏不再与卡片分离**（独立不缩放浮层 + 真实
- [原行 334](rollup-2026-10-14-to-11-12-releases.md#rollup-334) — 续段 · **第三十五轮：卡片表面收敛**（文字卡编辑面只剩工具栏 + 吃满卡片的
- [原行 335](rollup-2026-10-14-to-11-12-releases.md#rollup-335) — 续段 · 换行修复、文件卡只显示文件名且按钮全在工具栏）与**西 / 北把手拉不动
- [原行 336](rollup-2026-10-14-to-11-12-releases.md#rollup-336) — 续段 · **第三十六轮：底部功能栏布局重构**（长说明不再参与主栏横向分配；行列
- [原行 337](rollup-2026-10-14-to-11-12-releases.md#rollup-337) — 续段 · **第三十七轮：图片展示简化**（图片统一为文件卡附件、常态即完整展示、
- [原行 338](rollup-2026-10-14-to-11-12-releases.md#rollup-338) — 续段 · 见 P65）。核对方法见文末。
- [原行 339](rollup-2026-10-14-to-11-12-releases.md#rollup-339) — 续段 · **第三十八轮：结果卡 Markdown、几何权威化与续用协作**（卡片
- [原行 341](rollup-2026-10-14-to-11-12-releases.md#rollup-341) — 续段 · ---

### 6.3 无编号的 h3 子节与末尾三条记录

- 原文中 119 个无 M/P 编号的 `###` 子节（如验收/验证/边界小标题）属于其所在上级事件的正文结构，不是独立状态；归档内保留原文并各有 `h3-<原行号>` 锚点，若网页自动锚点不够稳定可按归档内该标识或原行号查找。
- 原第 6901、6903、6905 行是无标题的独立「最后核对」记录（2026-12-12 术语接入、术语后续四项修复、逐卡引用回执合并），不属于 P130 的 Status：
  - [原行 6901 · 2026-12-12 · QIO 术语接入：标准中文名进入集中提示词与模型可见数据交付；消息区把手、note、切换话题三项验收有请求/工具结果证据；本地全量已跑、唯一](terminology-P125-to-P130-and-tail.md#tail-6901)
  - [原行 6903 · 2026-12-12 · 术语接入后续四项修复：逐卡引用说明、读卡 latest 依据、话题切换阶段、统一提问入口；只做定向回归，未跑全量、未触发 CI、未推送](terminology-P125-to-P130-and-tail.md#tail-6903)
  - [原行 6905 · 2026-12-12 · 逐卡引用回执修复：同一张卡第 1 版与第 3 版正文相同、复用同一份内容归档时，回执仍按每个读取版本各返回一条，逐卡说明不合并；只做定向回归](terminology-P125-to-P130-and-tail.md#tail-6905)

## 七、历史记录的原状态摘要（供核对拆分没有覆盖或合并）

基线 `docs/status.md` 原物理文件 1,157,959 字节（CRLF）、6,905 行；原始 `- **Status：**` 行 151 条（`completed` 110、`partial` 41）。150 个标准 `### M/P —` 里程碑标题分布为 141 个不同编号（9 组各 2 次）；另有 4 个 h2 特殊记录（P36 第一项/P37/P38/P68），其中仅 P37 有原始 Status。旧解析器只消费 149 条并最终留存 141 个编号（8 次后写覆盖），丢弃 4489(P37 partial) 与 6535(P112 记录组 completed)；这只是旧解析器适配旧格式的结果，以上数字是迁移基线的计数，不是未来固定的检查器指标。

迁移后上述 151 条原 Status 逐条保留在归档中，不新增、不删改（详见 A20 增补的独立计数）；每个业务事件的历史状态含义按 §四·§五理解。上述计数仅针对 64f0f01b 基线拆分，不含 A20 增补的 P133/P134；两者原 Status 各 1 条，源文件原行 10、18，在性能冻结的 `docs/status.md` 中均为独立标题的唯一标准 Status。

## 八、迁移时有意修改的内容（仅结构/定位，不改历史事实）

1. **新增历史文件头与说明：** 每个归档开头加入 HTML 注释与“历史资料”说明，声明旧命令/旧分工/约束/状态只适用当时；不属于原文。
2. **新增显式锚点：** 原文标题或记录前加入 `<a id="…"></a>` 与分隔空行；原始标题、编号、正文文本和顺序未改。事件标识见 §三–§六，其余锚点为可读的 `ev-<编号>`、`h2/h3` 等定位符。
3. **P112 归属与索引分段：** 原文句序与文件位置未改，仅新增辅助定位锚点并由本索引按提交证据解释；见 §五。索引定位：记录/反馈组 `ev-p112-pm-records`（原行 6509 标题；completed 证据在原行 6535）与 `ev-p112-pm-records-status`；设置页复核 `ev-p112-settings-review`（原行 6516 标题，partial 在原行 6518）。
4. **A01 相对链接前缀修正（原文唯一改字处）：** 原 `docs/status.md` 位于 `docs/`，其中 `performance/...` 链接原解析到 `docs/performance/...`；迁到 `docs/status/history/` 后把 9 个原始行（原行 12/14/16/18/23/27/29/31/33）上的 18 个链接前缀改为 `../../performance/...`（涉及 14 个不同的目标路径），目标仍是原路径（逐项核对存在）。旧路径文本、命令、代码块与其它历史正文未改。

| 原行 | 原目标 | 归档中的新目标 |
| ---: | --- | --- |
| 12 | `performance/phase4a1.md` | `../../performance/phase4a1.md` |
| 12 | `performance/phase4a1-data/README.md` | `../../performance/phase4a1-data/README.md` |
| 12 | `performance/phase4a1-data/regression-summary.json` | `../../performance/phase4a1-data/regression-summary.json` |
| 12 | `performance/phase4a1-data/independent-review.md` | `../../performance/phase4a1-data/independent-review.md` |
| 14 | `performance/phase4a1.md` | `../../performance/phase4a1.md` |
| 14 | `performance/phase4a1-data/fix-round/README.md` | `../../performance/phase4a1-data/fix-round/README.md` |
| 14 | `performance/phase4a1-data/fix-round/independent-review.md` | `../../performance/phase4a1-data/fix-round/independent-review.md` |
| 16 | `performance/phase4a1.md` | `../../performance/phase4a1.md` |
| 16 | `performance/phase4a1-data/final-fix-round/README.md` | `../../performance/phase4a1-data/final-fix-round/README.md` |
| 18 | `performance/phase4a1.md` | `../../performance/phase4a1.md` |
| 18 | `performance/phase4a1-data/final-fix-round/README.md` | `../../performance/phase4a1-data/final-fix-round/README.md` |
| 23 | `performance/phase3b-final.md` | `../../performance/phase3b-final.md` |
| 23 | `performance/phase3b-data/final/README.md` | `../../performance/phase3b-data/final/README.md` |
| 27 | `performance/phase3b-closeout.md` | `../../performance/phase3b-closeout.md` |
| 29 | `performance/phase3a-final-acceptance.md` | `../../performance/phase3a-final-acceptance.md` |
| 29 | `performance/phase3a-data/final/README.md` | `../../performance/phase3a-data/final/README.md` |
| 31 | `performance/phase3a-closeout.md` | `../../performance/phase3a-closeout.md` |
| 33 | `performance/phase3a.md` | `../../performance/phase3a.md` |

5. **拆出当前状态：** 原文档中的“状态口径/旧核对方法/旧尚未完成/核对方法命令”作为历史原文进入 A04/A07；新的 [当前状态入口](../../status.md) 不复用旧规则。历史来源的原始文件仍是基线提交中的 `docs/status.md`；归档与其非空原行逐字对照可复现。

6. **P97 归档回迁（2026-12-21 修正）：** 原 A17 开头属于 P97 的原 6291–6301 行（Status、正文与验收结果）移回 A16，接在原位 P97 标题之后并保留原 6290 空行；A17 从原 6303 行 P98 标题开始。原文逐行未改、顺序不变，仅位置、文件头及本索引范围与定位更新。

7. **A20 增补与链接前缀修正（2026-12-28）：** 从性能冻结提交 `6d0031cabcc106349fb5bdc9b21156497b25edd6` 的 `docs/status.md` 迁入第 9–22 行连续块；原文仅做 LF 规范化与 `performance/...` 相对链接前缀修正，并以历史文件头、显式锚点与分隔空行补充定位。P134 的 R1–R5 与最终优化两段续文原样保留，未新增编号、未新增或改写 Status。原文该块共有 11 个 Markdown 相对链接（5 个原文行：12/14/16/20/22），指向 7 个不同文件（其中 `closeout-corrections.md` 出现 3 次：文件根入口 2 次外加 `#t6pan` 锚点入口 1 次）；全部把 `performance/...` 前缀改为 `../../performance/...`。原文的 `performance/phase4a3/data/` 是同一行内的反引号路径文字，不是 Markdown 链接，原样保留、不改正文。

| 原行 | 原目标 | 归档中的新目标 |
| ---: | --- | --- |
| 12 | `performance/phase3c.md` | `../../performance/phase3c.md` |
| 12 | `performance/phase3c-contract.md` | `../../performance/phase3c-contract.md` |
| 14 | `performance/phase3c.md` | `../../performance/phase3c.md` |
| 16 | `performance/final-optimization.md` | `../../performance/final-optimization.md` |
| 20 | `performance/phase4a3/closeout-corrections.md#t6pan` | `../../performance/phase4a3/closeout-corrections.md#t6pan` |
| 22 | `performance/phase4a3/closeout-corrections.md`（2 处） | `../../performance/phase4a3/closeout-corrections.md` |
| 22 | `performance/phase4a3/REPORT.md` | `../../performance/phase4a3/REPORT.md` |
| 22 | `performance/phase4a3/phase4a-closeout.md` | `../../performance/phase4a3/phase4a-closeout.md` |
| 22 | `performance/phase4a3/comparison-corrections.md` | `../../performance/phase4a3/comparison-corrections.md` |
| 22 | `performance/phase4a3/phase4b-recommendations.md` | `../../performance/phase4a3/phase4b-recommendations.md` |

8. **A20 的 Status、续段与原文边界：** P134 与 P133 各保留原题下唯一 `- **Status：** completed`；2026-12-28 的 R1–R5、最终优化、T6Pan 补测与最后核对都是原文续段，不另立结构化 Status。原文的旧测量数字、旧结论、未验证项与提交/报告引用未按后续结果改写，性能数字仍以报告适用边界为准。

## 九、还需要负责人确认或仍歧义的事项

- P117 的第二项 `ev-p117-incremental-m3a2` 原 Status 括注（“补丁还原、前端接线、助手入包未做”）与同节正文称前端接线/助手打包已完成存在措辞不一致；归档原样保留两种原文，不自行改判为完成或未完成。
- 顶部滚动记录的未编号续段与尾注没有独立标题/Status；索引保留其原行、首句与日期（如有），未人为分配日期或并入相邻编号。
- 旧“尚未完成”与早期验收结论仅是当时快照，不自动成为当前待办；当前限制另见[限制页](../limitations.md)。除 P112 已由提交归属外，未把其他历史措辞冲突升级为当前缺陷。
