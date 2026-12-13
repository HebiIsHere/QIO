# QIO 0.3.8 实测问题修复交付（17 项）

**基线**：integration/terminology-20261212 @ `6c8da6ca0092010fa7edd44e09b96c9a81b4ea86`
**修复分支**：`fix/qio-038-live-audit`（基于上述基线，未强推、未合并、未发布）
**开工核对**：先 `git fetch --all`，远端该分支没有更新的提交（`git rev-parse origin/integration/terminology-20261212` = 基线），17 项均在本分支修复。
**产品术语**：统一按 `docs/QIO-Terminology.md`。
**协作契约**：`docs/qio-038-live-audit-contract.md`（共享事件 / 数据合同 + 每个共享文件的写入权）。

## 交付信息

- **远端分支**：https://github.com/HebiIsHere/QIO/tree/fix/qio-038-live-audit
- **基线 SHA**：`6c8da6ca0092010fa7edd44e09b96c9a81b4ea86`（integration/terminology-20261212，fetch 后与远端一致）
- **受测 SHA（17 项功能代码）**：`18de177b6743a4c69fcfe387b9b3c3f03dbc7a2b` —— 全部定向测试与产品入口复测在这一版上完成
- **推送 SHA（交付收口）**：`397e40c1da8cd46e97adaa02f298f771c1216057` —— 追加 TURN_END 兜底范围收窄、交付文档与改前/改后对照截图；收口后重跑的最终门禁（前端 19 个文件 161 项、`vue-tsc`、`check_docs`）通过
- 远端 tip 以 `git ls-remote --heads origin fix/qio-038-live-audit` 为准（本文件后续如有提交，以远端为准）

## 一、共享合同（先定合同，再分头修）

三处同步问题（板面同步、引用同步、媒体回执）最容易被不同修复各写一套，所以主智能体先落合同与共享实现，再派活：

| 合同 | 实现（本分支） |
| --- | --- |
| 消息事实事件 `MESSAGE_FACTS_CHANGED` | `backend/src/agent/api/events.py`、`bus.py`（关键事件）、`interactive/message_facts.py`（唯一发布器） |
| 前端唯一合并入口 | `frontend/src/stores/session.ts::applyMessageFacts`（按 message_id / turn_id 定位，refId 与附件 id 幂等合并，未载入时暂存） |
| 板面同步 | 复用 `INTERACTIVE_INTENTS_CHANGED`，只增 `board_version`（= board_states.seq）与 `cards_changed`；前端 `interactive.ts::applyInteractiveBoardChanged` 复用既有 `refreshBoardFromServer` / 草稿合并 / 版本核对 |
| 媒体回执 | 同一事件带 `media_facts`（形状与历史页 `message.media_facts` 相同，前端复用 `mediaFacts.ts` 渲染） |

## 二、逐项结果（17/17）

> 每项都按「先复现 → 再修复 → 再验收」。定向命令只跑受影响文件，**没有跑全量测试、没有触发或重跑 CI**。

### 1. Markdown 把 15:00 显示成 15 —— 已修
- **复现**：基线渲染 `15:00` 只剩 `15`（有序列表、表格、成果卡正文三处一致）。
- **根因**：唯一解析管线 `utils/markdownTree.ts` 装了 `remark-directive`，把 `:00` 解析成 textDirective{name:"00"}；两个渲染器对 directive 只画 `children`（空），字面量被吃掉。
- **修法**：确认全仓库没有任何真正受支持的 directive 用法后，把它从唯一管线移除（`MarkdownContent.vue`、 `replyMarkdown.ts` 的 directive 分支一并删掉），聊天正文 / 成果卡阅读态 / 原位编辑共用同一解析层。
- **定向**：`npx vitest run src/components/__tests__/markdownColonLiteral.test.ts src/components/__tests__/MarkdownStreaming.test.ts` → 15 passed。
- **界面**：docs/qio038-shots/compare-01.png、compare-01b.png（15:00 / 08:30 / 1:2 在段落、有序列表、表格、成果卡正文里完整）。

