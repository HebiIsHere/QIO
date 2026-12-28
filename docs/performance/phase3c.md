# QIO 0.3.8 第三阶段 C：分段正式回答与长回复增量传输 / 渲染

> 2026-12-27。本轮 3C-2（正式回答提前交付与分段机制）+ 3C-3（增量 SSE、长回复 Markdown 调度）。未触碰视觉改造、第四阶段 B、版本发布。
>
> **2026-12-28 收尾修正（R1–R5）**：独立验收后在原分支集中修正流式暂存、工具信号冻结、保存后分段元数据/终止状态、前端缺失段恢复与话题/交付代次范围校验。收尾基线为已验收提交 `8b9a9fa1032f45e8f83dc4b9143377c6a4a68c81`；本节所记 P1/P2/P3 数字仍是修复前的原 3C 实测，未重新测量、未覆盖。收尾最终 SHA 见最终回复。

## 1. 基线与交付身份

- 基线 origin/perf/qio-038-phase4a3，完整 SHA fb9295be8d6d2ad6eb91e9d274ebb29e3a1855ad（fetch 后核对；没有更新的有效修复提交）。
- 开发分支 perf/qio-038-phase3c，独立 worktree D:/qio-dev/worktrees/qio-p3c；没改其他工作目录。
- 最终提交完整 SHA / 远端见最终回复（git log / git ls-remote 核对）；只普通推送独立分支，未建 PR、未合 main、未触发或修改 CI。
- 内部契约：[phase3c-contract.md](phase3c-contract.md)。性能脚本：[tools/p3c/](tools/p3c/)。原始结果留在仓库外 D:/qio-dev/_p3c-evidence/perf2/。

## 2. 最终技术方案

### 2.1 正文段与执行分离（3C-2）
- backend/src/agent/core/answer_segments.py：纯数据 AnswerSegment、join_answer_segments（段间恰好一个空行、段内逐字不改）、逻辑回答序列化与协议身份。
- 身份：answer_id（逻辑回答，跨同任务多段）/ segment_id == delta_id（一次模型调用的正文段，稳定）/ delivery_epoch（批准换题续作 +1，主答案 1 起）/ sequence（1 起）。
- TurnResult 追加 segments / answers / final_delivery_status（complete|stopped|paused|failed），旧字段保留；final_content 对单逻辑回答为全部已交付段合并（单段逐字不变），多逻辑回答取最后一个活跃答案，其他答案全在 answers。
- AgentLoop：[[QIO:ANSWER]] 只授予这一段正式正文交付身份，不结束执行循环。有工具时先收尾校准本段（streaming=false）、封存（sealed + 强制暂存），再走原注册 / 权限 / 审批 / 执行管线；工具结果按实际顺序回填，继续调用带集中提示 prompts.segmented_continuation_note() 告知已交付段保留、依据真实结果继续、不要重复、修正须明确追加。
- 直接回答仍只 1 次模型调用；工具失败后可继续说明；allow_no_answer / 兜底仅服务零交付；已交付任意段后 _maybe_fallback 直接返回 None，不再额外请求模型。
- 停止 / 异常 / 不完整结束保留已交付段并如实标 stopped / failed / interrupted（ctx.delivered_turn_result 进 TURN_END）；用户停止 / 执行失败不撤回已交付正文。

### 2.2 阶段门：逐段交付授权（未全局绕过）
- 从未删除 DECISION_OPEN / _gate_active，也没有为提前流式把整轮设成 ANSWERABLE。
- 普通聊天 DECISION_OPEN：只有带 authorize_delivery 回调的流在完整合法声明出现后询问上层；程序事实校验 chat（非 plan）、无暂停 / 丢弃 / 未完成话题操作 / 待重建上下文、未取消、topic / epoch / answer / delta 已知并满足 _topic_answer_preconditions()。允许只登记 _released_segments 这一段；ASSISTANT 附 protocol_version=2 / mode=snapshot / segment_id / answer_id / topic_id / delivery_epoch / delivery_authorized=true。
- 前端 stores/events.ts 只对 delivery_authorized===true + protocol v2 + segment_id 的这一段快照 / 增量放行；整轮仍然 decision_open。后续调用里的 switch_topic / create_topic 照常进入话题申请桥（独立审查 P0 修复）。
- plan 规划交付、F01 无发布前提、可恢复失败、既有 ANSWERABLE 后迟到话题工具等旧保护保留原语义。
- 内建安全：_AssistantStream.note_tool_call 首次信号起冻结（_formal_frozen）已发布正文范围；工具参数碎片永不进正文；声明跨块 / 参数多块 / 先工具碎片后文字由适配器与 _probe 处理；顺序不确定保守缓冲；未声明正文仍一次性降级（不猜角色）。

