# 历史说明：NEXT-TASK.md

- **原开发时期**：2026-09-15 起第四阶段“统一视觉语言”，原指针名义上是给当轮并行子 agent 的入口。
- **原任务范围**：按 `Task name:` 分派 `/root/planet_continuum`、`/root/cards_settings_feedback`、`/root/knowledge_entity_read` 三个当轮任务书，让这些角色独占文件、按指定令牌/原语实现、写报告到 `.superpowers/sdd/2026-09-15-visual-language-phase4/REPORT-<agent 名>.md`，并禁止 git 写操作。
- **当前历史状态**：已失效的派发入口，仅用于追溯。所列任务书/报告路径属于已退役的派发目录 `.superpowers/`，本仓库未发现该目录；不得因缺文件而自行重建，也不要等它的任务。
- **当前规范入口**：[根开发约定](../../../AGENTS.md) 是所有当前开发约束的起点；产品规范与 [设计原则](../../product/design-principles.md) 决定当前及未决视觉范围，[决策记录](../../product/decisions.md) 登记 Q002/Q003/Q004/Q006 仍待独立设计系统决定，[当前进度](../../status.md) 与 [架构文档](../../architecture.md) 记录状态和结构。
- **仍须区别对待的保护**：该阶段 [2026-09-15 第四阶段设计稿](../../superpowers/specs/2026-09-15-visual-language-phase4-design.md) 中未被后续确认取代的交互、兼容、无障碍与数据保护，按现行设计原则的限定引用理解（当前稳定实现保护见 [前端设计现行维护说明](../../frontend-design.md#现行维护说明星球稳定实现)）；不将其中动效时长、曲线、玻璃、颜色、组件模板等直接恢复为当前要求，也不把旧稿的推荐当成负责人决定。
- **已失效的指令效力**：原页的“按 Task name 领取任务书”、“任务书写明你独占的文件/验收标准/令牌/原语/验证命令/汇报格式”、按 `/root/*` 找派发、一律禁止任何 git 写操作、指定 `docs/`、`scripts/`、对话页文件归别人、必须写某报告或执行某计划，均不适用于当前代理；它也不授权忽略 [AGENTS.md](../../../AGENTS.md) 的现行验证、权限、安全与文档同步要求。正文保留原文。

<!-- 历史原文起始：以下为原文件正文，逐字保留；不是现行指令。 -->
# 子 agent 任务指针（第四阶段 · 视觉语言）

本文件是给本仓库并行子 agent 的入口。**如果你收到的派发正文是空的**（`Payload:` 后面只有 `<encrypted>`），按 `Task name:` 找到你的任务书：

| agent 名 | 任务书 |
| --- | --- |
| `/root/planet_continuum` | `.superpowers/sdd/2026-09-15-visual-language-phase4/BRIEF-planet_continuum.md` |
| `/root/cards_settings_feedback` | `.superpowers/sdd/2026-09-15-visual-language-phase4/BRIEF-cards_settings_feedback.md` |
| `/root/knowledge_entity_read` | `.superpowers/sdd/2026-09-15-visual-language-phase4/BRIEF-knowledge_entity_read.md` |

任务书里写明：你独占的文件、验收标准、已准备好的令牌与原语、验证命令、汇报格式（报告写到 `.superpowers/sdd/2026-09-15-visual-language-phase4/REPORT-<agent 名>.md`）。

计划书：`docs/superpowers/plans/2026-09-15-visual-language-phase4.md`；设计规范：`docs/superpowers/specs/2026-09-15-visual-language-phase4-design.md`。

不要执行任何 `git` 写操作；不要碰别的路线的文件（`docs/`、`scripts/` 与对话页表面文件另有人负责）。