### 2. 成果卡生成后要刷新才出现 —— 已修
- **复现**：基线前端收到后端事件后板面不变（仍是 8 张卡）；刷新后才出现。
- **根因**：`INTERACTIVE_INTENTS_CHANGED` / `TURN_END` 只更新执行记录与意图清单，**没有任何板面卡片刷新路径**，事件也不带板面版本。
- **修法**：写工具 `_run_write` 在**提交成功之后**发同一事件并带 `board_version`（board_states.seq）+ `cards_changed`；`board_finish_intent` 也发终态；前端 `applyInteractiveBoardChanged` 复用既有读取做去抖、按版本去重（旧事件不回退）、只刷当前板，TURN_END 做事件丢失后的补读（且只对**本会话读过的板**生效，避免对话模式每轮去拉一块没打开的板）。
- **定向**：`uv run --frozen pytest tests/test_qio038_board_sync_events.py` → 4 passed；`npx vitest run src/stores/__tests__/qio038-board-card-sync.test.ts` → 6 passed。
- **产品入口复测（同一后端事件，未手动刷新）**：基线前端 8 张卡 → 8 张；修复后 8 张 → **9 张**（新成果卡出现）。见 compare-02.png。

### 3. 重启后已有文件卡正文与历史副本不可读 —— 已修（后端行为，无可视前后截图）
- **复现**：重启后从互动消息请 QIO 读已有文件卡：卡片显示可用，`read_attachment` 被本轮授权拒绝。
- **根因**：普通互动轮的 READ 授权只含「这一条消息的附件」，板面文件卡的附件不在其中；`read_attachment` 的互动轮门禁又只按提交快照判，于是「读卡成功」和「读正文」之间没有接线。
- **修法**：`board_read_cards` 读卡成功后，用同一个 `AuthorizationGateway` 把该卡附件并入本轮 READ 授权，并返回逐卡事实（源可用性 / 本轮权限）；`read_attachment` 在普通互动轮按「本轮读取账本」放行，未读到时给出具体原因与下一步（`not_in_board_read_scope`）。归档侧把历史副本状态与源可用性、本轮权限拆成三个事实，未取得托管副本时明确报 retryable 且绝不用当前源文件顶替。
- **定向**：`uv run --frozen pytest tests/test_qio038_board_file_card_reads.py tests/test_r29_reference_version.py tests/test_r29_reference_rebind.py` → 全绿（新增 3 例：重启等价新轮次读卡拿到 `A01：12.8 MPa`、未读卡的具体原因、未纳入卡片不可读）。
- **界面**：仅改前截图（03-before.png）。改后是「同一入口读得到正文」，属后端行为，本机没有可复现的旧副本数据做对比截图，未伪造。

### 4. 消息引用写入后要刷新才出现 —— 已修
- **复现**：基线前端收到引用事件后消息下没有入口；刷新后才出现。
- **根因**：`reference_board_cards` 归档并挂到消息后**不发任何事件**；引用摘要只在 GET 历史页时随 `message.cardRefs` 回来。
- **修法**：归档成功后用共享发布器发 `MESSAGE_FACTS_CHANGED`，`card_refs` 取 `card_references.message_ref_summaries` 的**同一份投影**（与历史页逐字段相同）；前端已由共享 `applyMessageFacts` 合并（refId 幂等、已移除引用优先、消息未载入时暂存）。
- **定向**：`tests/test_qio038_board_sync_events.py`（断言事件里的 `card_refs` 等于历史页投影）+ `tests/test_qio038_message_facts.py` + 前端 `qio038-message-facts.test.ts` 全绿。
- **产品入口复测**：基线前端事件后仍只有原有引用；修复后**新引用「QIO038验证引用 · 第 3 版」立即出现**（未刷新）。见 compare-04.png。

### 5. 文字卡/文件卡引用都显示「未命名卡片」 —— 已修（后端行为，无可视前后截图）
- **复现**：同一条消息里的文字卡与 `fixture.txt` 都显示「未命名卡片 · 第 1 版」。
- **根因**：`card_title()` 只读显式标题字段；文字卡正文首行、文件卡当时的文件名都没有进入归档快照。
- **修法**：统一标题优先顺序（文字卡：显式标题 → 正文首行；文件卡：卡片显示名 → 当时文件名），标题取自**被引用版本**并写进归档快照，旧空标题从已有归档兼容推导。
- **定向**：`uv run --frozen pytest tests/test_qio038_card_titles.py` → 全绿（含「旧引用不随当前卡片改名」）。
- **界面**：仅改前截图（05-before.png）；改后标题由后端事实决定，没有对应的旧数据可复现，未伪造。

