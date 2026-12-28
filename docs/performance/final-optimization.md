# QIO 0.3.8 最终优化收尾记录（代码精简、R5 修复与功能等价性）

> 记录日期：2026-12-28。本轮是 QIO 0.3.8 性能优化的最后一次集中开发：以可证等价的生产代码精简为主，完成 3C 遗留 R5-1 / R5-2，不新增功能、不改产品设计、不改版本号、不新增依赖或数据库迁移，不重新启动 A2、B1 等路线。

## 1. 基线与交付

- 开发基线：`origin/perf/qio-038-phase3c` = `869e595b0e3119f7273c9087ed997f2f2fb55166`（2026-12-28 fetch 后核对，无更新）。
- 独立 worktree：`D:\qio-dev\worktrees\qio-p3c-final`；分支 `perf/qio-038-final-optimization`。未改动 `D:\qio-dev\qio` 或其他 worktree。
- 复用现有前端 `node_modules` 与后端 `.venv`（worktree 内 junction），未安装依赖、未运行生产构建或打包。
- 首次推送与核对：独立分支 `perf/qio-038-final-optimization` 普通推送成功，推送端点 SHA `b48dc2ae63cf0d6b0e75f7ea9d4ffc6099f9fb60`；本地 `HEAD` 与远端引用 `refs/heads/perf/qio-038-final-optimization` 完整 SHA 一致。GitHub Actions `gh run list --commit` / `--branch` 均返回 `[]`，commit check-runs `total_count=0`，没有产生 CI。只普通推送独立分支，没有 PR、标签、版本发布，没有修改工作流或手动派发 CI。本文档提交后最终 SHA 以最终回复与 `git rev-parse HEAD` / `git ls-remote` 为准。

## 2. 实际精简的模块与等价依据

### 2.1 前端：R5 修复和聊天事件状态收口

- 完整生产文件：[session.ts](../../frontend/src/stores/session.ts)、[events.ts](../../frontend/src/stores/events.ts)。
- **R5-1 无阶段事件中的旧话题正文**：`resolveFormalSegmentDelivery` 在 `phase === null` 时保留首次真实 v2 段的 scope 建立；一旦当前轮已有 scope，只放行同 answer/topic/epoch 的正式段、已存在旧段的收尾原位校准和 append（交 `pushAssistant` 增量/断档规则）。旧代次、不同 topic/answer 或不带完整 answer/topic/epoch 身份的 v2 正式快照一律拒绝，不能新建正文，不从孤立帧推断批准换题，也不自动推进更高代次；缺身份 / 旧身份的 append 不在 resolver 放行成新正文，继续交 `pushAssistant` 按既有身份校验标记断档且不拼接。旧协议无 v2 身份时保持 `deliver`。
- **R5-2 过期校准与序号**：从 `pushAssistant` 的既有最终快照/通用去重规则提取纯函数 `assistantSnapshotSeqAccepted(existing, seq, final)`（缺省 seq / 尚未收到 seq 放行；低序号拒绝；相同序号仅最终校准放行；更高序号放行），`pushAssistant` 与 `events.ts` 的 `calibrate` 共用；旧段校准成功后写回有效 `assistantSeq`。`TURN_END.answers` 路径未改，仍为权威分段校准。
- **删除的无消费者状态**：`FormalDeliveryPending.afterEpoch`、`_formalDeliveryScopes`。核对结果为只写不读（或只在 reset/写入处出现），全 worktree 无读取方；不承担恢复或延迟帧所有权保护，保留的 `_formalDeliveryScope` / `_formalDeliveryTurnId` / `_formalDeliveryPending` 仍负责真实范围、代次和 pending。
- **类型修正**：`_sameFormalScope` 第二参数改为仅依赖 `answerId/topicId/deliveryEpoch` 的 `Pick` 类型，消除基线遗留的 `vue-tsc` 参数不匹配；严格比较表达式未改变。
- 没有把前端事件重构为独立框架；没有修改原有渲染、交互或旧协议累计快照规则。

