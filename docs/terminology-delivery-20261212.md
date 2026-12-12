# QIO 术语接入 · 交付报告（2026-12-12）

## 1. 基线与分支

- 开工基线（实际核对）：`c7ff865a60e44d159d0b4e79797108f88f044fd1`（`integration/ask-user-20261212` 的 HEAD；与任务书的 `6057c5dc` 文档提交同内容，后者不是当前分支祖先）。
- 集成分支：`integration/terminology-20261212`（从基线创建，未改旧分支）。
- 工作树：`D:\qio-dev\qio`；A/B/C 的隔离工作树见 §2。
- 唯一事实来源：`docs/QIO-Terminology.md`（本仓库副本；原始文件 `C:\Users\zxy\Downloads\QIO-Terminology.md`）。

## 2. 子智能体分工与本地提交

| 角色 | 工作树 / 分支 | 本地提交（相对基线） | 负责文件 |
| --- | --- | --- | --- |
| A · 术语与装配 | `qio-term-a` / `feat/qio-term-a-20261212` | `5ea5445e` | `backend/src/agent/prompts.py`、`backend/tests/test_terminology_prompts.py` |
| B · 材料和工具结果 | `qio-term-b` / `feat/qio-term-b-20261212` | `b24f3f71` | `backend/src/agent/interactive/{submission,materials,board_tools,understanding}.py`、`backend/tests/test_terminology_materials.py`、`test_submission_message_wording.py`、`test_file_cards_refs.py` |
| C · 产品路径与话题验证 | `qio-term-c` / `feat/qio-term-c-20261212` | `9a7b1e7c` | `backend/tests/test_terminology_requests.py`、`backend/tests/test_terminology_topic_switch.py`（前端把手沿用既有测试，未新增重复断言） |
| 主智能体 · 集成 | `qio` / `integration/terminology-20261212` | `d2b104e2`（A）、`4797f42f`（B）、`5085cc2d`（C）、`c4a3d849`（提示词/字段口径合并与请求证据补强）、`75424127`（术语文档与 AGENTS 入口）、`181ec29f`（B 新互动轮绑定断言） | 共享提示词最终合并、术语文档、状态与交付报告 |

三个子分支都只在本地提交，未 push；主智能体用 cherry-pick 集成，A/B/C 的实现文件互不重叠。

## 3. 实现内容

### 3.1 集中提示词（`backend/src/agent/prompts.py`）

| 标准名 | 实际模块 / 常量 |
| --- | --- |
| 对话模式、互动模式、消息区 | `PROMPTS["QIO_CORE"]`（每轮通用；消息区把手不在这里） |
| 当前话题、切换话题、话题上下文、跨话题参考、分阶段状态 | `PROMPTS["TOPIC_POLICY"]`（合并进既有段落） |
| 记忆域、知识域、实体域 | `PROMPTS["MEMORY_CONTEXT_RULES"]` |
| 消息附件及文件名 / 用户说明 / 摘要 / 引用 / 源文件正文边界 | `PROMPTS["MATERIAL_POLICY"]` |
| 互动板、卡片、分组、关系、文字卡、文件卡、文件卡用户说明、板面提交、提交快照、当前板面、意图、意图卡、成果卡、卡片引用、卡片版本 | `PROMPTS["INTERACTIVE_POLICY"]` |
| 消息区把手（顶边扁长条、展开/收起、拖动调高、输入框聚焦展开） | 只在 `PROMPTS["INTERACTIVE_POLICY"]` 定义一次 |
| 旧理解路径的 note_added / 文件卡自身说明 / 源文件正文 | `INTERACTIVE_UNDERSTANDING_SYSTEM` 的「术语」小节 |
| 读卡 / 引用 / 附件工具的对象边界 | `TOOL_DESCRIPTIONS` 与 `ARGUMENT_DESCRIPTIONS`（`note` 只表示卡片引用说明） |

