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