### 2.2 后端：模型循环、正式回答与 SSE 编码器

- 完整生产文件：[loop.py](../../backend/src/agent/core/loop.py)、[core/answer_segments.py](../../backend/src/agent/core/answer_segments.py)、[turn.py](../../backend/src/agent/core/turn.py)、[bus.py](../../backend/src/agent/api/bus.py)。
- **无效辅助与字段**：删除没有实际生产/动态/测试消费者的 `_AssistantStream._auth_attempted`、`_provisional_body`，`AgentLoop._confirmed_text`、`delivered_formal_count`，`core.answer_segments.is_strict_prefix`、`incremental_append`（实际 SSE 编码器直接使用自身状态，不再调用旧辅助）和重复的 `PREPARE_HISTORY` 常量声明。
- **等价重复实现合并**：`_AssistantStreamEncoder._forget_identity` 与 `_drop_identity` 原本函数体完全一致，统一使用 `_drop_identity` 并删除旧名。
- **暂存计算顺序**：`_stage_answers` 在 `_stage_lock` 内先做空交付检查及约 1.2 秒节流判断，只有非节流窗口/强制节点才调用 `delivered_answers()` 构造完整回答数组、状态与 JSON 签名；节流命中、空交付、失败补存、dirty、唯一延迟任务、最终保存防迟到覆盖与强制保存路径均保持原语义。
- 未把“已声明正文 / 已获授权 / 已实际交付 / 已封存 / 逻辑回答完成 / 整轮完成”混为一种状态；声明后合法工具调用、后续分段、工具顺序/幂等、审批、提问暂停、停止/失败保留全部未改。

### 2.3 后端：回答持久化、暂存与恢复

- 完整生产文件：[services/answer_segments.py](../../backend/src/agent/services/answer_segments.py)、[topic_recovery.py](../../backend/src/agent/services/topic_recovery.py)。
- 删除无生产/动态/测试调用的 `merge_raw_answer_metadata`、`AnswerSegmentStore.mark_answered_in_tx`（实际事务直接调用模块级 `mark_answer_segments_answered`）、`AnswerSegmentStore.list_for_turn`；`metadata_only_from_staged` 等仍有真实生产依赖，保留。
- 删除 `read_answer_segments` 中紧随主 snapshot 处理块的重复 `if snapshot is not None and message_row is None` 分支：该路径在 `status != answered` 且 segments 非空时已在主块返回，其余条件在删除前也本来为假或被前置处理，属于静态不可达的重复代码；仅 answered 暂存行且无正式消息原本也返回空，旧数据兼容边界未变。
- 删除 `restore_answer_segment` 中无任何读取方的 `record_view = _answer_segment_record_dict(conn, staged)` 纯构造。
- 保持每条逻辑回答一条正式 assistant 消息、正文单份、紧凑分段元数据、字符区间偏移、旧消息 legacy、事务边界、权限复核、导航版本、活跃任务/迟到执行者保护、恢复不重跑模型/工具和长期记忆不重复。

### 2.4 前端：互动板状态、画布渲染与资源生命周期

- 完整生产文件：[interactive.ts](../../frontend/src/stores/interactive.ts)、[BoardCanvas.vue](../../frontend/src/components/interactive/BoardCanvas.vue)、[BoardLiteLayer.vue](../../frontend/src/components/interactive/BoardLiteLayer.vue)。
- 删除 `endSaveRecoveryRound` 中空的 `if (...) {}`，`saveRecoveryRoundByBoard.delete` 对不存在键本来就是 no-op。
- 删除无模板、脚本、测试或对外暴露消费者的 `renderRectById` computed，避免每次响应式更新重建无用矩形索引。
- 删除 `BoardLiteLayer` 中只写不读的 `lastPaintedKey`、`paintFailed` 及赋值；绘制结果、清屏、try/catch、`paintedCount` 与层级切换原样保留。
- 未改动 `boardSaveSessions` 的跨板保存会话/迟到回执归属、草稿、撤销重做、视口、保存冲突或恢复协议，也未改 `FULL_EXIT_SCALE` / `FULL_ENTER_SCALE`、Lite/普通切换、挂载、视口裁剪、图片资源池、图片质量或权限版本。

