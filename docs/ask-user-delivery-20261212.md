# 统一提问工具与待回答流程 · 交付报告（2026-12-12）

## 1. 基线与分支

- 开工基线：`origin/main` = `integration/2026-12-12` = `8cd1dd7f067bd41b3bf91274c840f9060327d851`（`git fetch origin` 后核对，远端未更新）
- 集成分支：`integration/ask-user-20261212`
- 冻结契约：`docs/ask-user-contract-20261212.md`（字段 / 状态机 / 接口 / 文件归属；实现中的两处修正：`board_submissions.delivery_kind`、同步续作回调）

## 2. 子智能体分工与本地提交

| 角色 | 分支 | 本地提交（相对基线） |
| --- | --- | --- |
| A · 后端状态与接口 | `feat/ask-user-a-20261212` | `5524175b` 迁移 89/90；`decc74f3` 存储与服务；`dbe7decb` 路由/门禁/事件；`5dc3fcc9` 定向测试；`19718ec3` change_fact 兼容 |
| B · 模型与任务续作 | `feat/ask-user-b-20261212` | `71fbf46c` 工具与政策；`5387e436` 循环暂停/续作/规划交付；`fad5cb30` 事件广播与执行轮认领继承；`62f0cb48` 事件/程序轮测试 |
| C · 前端 | `feat/ask-user-c-20261212` | `9f9ed4c2` 弹窗/草稿/门禁；`638f46c6` question_resume 程序消息与事件分发 |
| D · 集成验收 | `feat/ask-user-d-20261212` | `bc4c5889` 答复/门禁/恢复跨层测试；`330ad061` 前端 store/弹窗/审批优先测试 |
| 主智能体 | `integration/ask-user-20261212` | 契约骨架、两次契约修正、集成修正（refresh 链、saved 语义、同步续作替身）、旧自动续作用例按新口径修订、文档收口 |

D 未修改任何生产代码；A/B/C 只改各自独占文件（B 按领队要求合并 A 后接入事件；C 按领队要求补 `stores/events.ts` 分支与 `question_resume` 展示）。

## 3. 实现内容

- **后端**：迁移 89/90 的 `question_groups` 与 `board_submissions.delivery_kind`；`agent/questions/{models,store,service,runtime,tool}.py`；`/api/questions/*` 四个入口；`/api/turns`、resend、板面提交共用实例级门禁；启动 recover；`QUESTIONS_CHANGED`（CRITICAL_EVENTS）。
- **模型侧**：`ask_user` 工具、批次只执行提问、暂停即结束本轮、问答续作 `reserve → mark_continuation_turn → activate`、执行轮认领继承、plan 轮正文整段缓冲并在提问/提案成功时丢弃、提示词政策。
- **前端**：`stores/questions.ts`、`AskUserModal.vue`、`AnswerEntry.vue`、`services/questions.ts`、`sendGate.ts`；Composer/互动提交门禁；`question_resume` 程序消息；事件重读。
- **行为**：收起/切页/切话题/重连都不解除门禁；只有「提交回答成功」或「不回答」解除；弹窗整组提交、逐题校验、草稿保留；普通对话答复后继续原请求，互动规划答复后只出意图卡。

## 4. 定向验证（合并后在集成分支上重跑）

- 后端统一提问与相邻冻结面：**153 passed**（`test_questions_*`、`test_ask_user_*`、D 的 `test_ask_user_integration_*`、`test_event_protocol`、`test_p3_d_frozen_surface`、`test_p3_b_tools`、`test_p1_d_prompts_contract`、`test_fu_w3_b01_schema`）。
- 按新「不再自动续作」口径修订的旧接续用例：**8 passed**。
- 相邻后端回归：`test_interactive_submission`、`test_program_turn_retry`、`test_final_c_drafts`、`test_audit_f04_acceptance_receipt`、`test_r29_topic_board`、`test_interactive_store_understanding`、`test_turn_journal` → **106 passed**。
- 前端提问相关：9 文件 **40 passed**；`npx vue-tsc --noEmit` **exit 0**；受影响既有批次 83/57/80/19 项全绿（C 报告）。
- 真实界面：Edge headless + 本地假后端 **8/8 PASS**，证据 `docs/ask-user-verification/`（1280/390 宽度、收起后门禁与唯一入口、重开草稿、逐题错误）。

