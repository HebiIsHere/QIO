# 历史说明：_AGENT-COMMON.md（原页首自题“本轮协作公约”）

- **原开发时期**：2026-10-12 起 QIO 0.2.1 →“统一文字卡 · 持续许可 · 卡片内预览 · 多媒体对话”一轮（背景见历史 [P37 记录](../../status/history/h2-P36-P37-P38-interactive-materials.md#h2-p37-unified-cards-media)）。
- **原任务范围**：该轮并行子 agent 的工作方式：在自己的 worktree/分支工作、不直接改 main、不 push、TDD 小步中文提交、按文件所有权只写自己的范围、不单方面改共享契约、该轮测试/依赖/真实 Key 限制，以及交付时汇报分支 commit、文件、测试和限制。
- **当前历史状态**：历史公约快照，仅供追溯该轮协作方式与合同背景，不是当前代理的开工必读或默认纪律。它所引用的 `docs/superpowers/plans/2026-10-12-unified-cards-media-preview-contract.md` 是当时共享契约，也不是现行权威。
- **当前规范入口**：所有当前开发约束从 [根开发约定](../../../AGENTS.md) 出发，再按任务读 [产品规范](../../product/README.md)、[设计原则](../../product/design-principles.md)、[当前进度](../../status.md)、[架构文档](../../architecture.md) 及 [SETUP](../../SETUP.md)；授权与历史材料另见 [访问与授权规范](../../product/board-access-and-authorization.md)、[历史材料与记忆边界](../../product/historical-materials-and-memory.md)。
- **仍须区别对待的保护**：不得修改历史数据库迁移、只能追加新迁移；日志、事件、Trace、测试输出不出现密钥原文，新输出路径按现行工具链脱敏；常规自动化测试不得依赖真实 Key、外网或付费模型（须按 [模型边界](../../SETUP.md#模型调用与验证边界) 区分授权实测与真实用户调用）；安全表述诚实，不把“已显示/已生成/已交付”冒充“已理解”；须保留有效的用户数据、旧数据兼容和安全保护。原页具体色值、字体栈、令牌与缓动的“一律”要求只是当时设计约束，现行语义令牌、字体角色与可调范围见 [设计原则](../../product/design-principles.md) 与 [前端维护说明](../../frontend-design.md#现行维护说明星球稳定实现)。
- **已失效的指令效力**：旧“先读、不可单方面修改共享契约”、必须自建 worktree/分支且绝不动 main/绝不 push、强制 TDD 小步提交与中文前缀、文件所有权与先问主智能体、该轮禁止全量测试/构建/cargo/CI/新增依赖且仅在交付前跑类型检查、必须按固定格式向该轮主智能体汇报、“不要跑全量”等只适用当时。当前是否提交、提交给谁、谁可写、验证处方与汇报方式按 [根约定](../../../AGENTS.md)、现行验证指南与任务授权。正文逐字保留。

<!-- 历史原文起始：以下为原文件正文，逐字保留；不是现行指令。 -->
# 本轮协作公约（QIO 0.2.1 → 统一文字卡 · 持续许可 · 卡片内预览 · 多媒体对话）

基线：`v0.2.1` = `65cdd7e3759fe44e12c6802a0cf41777bfc2e086`。
**共享契约（先读，不可单方面修改）**：`docs/superpowers/plans/2026-10-12-unified-cards-media-preview-contract.md`

## 你的工作方式

* 你在**自己的 worktree / 分支**里工作，绝不直接改 main，绝不 push remote。
* 用 **TDD**：先写失败测试 → 跑到红 → 最小实现 → 跑到绿 → 提交（小步多次 commit）。
* 提交信息用中文、带范围前缀，例如 `feat(textcard): …` / `fix(preview): …`。
* 只在**你自己的文件所有权范围内**写文件。需要动别人范围的文件时，先发消息给主智能体（lead）。
* 发现契约有问题：**不要自行改契约**，发消息给主智能体说明冲突与建议。

## 环境

* 后端测试：`cd <你的 worktree>/backend`；venv 已软链到共享环境，用
  `& .\.venv\Scripts\python.exe -m pytest tests/<file>.py -q`（不要跑全量 pytest）。
  需要数据目录时设 `$env:QIO_DATA_DIR = '<你的 worktree>\.tmp-test-data'`。
* 前端测试：`cd <你的 worktree>/frontend`；`node_modules` 已软链。单文件：
  `npx vitest run src/<path>.test.ts`。类型检查只在交付前对**你改动的范围**用 `npx vue-tsc --noEmit`（一次即可）。
* **不要跑全量测试**、不要跑 `npm run build`、不要跑 `cargo`、不要触发 CI。全量验证由主智能体统一执行一次。
* 不要新增 Python 依赖（除非契约里写明）。不要新增 npm 依赖；需要新前端库时先问主智能体。
* 不要写任何需要真实 API Key 或联网的测试；模型一律用 `adapters/fake.py` 的 fake provider。

## 硬性约束（沿用仓库 AGENTS.md）

* 改 schema 只能**追加新迁移**，禁止修改历史迁移。
* 日志 / 事件 / Trace / 测试输出不得出现密钥原文；新增输出路径要过 `agent/trace/redact.py`。
* 前端颜色一律用 `var(--*)`（`styles/tokens.css`），字体三声部（标题衬线/正文无衬线/数据等宽），复用既有设计令牌与非线性缓动。
* 安全表述诚实：不把「已显示附件」「已生成预览」「已交付模型」说成「模型已理解」。

## 交付时给主智能体的汇报（必须）

1. 分支名 + 你所有 commit 的 SHA 列表。
2. 你改了/新增的**文件清单**（精确路径）。
3. 你跑过的**定向测试命令**与结果（成功/失败各几条）。
4. 你**没有做到**的部分、已知限制、以及需要主智能体在集成时注意的接缝。
5. 契约里你认为实现不了或有冲突的点。

汇报要短、要真实 —— 不要复述代码。