### 6.「立即整理」显示启动，整理记录却为空 —— 已修
- **根因**：`/api/maintenance/run` 走的是通用维护调度，没有接知识整理批次，也没有和定时任务共用并发门禁与运行状态。
- **修法**：手动动作接入既有 `maintenance/scheduler.py` / `runner.py` 的知识整理调度与批次记录；区分「受理 / 已有批次在跑 / 无待处理 / 成功 / 失败」，失败保留可重试位置。
- **定向**：`pytest tests/test_qio038_e_manual_knowledge_maintenance.py` + `vitest run src/views/settings/__tests__/qio038-manual-maintenance.test.ts` 全绿。
- **界面**：compare-06.png。

### 7. 联网检查把全部不可用显示成「全部通道通过」 —— 已修
- **根因**：`runConnectionCheck()` 只看旧字段，失败/未配置没有被计入统计。
- **修法**：按 `check_state / usable / configured / reason_code` 判实际结果，兼容字段集中在一处适配；分别统计通过 / 失败 / 未配置 / 停用并保留原因；无可检查通道时直接说明；配置改动后旧结果失效。
- **定向**：`vitest run src/views/settings/__tests__/qio038-search-check-status.test.ts` → 7 passed（含「5 失败 + 2 未配置不出现全部通过」）。
- **界面**：compare-07.png。

### 8. 首次生成的意图卡写「待再次确认」 —— 已修
- **根因**：`INTENT_STATUS_LABELS.awaiting_confirmation = 待再次确认`，而首次提案就落在这个状态；详情头部又另取一份状态文案。
- **修法**：首次待确认统一「待确认」；只有授权事实（`auth.state === "reconfirm"`）说需要重来时才显示「需重新确认」+ 原因，卡片与详情同口径。
- **定向**：`vitest run src/interactive/__tests__/intentWorkbench.test.ts src/components/interactive/v2/__tests__/p3a-intent-layer.test.ts` → 全绿。
- **界面**：compare-08.png。

### 9. 意图确认按钮被邻卡遮挡 / 屏外意图 —— 已修
- **根因**：意图层只有一个 z-index（46），卡片局部工具栏（50）压在意图工具栏之上；工具栏 top 允许负值，被裁到窗口外。
- **修法**：意图层拆成 cards(46) / ui(56) 两个显式子层，工具栏上下都夹进可视区；不完整可见时给「定位」入口，复用既有居中 + 平移。
- **定向**：p3a-intent-layer 用例全绿；真实鼠标点击复测（`elementFromPoint` 证明命中的是意图按钮而不是邻卡）。
- **界面**：compare-09.png。

### 10. 多选后的「整理」被「纳入提交」挡住 —— 已修
- **根因**：多选菜单挂在卡片工具栏里，而工具栏整层 `pointer-events: none`，菜单继承了 none → 鼠标穿透到卡片上的「纳入提交」；另有第二个重复入口绕过了隐藏规则。
- **修法**：触发按钮与菜单显式收回指针（空白处仍穿透），删掉重复入口；成组不改成员的提交状态。
- **验证**：BoardToolbar 用例（含成组不改变提交状态）全绿；真实鼠标复测成组。
- **界面**：本机没有对应改前截图（10-before 缺失），改后证据 docs/qio038-shots/10-after-grouped.png。

### 11. 右侧连线锚点误命中尺寸热区 —— 已修
- **根因**：锚点层 z-index 44 低于尺寸把手层 45，右锚点中心正好落在 L 形 stroke 热区里，按下被 `corner-hit-path` 接走。
- **修法**：显式优先级：锚点层 46 > 尺寸层 45；按下即确定手势类型并沿用到释放；板缘处同样按锚点优先。
- **验证**：真实拖拽复测（从右锚点建关系、从尺寸手柄改大小，两种手势都对）。
- **界面**：compare-11.png。