## 5. 冻结、全量与 CI（每次只执行一次）

- 全量受测 SHA（F1）：**`a4155af4fc3f3999130af1c9508c462c20f5a82f`**（集成分支，工作树干净）。
- 本地全量批次（在该 SHA 上）：后端 `scripts/run_backend_suite.py --workers 4` → 并行 7074 项 **2 failed / 7033 passed / 39 skipped**，串行 116 项 **0 failed / 104 passed / 12 skipped**；前端 `vitest run` → **688 files / 6275 tests 全部 passed**；`vue-tsc --noEmit` exit 0；`npm run build` exit 0；`check_docs.py` 通过；第三方声明校验通过；`python -m agent.eval.run` 与**开工基线 `8cd1dd7f` 的实测输出逐项相等**（仓库里的 `evals/baseline.json` 在基线上就已与实测不一致，属既有陈旧基线，不是本轮回归）。
- 全量失败项：两条都是**测试里写死历史版本号 88**（`test_r16_a_position_state`、`test_r16_f_independent`），迁移 89/90 后应随最新版本推进；生产代码无失败。按「全量失败只做本地相关回归」处理，**未重跑全量**。
- 后续本地修复 SHA（F2）：**`d2d24674ad243bce1051be0ba9bcf44ceb8713dd`**（仅两个测试文件，断言改为 `SCHEMA_VERSION == COMPENSATION_VERSION == max(MIGRATIONS)`）。相关回归：`test_r16_a_position_state`、`test_r16_f_independent`、`test_fu_w3_b01_schema`、`test_integ_a_migration_upgrade` → **84 passed**。
- 唯一 CI：在包含本报告与 F2 的集成分支提交 `26a6d460` 上**推送一次**；结果为 success，run 链接、受测 SHA 与各 job 见 §7。

> 说明：全量与 CI 各只执行一次；F1 的全量失败只修相关测试并做相关回归，CI 会在推送的 F2 上跑完整矩阵，作为 F2 的独立门禁。

## 6. 已知边界

- `execute` 轮提问的问题组按 `plan` 落库（CHECK 只有 chat|plan），续作按活跃意图认领还原 execute 并改绑认领；旧 `board_waiting` 不迁移，只读兼容。
- 板上普通聊天不再自动续作 waiting 提交（旧行为用例已按新契约修订）；显式 submissionId 的续作仍保留原话题与原等待答案。
- 前端「续作失败 saved」只有单测覆盖，真实界面截图只覆盖 400 校验失败；窄窗「回答问题」入口继承 Composer 现有窄列，可见可点但偏小。
- 真实模型多轮语义、Tauri 安装版、多客户端并发未验证。

## 7. 唯一 CI 记录

- 运行：[CI #48949070174](https://github.com/HebiIsHere/QIO/actions/runs/48949070174)（`push`，集成分支 `integration/ask-user-20261212`）
- 远端已验证 SHA：**`26a6d46079d839315d77f700a76e351257a70e02`**（本报告 + 测试修复提交；F1 的全量结果不计到它头上）
- 结论：**success（10/10 job）**：`ci dedup preflight`、`docs consistency`、`backend (py3.11)`、`backend (py3.12)`、`backend (windows-latest)`、`frontend`、`rust (ubuntu-24.04)`、`rust (windows-latest)`、`frozen worker (windows)`、`install e2e (windows-latest)`
- 触发纪律：仅这一次 push 触发；未手动派发、未重跑、未开 PR、未合并 main。
- 后续文档提交（F3）只改 `docs/`，以 `[skip ci]` 推送同步到远端，不触发第二次 CI；远端**代码/CI 验证 SHA** 仍是 `26a6d460`，本报告记录的是该 SHA 的 CI 结果。

