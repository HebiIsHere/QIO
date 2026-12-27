# Phase 3C shared contract (Lead-frozen, 2026-12-27)

Worktree: D:/qio-dev/worktrees/qio-p3c (branch perf/qio-038-phase3c, base fb9295be8d6d2ad6eb91e9d274ebb29e3a1855ad).
All agents edit ONLY their owned files. Do NOT run tests/builds/browsers/servers: Lead runs all of them.
Principle: a formal answer means the text in this segment may be delivered to the user NOW; end of turn means the model asks no more tools.

## 1. Identities
- turn_id: existing.
- answer_id: logical answer across one continuous interaction. Primary = `ans_<short_turn_id(turn_id)>` (short_turn_id from core/turn.py). After an accepted topic switch / ask_user continuation a NEW answer identity is issued: `ans_<short>_e<delivery_epoch>` (epoch starts at 1 for primary).
- delivery_epoch: int, starts 1; +1 whenever the active logical answer identity changes (approved topic switch creating continuation; ask_user pause ends the turn so resume is another turn).
- segment_id == delta_id == `dl_<short>_<model_seq>`: one model call yields at most one formal segment; stable forever. sequence: 1-based within the answer.
- topic_id: topic the active answer belongs to. Loop gets it from constructor kw `topic_id` (or setter); orchestrator passes ctx.bound_topic/current topic. On approved switch continuation it becomes target_topic_id.
- tool_call_ids: ids of tools executed in the assistant message that produced the segment (may be appended after the segment is sealed).

## 2. Pure helpers (Lead owns backend/src/agent/core/answer_segments.py)
`AnswerSegment` dataclass: segment_id, answer_id, sequence, topic_id, delta_id, content, status, delivery_epoch, tool_call_ids; `.as_dict()`.
status values: streaming | sealed | complete | stopped | interrupted | failed.
`join_answer_segments(parts)` joins non-empty segment texts with exactly one blank line between segments, never altering text inside a segment (a segment already ending in newlines is separated by enough newlines to leave one empty line). Single part returned verbatim.

## 3. TurnResult (A adds fields, defaults keep old callers working)
- `segments: list[dict]` flattened delivered segments (as_dict).
- `answers: list[dict]` one entry per logical answer in creation order: {answer_id, topic_id, delivery_epoch, status, content(=join_answer_segments of its segments), segments:[dict,...]}.
- `final_answer_id`: last delivered segment_id (same as previous last formal delta_id for single-segment turns).
- `final_content`: joined content of ALL delivered segments of ALL answers? NO: for single answer = join of its segments (exactly old value for one segment). For topic-switch continuations final_content = content of the LAST logical answer (active topic); earlier answers are saved from `answers`. Orchestrator/frontend always use `answers` when present.
- `final_delivery_status`: complete|stopped|interrupted|failed|paused.
- existing fields paused_for_questions / question_group_id / delivery_body_suppressed / formal_answer keep their meaning; formal_answer True when any segment delivered OR normal answer, False for zero-answer blocked cases.

## 4. ASSISTANT event payload (protocol_version 2 additions, produced by loop, converted per connection by bus)
Existing keys stay: content (authoritative cumulative text of this segment/delta), interim, streaming, delta_id, seq, stage_id, call_ids, role_evidence. `turn_id` added by _emit.
New keys on every ASSISTANT payload from loop:
  protocol_version: 2, segment_id: str|None (= delta_id for formal interim=false), segment_seq: int (0 for interim), answer_id: str|None, topic_id: str|None, delivery_epoch: int, mode: "snapshot", append: "" (loop NEVER emits append; bus connection encoder does).
Bus/connection encoder (C) may emit mode="append", append="<new text>", base_seq=<seq of previously sent cumulative state>, seq=<new event seq>, content omitted-or-authoritative-full ONLY when: subscriber opted in (query `assistant_stream=v2`), event is interim=false, previous sent state for same (turn_id, delta_id, answer_id, topic_id, delivery_epoch) exists, previous sent text is a STRICT prefix of new authoritative text, streaming is not turning false, same role/identity. Otherwise emit mode="snapshot" with full content. Final events (streaming=false) and role changes ALWAYS snapshot. Interim events stay legacy snapshots (no append). Old clients/subscribers without opt-in receive unchanged legacy payloads (no mode/append conversion; additive identity keys from loop are harmless).
Encoder state per connection is bounded and reset on RESYNC/overflow; reconnect = new connection = first event snapshot.