### 12. 从板面卡片找不到「相关对话」 —— 已修
- **根因**：入口存在但放在 `.more-panel` 里，而该面板在六圆钮改版中被 `display: none` 隐藏，鼠标永远点不到。
- **修法**：做成工具栏第六个可见圆钮（并让逐按钮定位按 6 个算）；引用列表用共享弹窗 `QModal` 打开（原来的贴卡片浮层会被画布/工具栏宿主裁掉，1414×800 实测裁掉左侧 43px）；点一行仍走既有 `open-reference-message` 定位真实原消息，列表区分「尚无记录」与「读取失败 + 重试」。
- **验证**：真实鼠标点击圆钮 → 弹窗完整可见（1 条引用 + 「在互动板中查看」）；BoardToolbar 用例断言入口与弹窗。
- **界面**：compare-12.png。

### 13. 空答提交把接口错误原文显示给用户 —— 已修
- **根因**：`questionApiError()` 把后端 400 的整段 detail 拼进通用错误，弹窗直接渲染 `Error.message`。
- **修法**：解析结构化 `detail.errors` 并按 questionId 绑定到题目；组级提示用受控文案；首个错误可定位；保留已填答案；网络故障与已过期各有不同提示。
- **定向**：`vitest run src/__tests__/qio038-question-errors.spec.ts src/__tests__/qio038-question-api-error.spec.ts` → 8 passed。
- **界面**：compare-13.png。

### 14. 工具审批标题/按钮/授权范围互相矛盾 —— 已修
- **根因**：眉题写死「单次授权」、正文按 kind 猜「长期生效」、按钮写死「允许此次操作」；三处各说一套。
- **修法**：新增唯一投影 `approvalScopeFacts(kind, payload)`，优先级 grant.lifetime → code_boundary.lifetime → scope → 旧审批按 kind 的原策略；眉题、正文、主按钮都从这份事实取；向后兼容缺范围字段的旧记录。
- **定向**：`vitest run ApprovalFacts / UnifiedApprovalModal` 全绿（新增「三处一致」用例）。
- **产品入口复测**：注册审批 →「长期授权 / 长期生效… / 允许并长期生效」；测试执行审批（grant.lifetime=task）→「任务内授权 / 当前开发任务内有效… / 允许本任务内的操作」。见 compare-14a.png、compare-14b.png。

### 15. 媒体抽样帧送出但附件显示未读取 —— 已修
- **根因**：模型请求里确实有原图 / 抽样帧，但消息上没有 `media_facts` 事实；历史页与实时都没有统一来源。
- **修法**：在媒体材料真正进入最终模型请求后，按原消息 / 原附件 / 轮次记录事实（图片送达、视频抽样帧数、失败原因；临时帧映射回原视频附件 id），同一份事实既写进历史页也走 `MESSAGE_FACTS_CHANGED`；前端复用既有 `mediaFacts.ts / MessageItem.vue` 读法，实时与刷新后一致。请求失败时不谎报已送达。
- **定向**：`pytest tests/test_qio038_media_facts.py` + `vitest run mediaDeliveryFacts / MessageItemMediaFacts` 全绿。
- **界面**：compare-15.png。

### 16. 累计额度耗尽被提示成「没有配置 Key」 —— 已修
- **根因**：自动选择把被排除的候选直接丢弃，调用方只看到「一个候选都没有」，于是统一报 no_credential；结构化原因在事件 / 轮次结果 / 恢复记录里都被压成同一个错误码。
- **修法**：候选筛选带出排除原因（状态→启用→验证→预算，取最接近可用的那条）；唯一合格候选因额度被排除时返回 `budget_exhausted`；`TURN_END` 的 reason_code / reason 用真实原因；前端 `TurnProcess` 按原因显示额度提示与「打开用量设置」，并明确「不需要重新配置 API Key」。
- **定向**：`pytest tests/test_usage_target.py tests/test_credentials.py` + `vitest run FailedTurnRestore` 全绿。
- **产品入口复测**：把唯一候选的累计上限设为 0 后真的发一条消息 → 界面「额度已用完 … 打开用量设置 / 重新检查」，不再说没配 Key。见 compare-16.png。