### 2.3 保存、上下文与长期记忆
- 迁移只追加：storage/schema.py 新增 95 answer_segments（answer_key 主键的一行 / 逻辑回答，仅紧凑段身份与文本，无媒体 / 工具日志 / 历史）与 96 补偿入口（94 全部语句 + 新表 / idx_answer_segments_turn / idx_answer_segments_answer）。REQUIRED_OBJECTS 登记新对象。messages schema 与 answer_key 部分唯一索引不变，不重写旧消息；旧消息按单一正文段兼容读取。
- services/answer_segments.py AnswerSegmentStore.stage：按逻辑回答行 upsert，内容 / 状态不变不写，终态不回退；循环节流（内容变化且距上次 >=1.2s 才轻量写；封存待工具前、提问前、停止 / 异常 / 收尾、换代次强写）。失败返回 False 记 ctx / trace，不让轮次崩、不重放工具。
- services/turn_orchestrator.py：每轮构造 store 并传入 loop 身份参数；persist() 按 save_plan_for_answers 对每个逻辑回答调用既有 save_normal_answer：主答案 key=answer_key_for(turn, user_message_id=...) 不变，续作 key=answer_key_for(turn, user_message_id=None, operation_id=answer_id)，主答案先存、幂等重试复用；同一保存事务 mark_answer_segments_answered 清暂存标 answered。保存失败仍写共享 stash + pending 恢复记录并通知收件箱。正文只存最终 messages 一条。
- 记忆：本轮正常收尾或明确中止后由既有 memory.append_message -> ingest 对每个逻辑回答的最终合并正文写一次，不逐段抽取；不新增模型调用、记忆评分或分类。
- 同轮模型上下文按真实顺序 append completion.message / tool 反馈 / 继续提示，不重复注入；预算 / 压缩 / 多模态不变。下一轮历史只有合并后的正式回答一条，不把工具参数 / 详细日志再注入普通后续对话。

### 2.4 提问、审批与话题切换
- 权限审批不改变原规则；等待前已交付段保留、批准后原消息继续、拒绝后真实拒绝结果交模型。
- ask_user 只执行 ask_user、同批其它调用不执行、成功即暂停的规则不变；_drop_call_body 只丢当前未交付文字，保留此前已封存段与最后回答身份；暂停轮带已交付 A、persist 仍保存（question_paused trace 保留）。用户回答后沿用 question_resume 生成关联新轮 / 新回答，不造重复用户输入。规划交付 suppressed 仍不交付 / 不保存。
- 话题切换 case A（未交付正文）：沿用既有 rebind_turn_to_topic 搬迁原消息 / 绑定 / 重建 system 的流程（_apply_topic_rebuilds 非续作分支保持原样）。
- 话题切换 case B（已交付正文）：检测 loop.has_live_delivery() / ctx.answer_delivered 后走 _rebind_delivered_topic_continuation：旧用户消息 / 旧回答 / 旧绑定不搬；目标话题新开片段与稳定续作 ans_<short>_e<epoch>（delivery_epoch+1，幂等不重复递增，store.mark_continuation 记 parent / from_topic）；桥在批准执行后随 directive 回传 topic_application_continuation。_apply_topic_rebuilds 仅构造目标话题 system + 集中续作提示 + 原请求原文（清 media_parts，不带旧历史 / 工具结果 / 旧附件）。旧答案与用户问题留旧话题，新回答在目标；_apply_tool_nav_rebind 不再搬已交付消息，_record_media_facts 归属来源话题。拒绝同话题同 answer_id 新段继续；重建失败走既有 RECOVERABLE_FAILURE（不假成功、不用旧上下文生成新正文，旧段保留）。