## 5. Frontend merge rules (C)
- snapshot: replace cumulative content (existing seq dedup rules; a snapshot at final streaming=false always applies even if seq lower? keep monotonic: seq is per-delta monotonic; allow final snapshot when seq >= current).
- append: apply only if matches same message identity (deltaId/answer_id/topic_id/delivery_epoch when present), event.base_seq === message.assistantSeq, not interim; then append event.append and set assistantSeq=seq. Duplicate (seq <= current) ignored. base_seq mismatch or identity mismatch: do NOT concatenate; mark gap (`assistantStreamGap=true` on the message/store), keep last correct content, never mark it complete; a later snapshot (segment final always snapshot) replaces content and clears gap.
- Legacy cumulative events (no mode/protocol_version) keep old behaviour.
- TURN_END: when `answers` present → per-segment final calibration: find message by assistantDeltaId===segment_id (within turn), set content=segment.content, status; apply verification/annotation only on the last active answer; NEVER overwrite a streaming segment message with the full merged final_content. When `answers` absent → old behaviour unchanged.

## 6. Backend answer_store (B owns backend/src/agent/services/answer_segments.py; A only calls it)
`AgentLoop(..., answer_store=None, topic_id=None, answer_id=None)`; orchestrator constructs `AnswerSegmentStore(app, ctx)` and passes it.
store methods (all async, idempotent):
- `stage(*, turn_id, user_message_id, answers: list[dict], status: str) -> None` : light-throttled is the LOOP's job (>=1.2s between non-forced stages, only when content changed; forced at seal/tool/ask/switch/stop/end). Store persists a compact snapshot per logical answer (one row/record per answer_key; NO full history rewrite; failure must not crash the loop: store logs+records recoverable fact and returns False instead of raising to loop). DB write must be bounded/cheap.
- `seal(*, answers: list[dict], status: str)` alias of forced stage.
Final saving is done by orchestrator via existing save_normal_answer per logical answer with its own answer_key: primary -> answer_key_for(turn_id, user_message_id=...) (unchanged); continuation -> answer_key_for(turn_id, operation_id=answer_id) (distinct, stable). messages.answer_key unique index untouched.

## 7. Topic switch after delivered body (case B) (B)
In turn_orchestrator.rebind_turn_to_topic(ctx, topic_id) (called by bridge after user APPROVED): if the loop reports delivered formal body for the current answer (e.g. `getattr(ctx.loop, 'has_live_delivery', lambda: False)()` or store inspection) → DO NOT move ctx.user_message_id, DO NOT rebind binding to target for the old answer, DO NOT copy old history. Instead: seal old answer (loop does via store), create continuation epoch/answer_id in target topic, keep binding on target topic with a continuation marker, set `ctx.topic_application_continuation = {from_topic, answer_id, epoch, target_topic}`; loop on next `_apply_topic_rebuilds` success rebuilds model messages as [system(new topic), user(original request text)] (plus a short system note that the previous answer was delivered in the old topic and this is its linked continuation), drops old-topic conversation/tool messages/attachment material, switches active answer_id/topic/epoch. On refusal: nothing rebinds; loop continues in original topic appending to the SAME answer (new segment, same answer_id/topic/epoch). Context rebuild failure → existing RECOVERABLE_FAILURE, no formal answer from old context.
Question pause (ask_user) after delivered A: keep A; `_run_ask_user_batch` drops only the current call body; async paused TurnResult carries answers with A; orchestrator saves delivered answers even when paused_for_questions (skip only when no segments). Resume flow unchanged (question_resume next turn is a new linked answer).