`backend/src/agent/core/message_assembly.py` 的 `render_system()` / `build_initial_messages()` 与 `services/turn_orchestrator.py::_mode_rules_text()` 沿用既有入口；普通对话只拿到通用定义，互动模式（首轮、续作、恢复、切题重装配）拿到同一份 `INTERACTIVE_POLICY`。

### 3.2 模型可见数据交付（B）

- `board_read_cards` / `_card_snapshot`：`cards[].content_scope` 分清文字卡正文 / 文件卡自身说明 / 成果卡正文 / 卡片内容；`file_ref.user_note_scope="文件卡用户说明"`，`file_ref.user_note_state` 取 `provided` / `empty` / `unavailable`。
- 材料条目：`content_scope` 分清文字卡正文 / 源文件正文 / 成果卡正文；`user_note` 与 `user_note_scope` / `user_note_state` 标明文件卡用户说明；源文件 `read=false` 时 `text` 为空、`reason` 保留，用户说明不丢；提交快照 stale 条目同样保留用户说明。
- `submission_turn_message`：模型可见文案由「用户备注」改为「提交备注」；落库 `delivery.note` 原值、提交去重 / 重试匹配、旧记录解析不变。`note_added` 事件名保留，模型消息仍表达为「新增文字卡」。
- `reference_board_cards`：结果带 `note_scope="卡片引用说明"`；`note` 原值保留。
- 旧理解上下文：`changes[].kind_label`、`requirement.text_scope/note_scope`、材料条目标签透传；不改事件名。

### 3.3 消息区把手与话题路径（C / 既有入口）

- 把手定位：`frontend/src/components/interactive/v2/InteractiveConversation.vue` 的 `<button class="ic-lever" data-ic-toggle data-ic-resize>`，是 `section.ic[data-ic="conversation"]` 的直接子节点，模板顺序在消息区与操作行之前（顶边）；`aria-controls` 指向真实 `[data-ic-stream]`，`aria-label` 随状态为「展开对话」/「收起对话」。点击开合、展开时上下拖动调高、输入框 `focusin` 自动展开，均沿用既有实现，本轮未改前端代码。
- 话题：沿用 `services/topic_application.py`、`services/turn_orchestrator.py` 的导航 / 重绑定 / 上下文重装配路径；本轮只新增验收回归，没有改业务路径。

## 4. 三项验收证据

### 4.1 消息区把手

普通对话与互动提交轮的真实请求（fake provider 捕获，`tests/test_terminology_requests.py`）：

```text
[terminology-evidence] normal: system_chars=5093 core=yes interactive_policy=0 handle_term=0 general_terms={'对话模式': 1, '互动模式': 1, '消息区': 2}
[terminology-evidence] interactive: system_chars=9101 core=yes interactive_policy=1 handle_term=1 general_terms={'对话模式': 1, '互动模式': 2, '消息区': 6}
```

普通对话不含 `INTERACTIVE_POLICY`、不含「消息区把手」；互动提交轮含且仅含一次。前端把手回归：`InteractiveConversation.test.ts`（唯一把手 / 点击 / 聚焦输入区 / 拖动 / aria）、`conversationGeometryBridge.test.ts`（开合后的可用矩形）、`r29-interactive-switch.test.ts`、`topicSwitch.test.ts`，共 43 passed。

### 4.2 note

用四段彼此不同的短文字与一条引用说明覆盖（`tests/test_terminology_materials.py`）：

| 对象 | 模型可见位置 | 断言 |
| --- | --- | --- |
| 文字卡正文 | `submission_turn_message` 的「新增文字卡：…」；`board_read_cards.cards[].content` + `content_scope="文字卡正文"`；材料条目 `text` + `content_scope` | 逐字等于文字卡正文，不进入提交备注行 |
| 文件卡用户说明 | `file_ref.user_note` / 材料条目 `user_note` + `user_note_scope` + `user_note_state` | 非空为 `provided`；空为 `empty`；引用不可用为 `unavailable` |
| 提交备注 | `submission_turn_message` 的「提交备注：…」 | 与文字卡正文分行、互不冒充；不出现 `note_added` |
| 源文件正文 | 材料条目 `text` + `content_scope="源文件正文"` | 源文件不可读时 `read=false`、`text=""`、`reason` 保留；stale 时不拿新内容冒充旧正文 |
| 卡片引用说明 | `reference_board_cards` 结果 `note` + `note_scope` | 原值保留；与卡片正文不同 |