### 2.5 增量 SSE 与前端合并（3C-3）
- api/bus.py：EventBus 仍存权威累计快照，_Subscriber 合并语义不变。只有 GET /api/events?assistant_stream=v2（server.py 读取；旧连接逐字节不变）启用的每连接 _AssistantStreamEncoder 在 subscriber.get() 之后、sse_format 之前：同一完整身份（turn / delta / answer / topic / epoch / role / evidence / interim）下，上次实际发出的脱敏累计正文是严格前缀、streaming=true、seq 更大，才发 mode=append + append 新后缀 + base_seq + seq 并省略 content；首次、重连、合并后首帧、非前缀（脱敏 / 校准变化）、final、角色变化、interim、RESYNC、溢出重置都为完整 snapshot。状态有界，不改写总线历史与 id / ts。
- 前端 services/events.ts 始终带 assistant_stream=v2，保留 ticket、Last-Event-ID、dedup、重连；旧后端忽略未知参数。stores/events.ts 在旧 content.trim 守卫之前分流 append；stores/session.ts 仅身份一致、非 interim、base_seq===assistantSeq、seq>assistantSeq 才拼接；重复 / 倒序幂等忽略；身份 / base_seq 不匹配标 assistantStreamGap、保留最后正确内容且不算完成，忽略后续 append 直到权威 snapshot（每段 final 必 snapshot）替换并清断档。旧累计快照协议不变。
- TURN_END（core/turn.py 载荷、events.ts / session.ts）：新协议带 answers（answer_id / topic_id / delivery_epoch / status / content / segments[] 含 segment_id / sequence / content / status）与 final_delivery_status；前端按 segment_id 逐段校准自己的内容 / 状态 / 身份，final_content 绝不覆盖单段；核对 / 注记只贴最后逻辑回答最后一段；未校准前断档保持流式。缺 answers 的旧生产端走原 applyFinalAnswer。
- stores/session.ts 用按 messages 数组的 WeakMap 有界 deltaId 索引加速消息定位（数组替换 / 长度变化重建，命中校验当前数组持有与身份），避免每次正文更新全表 find。

### 2.6 Markdown 解析调度（无视觉改动）
- components/MarkdownContent.vue 可选 streaming prop（默认 false 旧同步；MessageItem.vue 只给仍在流式增长的非过程正式段传 true）。最新原文与渲染 HTML 分离：首个可交付内容立即同步解析；之后高频增长合并到约 80ms 窗口、最大等待 240ms；落定 / 停止 / 失败（streaming->false）立即同步 flush 并清除定时器；卸载 / 切消息取消 task（job 代号 + disposed）；既有 reveal 路径保持不变不叠第二层节流。管线、安全过滤、高亮、复制与全部样式未改。
- 只读观测：导出 markdownPipeline.stats（count / totalMs / lastMs）与 resetMarkdownMetrics；events.ts 仅 VITE_QIO_PERF_PROBE=1 时记录事件到 globalThis.__QIO_PERF_SSE（有界、默认关闭）。

## 3. 协议兼容与直接变化

- ASSISTANT 保留旧字段追加 v2 身份；仅 opt-in v2 连接收 append；旧客户端 / 旧后端不改。
- TURN_END 追加 answers / final_delivery_status / segments；answer_id 仍是最后已交付段的 delta_id，不是逻辑 ans_ 身份。
- 迁移 95/96 只追加，旧消息 / 旧恢复记录兼容。
- 提示词更新 CONTENT_ROLE_PROTOCOL（prompts.answer_protocol 唯一来源）：声明只代表这段可交付、任务未结束；工具后依据真实结果继续、避免重复；新信息推翻结论须明确追加修正；未执行不得称已完成；提问 / 换题走既有工具。集中新增 segmented_continuation_note() / segmented_continuation_resume_note()（零参）。

## 4. 性能实测

环境：同一台 Windows，本机无头 Edge CDP、Vite dev 实际页面 + 真实 uvicorn 后端 + 隔离 QIO_DATA_DIR、同一 Lead 编写的本地 OpenAI 兼容假流式 provider（无联网、无真实 Key；同一 3,600 / 9,600 字符正文、固定分块 / 间隔）。基线固定 fb9295be；候选为最终工作树；每场景每版 1 次预热 + 2 次正式，三场景串行、无并发、无 build。脚本 docs/performance/tools/p3c/fake_stream_provider.py、probe.py、probe.mjs；原始 JSON 在 D:/qio-dev/_p3c-evidence/perf2/。

口径边界：假 provider 只是模型替代，结论读 QIO 自身链路；P1/P2 基线普通 DECISION_OPEN 路径是旧实现整段缓冲至模型结束一次性交付，候选同入口逐段授权提前流式——比的是普通回答路径的用户体验。P1/P2 的「等效累计字节」是从候选连接实际发出帧日志按每帧累计 UTF-8 正文反推，不是基线实测流式字节；P2 基线只解析 1 次是整段到达一次，不能据此说基线更慢或传输更大。P3 基线未完成任务，不能与完成任务的候选耗时做百分比比较。

### P1 普通长回答（3,600 字符、合法声明、36 字符 / 40ms）