### 2.5 其余模块的只读结论（无生产改动）

- Agent E 对启动/附件恢复、本地模型/向量索引、原文搜索/记忆星球/临时文件做了限定只读盘点。未发现本轮值得冒险实施且可证明安全的删除项。记录几个保留点：启动流程每步只调用一次既有恢复；附件 digest 前后多次 `stat`/identity 校验是防替换安全序列，不能合并；`reload_embedding()` 不重写；索引/热接顺序不改；`/api/planet/overview` 与 `ended_overview` 存在两次聚合查询的候选，但涉及响应组装与删除旧契约风险，本轮未实施；临时文件重复 stat 也保留以避免改变 TOCTOU/返回契约。Agent E 未修改文件。
- 未新增缓存体系、后台常驻服务、调度器、LRU 或资源扫描器。

## 3. 代码统计（开发前后）

生产代码统计只计 `backend/src/` 与 `frontend/src/` 非测试源码；前端测试目录与遗留测试文件不计入生产统计。统计口径按 Git 跟踪文件实际行数；测试代码、文档、脚本与性能工具另外列出。

| 指标 | 优化前 | 优化后 | 净变化 |
|---|---:|---:|---:|
| 后端生产代码 | 186,302 行 / 310 文件 | 186,228 行 / 310 文件 | -74 行 |
| 前端生产代码 | 176,494 行 / 351 文件 | 176,495 行 / 351 文件 | +1 行（R5 共享序号纯函数与类型修正带来的少量新增） |
| 生产代码合计 | 362,796 行 / 661 文件 | 362,723 行 / 661 文件 | -73 行 |
| 测试代码（后端测试 + 前端测试） | 470,119 行 / 1,560 文件 | 470,308 行 / 1,560 文件 | +189 行（R5 定向回归） |
| 文档（docs/*.md） | 80,317 行 / 402 文件 | 80,432 行 / 403 文件 | +115 行 / +1 文件（收尾报告与 P134 补充） |
| 外部依赖数量 | 后端 13 个 project dependencies（dev 可选另列）；前端 19 个 runtime dependencies、10 个 devDependencies；锁文件未改 | 与优化前相同 | 0 新增 |

- 新增生产模块：0；生产文件数量不变 661。
- 数据库迁移：0；版本号：0 变化；用户操作变化：0；功能删减：0。
- `frontend/src/__tests__/p3c_delivery_scope.test.ts` 为本轮新增 R5 定向回归用例，属于测试代码，不计入生产精简。
- 生产代码净减少 73 行：后端净减 74 行，前端因新增共享序号接受纯函数与类型修正净增 1 行；没有用测试文件行数制造生产负增长。测试代码单独增加 189 行，仅用于 R5 回归（含 F 独立审查补充的缺身份 v2 边界用例）。

## 4. R5-1 / R5-2 结果

- **R5-1 已复现并修复**：复现前当前话题 B、epoch 2 先到正文后迟到旧话题 A、epoch 1 正文，验收要求仅保留 `['新话题正文']`；基线实际 `['新话题正文','旧话题正文']`，对应红灯；修复后该用例通过。保留无阶段正常流、同 scope 合法新段、旧话题既有段原位收尾校准、旧协议兼容和 append/断档规则。F 独立审查另发现且 Lead 已修复的边界：已建立 scope 后收到缺 `answer_id/topic_id/delivery_epoch` 但带 `protocol_version: 2` 和 `segment_id` 的孤立快照会绕过；新增缺身份 snapshot 用例修复前得到 `['新话题正文','缺身份的迟到正文']`（红灯 1 failed / 19 passed），修复后仅保留新话题正文；缺身份 append 用例确认继续由 `pushAssistant` 标记断档且不拼接、不新建。
- **R5-2 已复现并修复**：复现前旧段落已收到 seq 1 A1 / seq 3 A1A2，合法批准换题并收到新话题正文后，迟到旧段 seq 2 final A1 覆盖为 A1；修复后结果 `['A1A2','新话题正文']` 且旧段 `assistantSeq` 仍为 3。合法同序号最终校准、更高序号校准、校准后更低序号不回退、TURN_END.answers 权威校准都通过定向断言。

## 5. 功能等价性与定向验证

验证严格限定在修改涉及的调用链与既有回归；未运行全量测试、E2E、真实模型、GPU/向量重建、桌面打包或 CI，未重复执行通过后且代码未变的同一组测试。

| 功能模块 | 实际修改 | 验证方式与结果 | 使用方式变化 |
|---|---|---|---|
| 对话与流式回答 / 话题切换 | R5 路由、共享 seq 接受判断、缺身份 v2 边界、删除无用状态 | 前端 P3C 三文件 49 passed（`p3c_delivery_scope.test.ts` 20、`p3c_assistant_merge.test.ts` 25、`p3c_events_protocol.test.ts` 4）；原 R5 红灯 3 failed / 14 passed 后转绿，F 新增缺身份用例红灯 1 failed / 19 passed 后转绿；`vue-tsc --noEmit` exit 0 | 无；旧话题/缺身份正文不再混入新话题、旧序号不再覆盖较新正文属于指定错误修复 |
| 后端正式回答、暂存、工具/提问 | loop 去死字段/辅助、暂存节流前移；答复保存/恢复去死辅助与不可达分支 | 后端 P3C 七文件全部通过：`test_p3c_stream_closeout.py`、`test_p3c_answer_metadata_closeout.py`、`test_p3c_segment_persistence.py`、`test_p3c_lead_integration.py`、`test_p3c_topic_switch_delivered.py`、`test_p3c_ask_user_after_delivery.py`、`test_p3c_incremental_sse.py`；对应收集节点分别 9 / 15 / 11 / 4 / 10 / 7 / 27，共 83 | 无；同一逻辑回答单消息、暂存/强制/收尾/工具审批/提问/话题/长期记忆规则不变 |
| 后端外围 SSE/阶段/去重 | bus 等价封装合并、core/turn 去重复声明；p3c 集合验证 | 直接相关既有旧测试 10 个文件跑过：9 个通过，1 个旧契约失败为基线既有 `test_r5_answer_duplication_verify.py::test_late_tool_call_after_declaration_warns_and_is_not_executed`（3C-2 新契约已改为声明后合法工具可执行，本轮未触碰该路径）；不修改旧测试掩盖，未把该失败计为本轮回退 | 无；未扩大全量测试 |
| 互动板 | 删除空 has 分支、无消费 renderRectById、只写不读 state | 15 个相关既有定向文件（保存/草稿/恢复/视图/渲染计划/Lite/资源权限）173 passed；`vue-tsc --noEmit` exit 0；存在原已存在的 Vue extraneous listeners 测试警告，未发现失败 | 无；保存、撤销、草稿、缩放/视口、Lite、图片质量/资源池不变 |
| 图片与附件、启动/搜索/索引/记忆星球 | 只读排查，无生产改动 | 未验证/未重跑未修改模块；保留原实现 | 无 |

## 6. 轻量性能对比

本轮没有进行真实模型、浏览器、冷启动或完整性能矩阵，也不重复第一/二/三/四阶段既有性能实验。仅对 `_stage_answers` 的确定性工作量做了一次仓库外临时脚本对比：固定基线 `869e595b…` 的 `loop.py` 源与最终候选分别用同一合成段集合，在同一进程、同一假 store、约 1.2 秒节流窗口内连续调用 100 次 `_stage_answers(force=False)`；每版 1 次预热、3 次正式测量。三次结果一致：基线 `delivered_answers()` 调用 100 次，候选 0 次；两版 `json_dumps` 为 0、store 写入为 0、调度延迟任务各 100 次、结束时 `_stage_dirty` 均为 true，语义结果一致。该结果只证明节流窗口内不再构造完整快照（每版快照段数相同），不是毫秒耗时或全场景提速承诺；临时脚本留在仓库外，不提交。既有 P3C 暂存节流/失败补存/强制保存回归用例通过。其余删除项属于无消费者辅助/只写不读状态或调用层级收缩，以调用方证据和定向等价回归证明，不制造性能数字。

## 7. 主动放弃或保留的高风险精简

- 未删除/合并没有充分证明的恢复、会话归属和权限/安全检查；`boardSaveSessions`、渲染计划 tracker、图片租约/池与旧段恢复协议保留原状。
- 未合并附件 digest 前后 stat/identity 防替换安全序列，未重写 `reload_embedding()`、索引建立、模型热接或检索排名。
- Agent E 指出的 `/api/planet/overview` + `ended_overview` 重复聚合查询经核对 `overview()` / `ended_overview()` 及 `test_planet_api_layers.py` / `test_planet_browse.py` / `test_topic_ended.py`：若要合并需新增跨 server/planet 的公共入口并改输出组装，收益不抵本轮范围和回归风险，明确保留原实现；临时文件重复 `stat`、附件 payload 的多次只读事实计算同样保留，避免为了小收益改变 TOCTOU/返回契约。
- `merge_raw_answer_metadata` 等只删有全仓无消费者证据的项；`metadata_only_from_staged` / `saved_answer_metadata_from_staged_row` 有真实间接/直接生产依赖，保留。
- 未启用 A2、B1 或其他暂停路线，未修改模型提示词、模型参数、工具调用协议、数据库 schema/迁移或前端视觉设计。

## 8. 未验证范围与限制

- 未跑全量 pytest / Vitest、真实浏览器截图/视觉验收、桌面 WebView2/Tauri、打包安装和发布；未运行真实模型推理或 GPU/向量索引性能测试。
- 只对实际改动涉及的路径做定向验证；启动/附件/搜索/记忆星球等仅只读排查，未声明它们完成新验证。
- 发布 CI：仅以 `[skip ci]` 提交普通推送独立分支，不手动启动 CI；推送后应核对 GitHub Actions 无对应运行。
- 既有历史性能数字在 [phase3c.md](phase3c.md) 原样保留；本轮不覆盖、不改写。

## 9. 独立复核与提交

- 独立只读审查 Agent F 初次结论为 **CHANGES_REQUIRED**：阻断项为无阶段路径在已有 scope 后遇到缺 `answer_id/topic_id/delivery_epoch` 的 v2 snapshot/append 仍可绕过（Lead 已按 TDD 先复现再修复，并保留既有的 append 断档标记契约）；文档曾短暂使用旧统计，现已按最终工作区精确复核。其余逐项（删除项无消费者、旧数据/协议、工具审批/记忆、取消恢复、保存幂等、草稿/撤销、视觉/范围）审查无阻断，另有 `_stage_answers` 时钟前移的微小时序差异非阻断观察。Lead 随后请 F 对缺身份边界作一次定向只读复核，结果见最终回复与提交说明。
- 首次推送提交（生产与验证文档已入库）：`bc6435f6d5a4c22c22dc1fc0daa32eef307ad8fd`、`7e36bcdec2d4c1a37ac0a8d5368f29746d9240ec`、`b5c7f7922c726ef12dae4600cd26f5d8d79ae014`、`b48dc2ae63cf0d6b0e75f7ea9d4ffc6099f9fb60`。远端分支：https://github.com/HebiIsHere/QIO/tree/perf/qio-038-final-optimization 。首次推送后 Actions 无运行；本段回填提交本身亦带 `[skip ci]`，最终本地/远端 SHA 与运行记录见最终回复。