旧内部事件 `note_added` 仍由 `diff_states` 产出；`submission_turn_message` 只给可读摘要「新增文字卡」，模型不用按事件名猜对象。

### 4.3 切换话题 A → B

`tests/test_terminology_topic_switch.py` 用真桥 + 真 orchestrator（一次运行的随机 id）：

```text
[topic-switch-evidence] awaiting: nav='topic_501600bb358a' binding='topic_501600bb358a' boardA='tb_63c11399ade11d4c' boardB='tb_72bea5be581838f6'
[topic-switch-evidence] after: nav='topic_a9bdb0beb0eb' binding='topic_a9bdb0beb0eb' fragment='frag_533d99920d48' displayed_board='tb_72bea5be581838f6' markers={'B': True, 'A': False} phases=['TopicPhase.AWAITING_CONFIRMATION', 'TopicPhase.EXECUTING', 'TopicPhase.CONTEXT_PREPARING'] loop_phase='answerable'
[topic-switch-evidence] failure: nav='topic_ccd21410e58e' binding='topic_ccd21410e58e' failed_stage='context_prepare' recovery='pending' formal_answers=0
```

- 待确认：审批 `kind=topic_switch`，`from_topic_id=A / target_topic_id=B`；导航、轮次绑定、用户消息片段仍在 A；A/B 板归属各自不变；正式回答 0 条，模型请求只有申请那一次。
- 确认成功：当前话题、轮次绑定、消息片段、显示板面全部为 B；重建后的 system 含 B 标记与 B 话题名，不含 A 标记 / A 话题名，`INTERACTIVE_POLICY` 恰好一次；阶段走完 `AWAITING_CONFIRMATION → EXECUTING → CONTEXT_PREPARING`，loop 为 `answerable`；正式回答只出现一次。
- B 新互动轮：`resolve_chat_binding(board=B, current_topic=B)` 解析为 B、`resume=false`；A 的独立提交 `resolve_chat_binding(board=A, submission=A, current_topic=B)` 仍解析为 A。
- 装配失败：导航与绑定已在 B（工具与归属真实执行），错误 `topic_context_prepare_failed`、`failed_stage=context_prepare`、恢复记录 `pending`、`retryable=true`，B 的正式回答 0 条、不再发起模型调用。

## 5. 定向验证（合并后）

- 后端术语与相邻契约面：`tests/test_terminology_{prompts,materials,requests,topic_switch}.py`、`test_p1_a_prompts.py`、`test_p1_d_prompts_contract.py`、`test_p1_a_message_assembly.py`、`test_submission_message_wording.py`、`test_file_cards_refs.py`、`test_interactive_materials.py`、`test_topic_application_flow.py`、`test_topic_application_approval.py`、`test_fu3_chat_topic_binding.py`、`test_r29_topic_board.py` → **140 passed**。
- 前端消息区把手 / 互动切换：`InteractiveConversation.test.ts`、`conversationGeometryBridge.test.ts`、`r29-interactive-switch.test.ts`、`topicSwitch.test.ts` → **43 passed**。
- `python scripts/check_docs.py` → 通过（139 个里程碑条目）。

## 6. 本地全量与唯一 CI