| 指标（正式两次） | 基线 run1 / run2 | 候选 run1 / run2 |
|---|---:|---:|
| 首段后端正式 ASSISTANT 相对发送 | ~5,024 / 5,043 ms（整段模型完成后） | 572 / 691 ms（模型生成约 4.7 s 中） |
| 首段前端可见（DOM 有效正式文字，相对发送） | 5,079 / 5,075 ms | 630 / 754 ms |
| 模型首块 -> 页面可见 | 4,628 / 4,643 ms | 59 / 64 ms |
| 完整回答落定 TURN_END 相对发送 | 5,065 / 5,053 ms | 5,445 / 5,414 ms（约 +0.36~0.38 s / +7%） |
| provider 主模型调用 | 1（含 2 个本地非主流初始化辅助共 3） | 1（共 3） |
| 最终 DB 正文 / 页面可见最终文字 | 3,600 / 3,554 | 3,600 / 3,554 |
| ASSISTANT 事件 / 快照 / append | 1 / 1 | 101 / 2 / 99 |
| 等效累计字节 -> 实际 ASSISTANT 帧字节 | （旧协议单帧 7,569 B） | 420,243 -> 66,510（−84.2%） |
| Markdown 解析次数 / 累计耗时 | 1 次 / 10.1、14.5 ms | 51 次 / 114.4 ms；49 次 / 81.3 ms |

- 候选模型生成 4,748 / 4,632 ms；首段页面可见比模型完成早约 4.8 s，用户确实在模型结束前开始阅读。可见文字剔除声明、隐藏 tw-char、aria-hidden / 复制按钮，非空泡 / 等待文字。
- 完整回答时间略增（前端逐块发布节奏 + 收尾调度约 +0.36 s），没有稳定明显退化，首段收益真实。

### P2 长回复传输与渲染（9,600 字符中英 Markdown：标题 / 列表 / 引用 / Python+JS 代码块 / 表格 / 链接）

同节奏 provider（120 字符 / 35ms）：基线普通入口整段后单帧交付；候选流式 81 次 ASSISTANT。

| 指标（正式两次） | 基线 run1 / run2 | 候选 run1 / run2 | 变化 |
|---|---:|---:|---:|
| 实际 ASSISTANT 帧总字节（含 SSE envelope） | 14,953 / 14,953 | 70,976 / 70,976（79 append + 2 snapshot） | 同一批 81 帧序列下，相对逐帧累计全文传输的等效累计快照约 624,129 B -> 实际 70,976 B，−88.6%；不是相对原版实际总传输量降低 88.6% |
| ASSISTANT 接收事件次数 | 1 / 1 | 81 / 81 | 79 个增量只追加新后缀 |
| Markdown 解析次数 | 1 / 1 | 28 / 31 | 81 帧 -> 28 / 31 次（约 −62%～−65%） |
| Markdown 累计解析耗时（ms） | 40.2 / 73.2（单次整段） | 568.2 / 245.2（累计多次） | 单次整段仍更低；候选远低于逐帧 81 次重复解析；两次波动大，如实记录 |
| 最终页面可见正文 / DB 长度 | 8,046 / 9,600 | 8,046 / 9,600 | 一致，无缺字 |
| 首段前端可见（相对发送） | 4,162 / 4,493 ms（整段完成后） | 927 / 603 ms（模型生成中） | — |
| 主线程 longtask 数 / 总时长（ms） | 3 / 359、4 / 595 | 5 / 565、3 / 232 | 无稳定新增；波动不作物理论断 |

- 最终 HTML 与一次性渲染一致（表格 / 列表 / 任务列表 / 代码块 / 引用 / 链接 / 高亮 / 复制）由定向测试覆盖。
- 基线只解析 1 次是整段到达一次，不声称基线渲染更慢；本轮收益是高频流式增长下合并重复解析，以及 append 使同一流式帧序列的实际 ASSISTANT 帧字节约为逐帧累计全文重传的 11.4%（上述 −88.6% 仅指这一同帧序列等效口径；原版实际只发一帧 14,953 B，不能表述为相对原版实际总传输量降低 88.6%）。

### P3 多段回答与工具调用（正文 A -> memory_search -> 正文 B -> fs_read -> 正文 C）