## 8. Ownership
Lead: prompts.py, core/answer_segments.py, docs, integration, all test runs, commit/push.
A: core/loop.py, adapters/* (only if required for reliable stream ordering). Tests: tests/test_p3c_segmented_answers.py.
B: services/answer_segments.py (new), services/turn_orchestrator.py, services/topic_application.py, services/topic_recovery.py, services/context.py, memory/ingest.py, storage migration additions if any. Tests: tests/test_p3c_segment_persistence.py, tests/test_p3c_topic_switch_delivered.py, tests/test_p3c_ask_user_after_delivery.py.
C: backend api/bus.py, api/server.py (/api/events only), api/events.py comments; frontend services/events.ts, stores/events.ts, stores/session.ts, components/MarkdownContent.vue, components/MessageItem.vue. Tests: backend/tests/test_p3c_incremental_sse.py, frontend/src/__tests__/p3c_*.test.ts.

## 9. Behaviour changes allowed for old tests (documented in final report)
- declared answer no longer ends loop; tool calls after declaration are executed normally (ordinary tools) / bridge flow (topic tools); ask_user batch rules unchanged.
- DECISION_OPEN normal initial-topic declared answer now streams/publishes early; protection is per-delivery (epoch/answer/topic) not global flag; never set `_gate_active=False` globally, never make whole turn ANSWERABLE to bypass.
- gates still fully buffer: `_delivery_plan` plan mode; blocked preconditions (zero formal text).
- undeclared text unchanged (one-shot fallback), interim unchanged.
NOTE: this file is an internal engineering contract; Lead will condense for docs/performance/phase3c.md.

## 10. 2026-12-28 收尾冻结补充（R1–R5，仅修正 / 不重置原契约）

- 独立只读复核（Agent D，2026-12-28，使用 Lead 已得的定向回归证据、不重跑）：APPROVE；无阻断 / 重要 R1–R5 发现，确认无额外模型请求、重复工具执行或重复记忆，范围未改视觉 / 依赖 / CI / 性能。

- R1：普通正式流式内容变化只在已经合法正式发布（interim=false 且已登记正式段）并真正变化时进入 dirty。普通暂存约 1.2s 节流，窗口内不序列化全文 / 不查询 / 不写库；到点保存由每轮最多一个可取消的延迟任务补齐，结束 / 取消 / 异常清理。强制暂存绕过节流，继续保留工具前 / 暂停提问 / 话题切换 / 停止 / 异常 / 正常结束。失败保留 dirty 与可观察错误供后续补存，不触发模型 / 工具重试。以进程异常中断验证时，暂存只会包含已合法交付、已脱敏并正式发布过的段正文，不保证未发布 buffer / 工具参数 / 过程说明。
- R1-R3 恢复：已交付暂存未保存时通过既有恢复收件箱 / 详情及 `POST /api/recovery/records/{id}/retry-answer` 显式触发；合成项 ID `answer_seg:<answer_key>`，只列未 answered、已有交付正文且无正式消息 / 无现行真实恢复记录的项（排除可知的活跃 / 排队轮次）。不自动启动、不调模型、不重跑工具；以一次正常保存事务补存至多一条正式消息并保留分段元数据；普通未完成 / 无完整终止事实的暂存恢复为 interrupted（明确 stopped / failed 保留，paused 保留业务状态 + sealed 段生命周期），不冒充 complete。重试幂等，既有正式行不可改写。
- R2：`_AssistantStream._tool_signal_seen` 是本次模型调用 / 流的真实工具信号证据（不是由完整文本猜测）。信号先到时禁止首次逐段授权，声明碎片 → 工具 → 剩余声明不取得迟到授权；已有正式段保留且范围冻结，工具后文字不混入；无授权 / 工具轮不从完整 completion 重新提升为正式回答或收尾打开 ANSWERABLE。下一次模型调用资格重置；普通无工具声明回答继续提前流式；不新增纠错 / 重写模型请求，不改变工具真实执行次数。
- R3：正式消息保持一条 / 一份合并正文（answer_key 唯一）。保存事务在 `messages.raw['answer_segments']` 附紧凑分段元数据：`protocol_version:2`、`answer_id`、`topic_id`、`delivery_epoch`、`delivery_status`、`segments:[{segment_id,delta_id,answer_id,sequence,topic_id,status,delivery_epoch,tool_call_ids,start_offset,end_offset}]`；不含各段完整正文、工具参数或详细结果、额外模型上下文。`start_offset/end_offset` 为最终实际保存合并内容上的 Python str 半开字符区间；读取按精确切片还原，不按换行猜分界。`answer_segments` 保存收口仍置行状态 answered 并清暂存正文，只留等价无正文元数据；answered 是暂存行生命周期，不是业务交付 complete。业务交付 `complete | stopped | failed | interrupted | paused`（paused 段生命周期可仍 sealed）独立保存，非 complete 不被回写为 complete。旧消息无元数据继续单段 legacy；重复保存 / 恢复幂等，不重复正式消息 / 长期记忆，下一轮历史仍读合并单条。
- R4：前端 `TURN_END.answers` 是逐段权威；`applyFinalAnswers` 对合法身份缺失段按该轮已有正式段 / sequence 与自身工具归属逻辑位置补建正式段（首 / 中 / 末 / 全缺），不改写无关用户消息 / 工具卡顺序；不拿 answer.content / final_content 覆盖独立段，不提升过程说明，不跨轮 / 错话题恢复；重复校准幂等、清 streaming / gap，核对 / 注记只附最后有效逻辑回答的最后一段。
- R5：v2 正式段交付范围统一校验 turn_id / active turn、protocol_version=2、正式授权、segment_id / answer_id / topic_id / delivery_epoch、当前话题阶段与已有段身份。正常 decision_open 获服务端逐段授权可提前交付；awaiting_confirmation / executing / context_preparing / recoverable_failure 拒绝旧授权新建或追加新正文，已交付原段保留；批准续作使用新 answer / epoch / topic，旧代次迟到不能进入新话题 / 回退代次；拒绝续作保持原身份并允许后续合法段；既有原段（含旧话题）仍可收尾校准，但不在新话题重造旧段；旧协议兼容不变；不新增 UI、不调整视觉设计。