### 17. 已撤销连接仍显示「Key 已验证可用」 —— 已修
- **根因**：卡片状态投影只看 `verifyState`（历史验证结论），撤销/过期没有优先决定可用性与可用操作。
- **修法**：撤销 / 过期优先决定当前可用性与操作：状态行「已撤销，当前不可用」、验证行说明历史结论保留在「用量与记录」、去掉无意义的启停与「重新验证」；概览 / 模型选择器 / 用途回退同口径，历史验证记录仍可查。
- **定向**：`vitest run src/components/models/__tests__/ConnectionCardRevoked.test.ts` → 5 passed。
- **产品入口复测**：真实撤销一条已验证连接后打开 设置 → 模型与服务：卡片显示「已撤销 · 已撤销，当前不可用」。见 compare-17.png。

## 三、截图（改前 / 改后对照）

全部放在 `docs/qio038-shots/`：单项截图 `<项号>-before.png` / `<项号>-after.png`，以及带标注的对照图 `compare-*.png`（左「修复前」/ 右「修复后」）。

| 项 | 对照图 |
| --- | --- |
| 1 | compare-01.png（聊天正文）、compare-01b.png（成果卡正文） |
| 2 | compare-02.png（同一事件：基线仍 8 张 / 修复后自动 9 张） |
| 3 | 无对照图（纯后端行为；仅 03-before.png） |
| 4 | compare-04.png |
| 5 | 无对照图（后端标题事实；仅 05-before.png） |
| 6 | compare-06.png |
| 7 | compare-07.png |
| 8 | compare-08.png |
| 9 | compare-09.png |
| 10 | 无改前截图（10-after-grouped.png 为真实鼠标成组后的结果） |
| 11 | compare-11.png |
| 12 | compare-12.png |
| 13 | compare-13.png |
| 14 | compare-14a.png（注册审批）、compare-14b.png（测试执行审批） |
| 15 | compare-15.png |
| 16 | compare-16.png |
| 17 | compare-17.png |

## 四、定向验证汇总

- 后端（受影响文件）：`pytest tests/test_qio038_*.py tests/test_r29_*.py tests/test_p3_*.py tests/test_attachment_tools.py tests/test_interactive_materials.py tests/test_usage_target.py tests/test_credentials.py tests/test_events*.py pm_qio032_submit_intents_event.py` —— 全部通过（exit 0）。
- 前端（受影响文件）：`vitest run` 19 个文件 160 项全绿，`npx vue-tsc --noEmit` exit 0，无未处理错误。
- 文档一致性：`python scripts/check_docs.py` 通过。
- **未跑**：全量 pytest / npm test；未触发、未重跑 CI。

## 五、诚实边界与未走通的路径

1. **#3 / #5 没有「改后」界面截图**：这两项修的是后端事实（读取依据、归档标题），本机没有能复现「旧归档 + 空标题」的历史数据；改前截图是实测的，改后以定向用例（重启等价读卡拿到 A01：12.8 MPa、标题取自被引用版本）为证据，不伪造截图。
2. **#2 / #4 的产品入口复测是「真实事件 + 真实前端」**：同一后端事件分别打到 6c8da6ca 基线与修复分支的浏览器前端（同一数据库、同一操作路径），差别只在页面是否自动更新；**没有**走「真实模型调用工具」的完整链路（本机无非确定性模型；用脚本约定的假厂商模型无法预知 submission_id 等轮次事实）。后端一侧的事件载荷另有 pytest 断言（board_version == 写入后的 seq、card_refs == 历史页投影）。
3. **#10 缺改前截图**：该项的原缺陷是「鼠标穿透到纳入提交」，本机保存的只有成组后的改后截图。
4. 并行子智能体在本轮中途因上下文耗尽退出，其中 A 的两项、B 的 #3、C 的 #12、F 的截图与收尾由主智能体接手完成并统一复核（不是「子智能体顺利完成」）。
5. 推送使用 `[skip ci]`（仓库 CI 对所有分支 push 跑完整矩阵；`[skip ci]` 是仓库既有跳过方式），只推修复分支，未强推、未合并、未发布。