| 指标（正式两次） | 基线 run1 / run2 | 候选 run1 / run2 |
|---|---:|---:|
| 结果 | completed，仅正文 A（58 字） | completed，同一逻辑回答三段 160 字（58 + 47 + 51 + 3 处段间空行） |
| 工具真实执行（tool_records） | 0（声明后的普通工具被旧版跳过） | 2：memory_search success -> fs_read success，顺序与 seq 一致 |
| provider 模型调用（含初始化辅助） | 3（主流程停在首轮 A） | 5（2 个初始化本地辅助 + 3 次主流程调用 A / B / C，无额外兜底） |
| 正文重复生成 | 无（只有 A） | 无（A / B / C 各 1 段） |
| 各段首次可见（相对发送） | 仅 A：约 2.1 s（整轮完成后） | A 约 0.95 s、B 约 2.3 s、C 约 3.4 s（各自生成中可见） |
| 最终正式消息数量 | 1（A 58 字） | 1（合并 160 字，段标识 / 顺序保存） |
| 完整执行耗时 | 10.7–11.6 s | 12.0–12.9 s（工作量不同，不作百分比比较） |
| 上下文一致性 | 只保存 A，继续正文与工具结果丢弃 | DB 一条 assistant text 160 字含三段；工具结果真实回填，下轮历史一条合并正式回答 |

- 基线 P3 是功能行为差异（旧版拒绝声明后工具，任务未完成）；候选多出的 2 次调用是继续任务所需的真实后续调用，不是额外确认或重写；工具未重复执行。

## 5. 定向回归与旧测试契约变化

实际执行（均串行、并行度 1，未跑全量 pytest / Vitest / E2E / CI / 打包）：
- 后端 Phase 3C 新测试 5 文件：test_p3c_incremental_sse.py（27）、test_p3c_segment_persistence.py（11）、test_p3c_topic_switch_delivered.py（10）、test_p3c_ask_user_after_delivery.py（7）、Lead test_p3c_lead_integration.py（4，含参数化）；共 59 项通过。
- 后端受影响旧测试（定向文件）：test_streaming_deltas.py、test_streaming_contract_verify.py、test_ask_user_loop.py、test_acc_b_stream_end.py、test_acc_f_06_incomplete_stream.py、test_acc_f_07_stream_redaction.py、test_acc_b_redact_stream.py、test_topic_application_flow.py、test_ask_user_delivery.py、test_ask_user_integration_gate.py、test_ask_user_resume.py、test_r17_d_answer_identity.py、test_r18_b_answer_recovery.py、test_turn_lifecycle_protocol.py、test_turn_identity_events.py、test_turn_cancel_semantics.py、test_acc_f_05_turn_ownership.py、test_stage_protocol.py、test_p1r_b_phase_gate.py、test_p1r_f_phase_order.py、迁移 test_phase2_history_index_migration.py + test_migration_memory_index_fragment.py 等。最终代表批次 15 文件 107 项通过（前序各批均全绿）；修复过 1 个实现回归（_apply_topic_rebuilds 非续作分支丢失，已恢复）。
- 前端 Phase 3C 新测试 3 文件 p3c_assistant_merge.test.ts（25）、p3c_events_protocol.test.ts、p3c_markdown_schedule.test.ts 共 48 项通过；旧定向 11 文件（AnswerContainerStreaming、MarkdownStreaming、MarkdownContent、answerStreaming、assistantPromotion、streamingDeltas.verify、eventBufferOverflow 等）104 项通过；vue-tsc --noEmit 退出码 0。

直接冲突旧测试契约：
1. backend/tests/test_streaming_deltas.py::test_late_tool_call_after_declaration_is_not_executed_and_warns -> 改名 test_declared_answer_then_tool_executes_and_continues_same_answer：旧预期声明后工具一律不执行 + answer_declared_with_tool_calls 警告；新预期声明后合法注册普通工具经原管线执行、无迟到警告、工具结果后同一逻辑回答追加第二段（新 delta_id，answers 一条 / segments 两条）。保留安全：仅注册工具可执行，权限 / 审批 / 异常 / 预算仍生效，不执行未注册或未提供的工具。
2. backend/tests/test_streaming_deltas.py::test_text_compat_declared_answer_ignores_late_tool_blocks：旧预期工具执行一次后声明的工具被跳过；新预期声明后的合法 echo 真实执行（第二次 TOOL_START）、新增模型调用得到补充正文并保存在同一逻辑回答（2 段，均 declared_answer）；text 兼容档 JSON 协议块不显示为正文。保留安全：协议块绝不进正文，角色只按声明。
3. backend/tests/test_streaming_deltas.py::test_cancel_mid_stream_keeps_confirmed_answer_text：旧取消后 final_content=None；新已交付正文保留并 cancelled=True / final_delivery_status=stopped / 末段 stopped；仍不把取消记为完成，TURN_END cancelled。
4. backend/tests/test_streaming_deltas.py::test_undeclared_text_is_held_until_the_call_ends 与 backend/tests/test_stage_protocol.py::test_streamed_interim_text_shares_the_stage_of_its_narrative：旧精确事件 / 旧 DECISION_OPEN 整段缓冲 streaming=false 一次交付；新协议载荷追加 v2 字段（旧字段与内容不变），初始话题合法声明提前流式 streaming=true 增量 + streaming=false 收尾，属同一 delta_id 同一段（不是两段 / 重复）。保留安全：未声明正文仍整段缓冲后一次性交付；interim 工具轮过程说明只在阶段就位后一次性 streaming=false 进过程区、不进回答区、不冒充流式。
5. test_turn_lifecycle_protocol.py::test_cancel_stops_the_turn_and_does_not_persist_final：ctx.result / wait 的取消形状仍严格为 {ok:false, reason:cancelled}，最终没有放宽它（改用 ctx.delivered_turn_result 旁路），该测试无需改，已通过。
6. 迁移测试 test_phase2_history_index_migration.py / test_migration_memory_index_fragment.py：v92 / v90 回滚辅助额外删新 answer_segments 表，快照对照忽略新增空暂存表，新增对象列为预期缺失 / 新增；messages 索引增量仍只认目标索引（新两索引属于新表）。原因：迁移只追加 95/96。
7. 未删任何测试；未跳过失败用例；旧测试放宽仅在直接冲突处并保留上述安全约束。