- 全量受测 SHA：**`667f13362c3476bcc00ef1ad40312446ca09831f`**（集成分支，含代码、术语文档与交付报告草稿）。
- 后端全量：`cd backend; uv run --frozen python ../scripts/run_backend_suite.py --workers 4 --junit-dir junit`。并行组 7100 项：**7060 passed / 39 skipped / 1 failed**；串行组 116 项：**104 passed / 12 skipped / 0 failed**。唯一失败是 `tests/test_cmd_tools.py::test_proc_list_ok`（`进程列表执行超时（进程已终止）`）；该用例单独重跑 **1 passed in 1.80s**。失败发生在后端全量与前端全量并行执行的时段，属于进程列表在负载下的超时；本轮没有改 `cmd_tools` / 进程管理，未做生产代码修复，也未重跑全量（按“失败后只跑相关定向回归”）。
- 前端全量：`cd frontend; npm test` → **688 files / 6275 tests passed**，exit 0；`npx vue-tsc --noEmit` → **exit 0**。
- 文档一致性：`python scripts/check_docs.py` → 通过。
- 唯一 CI：在 `667f1336` 上 push 集成分支**一次**触发，run **[48957242908](https://github.com/HebiIsHere/QIO/actions/runs/48957242908)**（`push`，ref `integration/terminology-20261212`，SHA `667f13362c3476bcc00ef1ad40312446ca09831f`），结果 **success（10/10 job）**：`ci dedup preflight`、`docs consistency`、`backend (py3.11)`、`backend (py3.12)`、`backend (windows-latest)`、`frontend`、`rust (ubuntu-24.04)`、`rust (windows-latest)`、`frozen worker (windows)`、`install e2e (windows-latest)`。未手动派发、未开 PR、未重跑、未合并 main；推送后只监控这一次运行。
- 最终分支 tip 是在 `667f1336` 之上的 docs-only 回填提交（本报告与 `docs/status.md`），以 `[skip ci]` 推送，未触发第二次 CI；代码与受测 / CI 的 `667f1336` 完全相同，回填只改文档。

## 7. 已知边界

- 真实模型语义（模型是否按新术语复述）未用真实 Key 验证；验收使用 fake/mock provider 的请求与工具结果，以及真实 SQLite / 真实工具管线。
- 前端未改代码，把手验收沿用既有 Vitest 组件/布局回归；未起真实 Tauri 安装版做视觉复核。
- 旧记录不补造新字段：旧快照 / 旧材料条目缺 `content_scope` 等标签时保持原状；旧 `delivery.detail` 的「用户备注」历史文案不改。
- `execution.py` / `intents.py` 的内部展示仍混用「结果卡片 / 结果卡」；`INTERACTIVE_RESULT_CARD_SYSTEM` 已改标准名，其余内部文案不在本轮三项验收的最小路径内。
- `file_ref` 存在于每张卡；非文件卡的 `user_note_state` 为 `unavailable`，前端若渲染说明状态需按 `kind="file"` 过滤。

## 8. 文档入口

- 产品术语规范：`docs/QIO-Terminology.md`（从 `C:\Users\zxy\Downloads\QIO-Terminology.md` 收录，文末保留 `qio-model-terms` 摘录）。
- 仓库协作约定：`AGENTS.md` 的「事实来源与文档」；架构文档顶部也已指向该规范。
- 工作区约定：`D:\qio-dev\AGENTS.md` 记录了仓库内副本与原始文件地址。

## 9. 后续四项修复（2026-12-12）

基线：`b38ad92a`（本分支既有 tip）。本轮只做定向回归，未跑全量、未触发 CI、未推送。

1. **逐卡引用说明进入回执**：`card_references.archive_and_attach_snapshots()` 把每条实际引用的 `note` 写进对应 `items[]`，`items[].note_scope="卡片引用说明"`；说明按 `cardId` / `cardVersion` 跟随原引用，不按输入/返回下标配对；同一归档被多条引用命中时说明合并去重。顶层 `note` 与 `card_ids` 兼容输入保留。`prompts.py` 的 `note` 解释从全局 `ARGUMENT_DESCRIPTIONS` 移到 `reference_board_cards` 专属参数说明，并注入实际下发 schema。
2. **读卡 latest 说明与真实依据一致**：`board_read_cards` 工具说明与 `source` 参数说明改为“绑定提交时 latest 仍读提交快照（`basis.source=submission`），未绑定提交读当前板面（`basis.source=current`），`submission` 需要有效身份与快照”；`BoardReadCardsTool` / `_submission_basis()` 逻辑未改。回归用同一张卡的两段正文验证绑定轮次返回旧正文、未绑定轮次返回新正文。
3. **话题已切换与回答准备失败分开**：`TOPIC_POLICY` 改为等待批准仍在原话题、导航落实后可以说已切换、上下文准备失败说明“已切换到目标话题，回答准备失败”并等待恢复、导航本身失败按真实当前位置说明。既有成功/失败回归继续验证导航、绑定、板面归属、恢复入口与零正式回答。
4. **统一板面提交后的提问入口**：`INTERACTIVE_POLICY` 删除“信息不足时在对话中自然询问”，改为使用 `ask_user`；`submission_turn_message()` 同步说明缺失关键信息用 `ask_user` 一次收集，且只在会改变目标、材料范围或成果时提问。

定向测试：

- `tests/test_terminology_prompts.py tests/test_terminology_materials.py tests/test_terminology_requests.py tests/test_terminology_topic_switch.py` → **30 passed**（含两张卡逐卡说明、同卡多版本说明、`card_ids` + 顶层 note 兼容、latest 双依据、话题规则断言）。
- `tests/test_r29_reference_version.py tests/test_r29_card_references.py tests/test_p1_a_prompts.py tests/test_p1_d_prompts_contract.py tests/test_submission_message_wording.py tests/test_p3_d_frozen_surface.py` → **66 passed**。
- `tests/test_ask_user_loop.py::test_ask_batch_executes_only_ask_and_pauses_without_body`、`::test_plan_delivery_drops_streamed_body_when_propose_succeeds`、`::test_plan_delivery_drops_body_when_ask_succeeds`、`tests/test_ask_user_delivery.py` → **9 passed**。
- `python scripts/check_docs.py` → 通过。

实际模型可见工具定义已核对：`board_read_cards.parameters.properties.source.description` 说明 latest 的双重依据；`reference_board_cards.parameters.properties.note.description` 与 `.references.description` 分别说明顶层 note 与 `references[].note`。

## 10. 逐卡引用回执修复（2026-12-12）

基线：dc388c06。场景：同一张文字卡第 1 版与第 3 版正文相同（中间改过又恢复），两个版本各自带不同 note。

修复：archive_and_attach_snapshots() 把「真实归档去重」与「回执生成」拆开。plan 只保留实际归档；items[] 按每条通过校验的读取版本逐条生成，再用实际归档结果填 archiveId / refId / version。移除按归档合并说明的 _merge_note()；ReferenceBoardCardsTool 继续给每条 items[] 标 note_scope=卡片引用说明。

实际回执（最终定向测试运行）：

- 首次建归档：items 2 条。第 1 版 cardVersion=1、note=第1版说明；第 3 版 cardVersion=3、note=第3版说明。两条共用 archiveId=arch_5e820aaa2329、refId=cref_7354a35b56ef；refs=1，count=1。
- 已有归档：items 2 条。第 1 版 cardVersion=1、note=第1版说明；第 3 版 cardVersion=3、note=第3版说明。两条共用 archiveId=arch_c3ba21f0d90d、refId=cref_e919daaa8303；refs=1，count=1。

两种情况下 items[] 都是 2 条，两个版本共用同一归档与同一条消息关联；count / refs 仍为 1。

定向测试：

- tests/test_terminology_materials.py tests/test_r29_reference_version.py tests/test_r29_card_references.py -> 39 passed。
- tests/test_terminology_prompts.py tests/test_terminology_materials.py tests/test_terminology_requests.py tests/test_terminology_topic_switch.py -> 32 passed。
- python scripts/check_docs.py -> 通过。

未跑全量、未触发 CI；本地提交使用 [skip ci] 后推送。