## 5a. 2026-12-28 收尾修正（R1–R5，不改原性能数据）

- **R1 流式期间实际暂存**：根因 `_emit_assistant` 只登记 / 更新已正式交付段，没有进入暂存 dirty；原非强制暂存只在调用收口触发，持续生成时没有到点唤醒。修正：正式段内容真实变化后标 dirty 并尝试普通暂存；先检查约 1.2 秒节流再序列化完整回答 / 查询 / 写入。只保留一个可取消的异步延迟任务，节流窗口内仅标脏不写库；到点后内容仍变化才保存，失败记日志 / `_stage_failures` / `_last_stage_error` 并保留 dirty 供后续强制或节流补存，绝不重放模型或工具。工具前 / 提问前 / 换题 / 停止 / 异常 / 正常结束仍强制暂存且绕过节流；串行锁与取消 / 清理阻止迟到任务覆盖已完成或已保存回答。已交付正式正文在进程异常退出时最多丢失最后未落盘的少量增长（恢复粒度受 1.2 秒节流与单次写入影响，不承诺逐字零丢失）。
- **R1 实际恢复入口**：原 `read_answer_segments` 只被测试调用；真实恢复只读 `topic_answer_runs.staged_answer`，部分交付仅存在 `answer_segments` 时恢复清单不可见。修正：收件箱 / 详情 / 既有 `retry-answer` 纳入未收口且未落正式消息的已交付暂存段（稳定合成项 ID `answer_seg:<answer_key>`）；显式触发后才走既有执行权领取与同一保存事务补存一条正式消息，绝不自动续生成 / 调模型 / 重跑工具。普通完成、流式中、封存 / paused 等没有完整终止事实的暂存统一补存为 `interrupted`，明确 stopped / failed 保留原状态；paused 保留业务状态且段生命周期仍 sealed。存在同答案真实恢复记录或已保存正式消息时不重复创建、不改写既有正文 / raw、不重复写记忆；活跃 / 排队轮次不会被恢复清单接管。
- **R2 工具信号先到的正文冻结**：根因 `note_tool_call` 只在已识别正式回答或已授权时才冻结，先到的工具信号随后可被声明碎片补全绕过授权。修正：每条流维护本次调用的工具信号状态；信号之后首次逐段授权与门内缓冲放行均拒绝，无授权工具轮保持过程区 / 原生进度说明，不从完整 `completion.message` 重新提升为正式回答或在收尾打开 ANSWERABLE。已有合法交付正文（包括此前已交付的 old topic 段）保持不变，工具后残留文字不混入；下一次模型调用重置资格可正常回答。普通无工具声明回答仍提前流式；不增加模型纠错 / 重写请求，工具执行次数不变。
- **R3 保存后的分段元数据 / 状态**：根因保存成功收口把 `content` 与 `segments_json` 都清空，`read_answer_segments` 因而回退单段 legacy complete。修正：正式消息仍只有一条、`content` 只存一份合并正文，保存事务同时在 `messages.raw['answer_segments']` 保留紧凑元数据（identity / sequence / 精确字符范围 / status / topic / delivery_epoch / tool_call_ids；不含段落正文、工具参数或结果），`answer_segments` 行 answered 只保留元数据并清正文；不新增迁移 / 不改历史迁移。`read_answer_segments` 优先读正式消息元数据并按实际保存正文的 Python str 半开区间切片（中文 / Emoji / Markdown / 连续换行不拆正文），旧消息无元数据仍单段 legacy。业务交付状态 complete / stopped / failed / interrupted / paused 与暂存行状态 answered 分离；保存 / 重读 / 恢复幂等，下一次模型历史仍是同一条合并正文，不重复写长期记忆。
- **R4 缺失正式段恢复**：根因 `applyFinalAnswers` 找不到实时段直接跳过。修正：以轮到 `TURN_END.answers` 的逐段权威事实校准，缺失且身份合法的段按逻辑回答 / sequence 位置补建（缺首段、中段、末段、全缺），保留当前轮用户消息与工具记录相对顺序，不拿合并 final_content / 正文答案覆盖独立段，不把过程说明当正式段，不跨轮 / 错话题写入；重复 TURN_END 幂等，核对结论 / 系统注记只挂最后一个有效逻辑回答的最后一段；断档 / 重复 / 迟到 / 旧协议保持原处理。
- **R5 话题 / 交付代次校验**：根因前端逐段放行只看 `delivery_authorized` + 协议 v2 + 段 ID。修正：统一 `resolveFormalSegmentDelivery` 按当前 active turn、protocol / segment / answer / topic / delivery_epoch、当前阶段与已有段身份判定 deliver / calibrate / defer / reject；服务端 `_authorize_segment_delivery` 同样只允许当前 DECISION_OPEN 的首次合法授权且受本次工具信号约束。decision_open 合法提前交付与合法新话题续作保留；awaiting_confirmation / executing / context_preparing / recoverable_failure 中旧授权不能新建 / 追加，已交付原段保留但仅接受既有原段收尾校准。批准换题后新 answer / epoch 生效，旧代次迟到事件不能进入新话题、不能回退代次或从旧段重造；拒绝后不永久阻塞后续合法段；旧协议不受影响。未改前端视觉 / 布局 / 样式 / 动画 / 交互。

### 收尾定向回归（2026-12-28，串行单 Worker / 单进程，测试进程组最多 1 组）

以下均为本轮定向，不是全量、CI、打包、版本发布，也不重测 P1–P3 性能：
- 后端新增 R1/R2：`test_p3c_stream_closeout.py` **9 passed**（真实 AgentLoop / FakeStreamAdapter / 临时库；周期增长与实际延迟任务、节流单飞、失败可追踪 / 后续强制补存、工具先到 / 声明碎片 / 已交付正文冻结、普通无工具提前流式、模型调用数与工具执行次数、异常 / 暂停终止状态）。
- 后端新增 R3 / 恢复：`test_p3c_answer_metadata_closeout.py` **15 passed**（两 / 三段保存重读、精确区间与中文 Emoji Markdown 连续换行、不重复正文 / 业务状态、answered 元数据、单消息单记忆、旧消息兼容、真实收件箱 + retry-answer 恢复暂存为非完成且不调模型、幂等）。
- 后端既有 3C 定向：`test_p3c_segment_persistence.py`、`test_p3c_topic_switch_delivered.py`、`test_p3c_ask_user_after_delivery.py`、`test_p3c_lead_integration.py`、`test_p3c_incremental_sse.py` **59 passed**；直接受流式 / 阶段 / 脱敏影响旧套件 `test_streaming_deltas.py`、`test_streaming_contract_verify.py`、`test_stage_protocol.py`、`test_acc_f_07_stream_redaction.py`、`test_acc_b_redact_stream.py` **137 passed**。
- 前端新增 R4/R5：`p3c_delivery_scope.test.ts` **10 passed**（真实 Pinia Store + `events.route`；缺段组合 / 幂等 / 顺序 / 范围隔离，提前交付 / 批准续作 / 旧代次拒绝 / 停顿期旧授权 / 拒绝后继续 / 旧协议）；既有 `p3c_assistant_merge.test.ts`、`p3c_events_protocol.test.ts` 共 **29 passed**，以上前端 3 文件合计 **39 passed**。
- 未运行全量 pytest / Vitest / E2E / 性能实测 / CI / 构建 / 打包；未改视觉、版本号、依赖、CI、历史迁移或其它分支。以上为定向回归结论，不外推为全量兼容证明。
- 收尾独立复核（Agent D，只读，复用上述 Lead 测试结果未重跑）：APPROVE，无阻断或重要 R1–R5 问题；确认 R1 定时暂存在真实 loop 路径接通 / 强制与清理 / 旧 answered 行不回退、R2 工具信号阻塞迟到授权的流与收尾路径且保留合法提前流式与正文、R3 单消息单合并正文 + 无正文紧凑元数据 / 非完成状态 / 显式无模型恢复、R4 缺失段恢复保序幂等与范围隔离、R5 统一范围和旧协议兼容，未新增额外模型、重复工具执行或重复记忆。非阻断观察：全缺段恢复依靠 segment.tool_call_ids 保持与工具卡交错的精确位置；后端已填经实际执行的工具关联，新增全缺前端用例只直接覆盖工具卡保留，不单独断言全缺时的工具卡交错位置。

## 6. 独立审查结论
- Agent D 只读审查（不写生产代码）：P0 逐段授权错用全局 _open_answerable()，使后续 switch_topic 被当迟到工具跳过。Lead 修复：逐段 _released_segments + delivery_authorized，前端只放行这一段，整轮仍 decision_open。新增 test_p3c_lead_integration.py 用真实 TopicApplicationBridge 验证批准 / 拒绝：批准 → 审批 bridge、旧回答留旧话题、目标话题新 epoch 逻辑回答、重装配只有目标 system + 原请求；拒绝 → 同 answer 新段追加；均无全局 ANSWERABLE 提前打开。
- P1 异常 / 中断后已交付段丢失：Lead 修复为 run() 捕获非 CancelledError 异常、挂 _qio_delivered_result（原异常原样上抛），orchestrator 失败分支通过既有恢复链路保存已交付答案并把 failed 事实写 ctx.delivered_turn_result 供 TURN_END；Lead 异常场景测试验证 failed 状态 / 内容保留。
- P1 已交付段后仍触发 fallback 额外模型调用：Lead 修复 _maybe_fallback 在已交付段存在时直接返回 None；test_no_fallback_model_call_after_any_delivered_segment 覆盖。
- 其余确认无阻断：每连接编码基于实际发出内容、重连 / RESYNC 复位、final 总快照；前端逐段校准不覆盖合并正文；Markdown 最新原文与最终同步 flush；续作保存 key / 顺序 / 不重复记忆；无无关视觉改动。只做这一轮独立审查，无第二轮重复验收。

## 7. 已知限制与未验证项
- 进程硬崩溃可丢失最近一次未完成暂存的少量文字（约 ≤1.2 s）；已交付段由上次强制 / 轻量暂存 + 既有恢复记录补存，最终正式消息始终保存完整正文。
- 实时流式正文经过现有脱敏与尾部 holdback 后发布；若后续校准使前缀不再成立，编码器回退完整 snapshot，前端权威替换。敏感内容不会先显示后撤销。
- 未测真实远程模型 / 厂商 SSE；只本地假 provider + 真实后端 / Vite / 无头 Edge CDP。未测量 Windows 安装包 / WebView2 / Tauri 桌面 / 移动端。P2 浏览器内解析耗时跨运行波动较大（568 / 245ms），只作参考。
- 迁移 95/96 需适配旧形状快照断言；未跑全量兼容审计。未运行全量 pytest / Vitest / E2E / CI，未打包、未发布、未改版本号、未合 main、未创建 PR；未进入视觉改造或第四阶段 B。

## 8. 提交与清理
- 最终完整 SHA、远端分支、Actions 核对见最终回复（推送后 git log / git ls-remote）；只 perf/qio-038-phase3c 分支普通推送，PR / main 未触碰，工作树最终干净。
- 后台 uvicorn / Vite / Edge / fake provider 在每个场景结束均已关闭；临时隔离数据留在仓库外，证据目录 / 临时基线 worktree 不提交。


## 9. 2026-12-28 最终优化（R5 收尾补充）

后续独立精简轮（分支 `perf/qio-038-final-optimization`）在不改变上述 3C 协议和 P1–P3 历史口径的前提下，补齐 R5-1/R5-2 并做生产代码精简。R5-1：无阶段事件流中，已建立当前 scope 后旧话题/旧代次孤立正文不再新建正式段，既有旧段仍可原位收尾，正常同 scope 合法分段与旧协议流式保持不变；R5-2：旧话题校准复用 `pushAssistant` 的 seq 接受规则，低序号迟到快照不得覆盖较新正文，同/更高序号最终校准仍可更新，`TURN_END.answers` 权威校准不变。另清理前端无读取的正式交付缓存状态、后端无调用辅助/只写不读状态，并将暂存节流判断移到完整快照构造之前；板面仅删除空判断和无消费索引/状态。全部为定向回归与等价性审查，未重新运行历史性能实验，未改本文原有数据。完整收尾记录见 [final-optimization.md](final-optimization.md)。
