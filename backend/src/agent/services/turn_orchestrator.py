"""TurnOrchestrator: the readable single-turn pipeline.

    begin          → adapter + anchor + trace begin
    build_context  → topic prediction/classify + memory append + injection
    execute_loop   → AgentLoop (planning/tool/observing)
    persist        → move message on topic switch + assistant message
    post_turn      → fragment close / consolidation
    finish         → trace finish + result

It composes the process-level services held by AppContext (facade); it owns
only per-turn flow, so AppContext stops being a pile of domain details.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from agent import prompts
from agent.api.events import EventType, make_event
from agent.services.navigation import (
    clear_tool_navigation,
    set_tool_nav_turn,
    take_tool_navigation,
)
from agent.services.predict import TopicPrediction
from agent.services.topic_recovery import (
    ACTION_RETRY_ANSWER,
    RECOVERY_KIND,
    TopicContextPrepareError,
    _answer_fragment_id,
    answer_key_for,
    find_pending_by_answer_key,
    save_normal_answer,
)
from agent.services.answer_persistence import (
    answer_content,
    delivered_answers,
    save_plan_for_answers,
)

if TYPE_CHECKING:  # pragma: no cover - 仅类型标注
    from agent.adapters.base import ChatMessage

# 边界策略的运行模式（阶段 4）：
# off     不评估；
# shadow  只记录建议（默认先观察，不实际切分）；
# enabled 确定性规则实际生效。
BOUNDARY_MODE_KEY = "fragment.boundary_mode"
DEFAULT_BOUNDARY_MODE = "shadow"


# ---------------------------------------------------------------------------
# R17-A：轮次受理依据链（契约 §2.1）
# ---------------------------------------------------------------------------
# 规则：轮次开始/结束的任何内部位置写入都必须以**本回合自己的依据版本**做 CAS
# （position_basis_version = 受理时冻结的 submit_basis_position_version），绝不
# 临时读 current_position_version() —— 后者会把用户后来的真实导航「洗白」成旧轮次
# 的合法前提，旧排队轮次于是覆盖用户的新导航（P1-1）。
#
# 链的推进只认**本回合自己命令结果自带的版本**（CommandResult / NavigationResult）：
# 成功才推进、重放不推进、被 rejected/superseded 时只记事实（position_basis_superseded
# + trace）。basis=None 的旧调用方保持旧行为（链为 None → 每次都读当前版本）。


def _basis_chain(ctx) -> int | None:
    """本轮内部位置写的 CAS 依据版本；None = 旧调用方（basis=None，保持旧行为）。"""
    value = getattr(ctx, "position_basis_version", None)
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _current_position_version(app) -> int:
    """旧调用方（无受理依据）的旧行为入口：当场读取权威版本。"""
    return int(app.position_state.current_position_version())


def _trace_event(ctx, key: str, detail: str) -> None:
    """Trace 是旁路：写不进去不能影响轮次。"""
    tracer = getattr(ctx, "trace", None)
    if tracer is None:
        return
    try:
        tracer.write(key, detail)
    except Exception:  # noqa: BLE001 - trace 失败不得改变业务事实
        return


def _set_basis_chain(ctx, result) -> None:
    """本回合自己的命令成功后，只依据**该命令结果自带**的版本推进依据链。"""
    try:
        position_version = int(result.position_version)
    except (AttributeError, TypeError, ValueError):
        return
    ctx.position_basis_version = position_version
    try:
        nav_version = int(result.nav_version)
    except (AttributeError, TypeError, ValueError):
        nav_version = None
    if nav_version is not None:
        ctx.position_basis_nav_version = nav_version


def _accept_basis_command(ctx, action: str, result) -> bool:
    """登记一次位置命令结果；返回命令是否被接受（被拒/冲突 → False）。

    * 成功（applied / 非重放的导航结果）：用命令结果自带版本推进链；
    * 重放：没有新的因果变化，链不动（保守：后续仍走 CAS）；
    * rejected/superseded/conflict：只置 position_basis_superseded 并 trace，
      绝不改读当前位置重试。
    """
    status = str(getattr(result, "status", "") or "")
    if status in ("rejected", "superseded", "conflict"):
        ctx.position_basis_superseded = True
        _trace_event(
            ctx,
            f"{action}_superseded",
            "status=%s code=%s" % (status, getattr(result, "code", None)),
        )
        return False
    if bool(getattr(result, "replay", False)):
        _trace_event(
            ctx,
            f"{action}_replay",
            "command_id=%s" % (getattr(result, "command_id", None),),
        )
        return True
    _set_basis_chain(ctx, result)
    return True


def _note_basis_divergence(ctx, app) -> bool:
    """只读比较依据链与权威位置；不一致时记录「旧轮依据已失效」事实。

    只用于**已经决定跳过**的分支（例如当前位置话题已经不同 / 有待接续选择）：
    记录事实便于审计与后续断言，绝不据此回填依据或重试写入。
    """
    chain = _basis_chain(ctx)
    if chain is None:
        return False
    try:
        current = _current_position_version(app)
    except Exception:  # noqa: BLE001 - 读不到就不猜
        return False
    if int(current) == int(chain):
        return False
    ctx.position_basis_superseded = True
    _trace_event(
        ctx, "position_basis_superseded", "chain=%s current=%s" % (chain, current)
    )
    return True


def media_facts_note(entries: list[dict]) -> str:
    """本轮媒体材料**实际读到什么**的文本渲染（旧路径兼容，契约 §4.4）。

    主对话已经改用结构化上下文块 ContextBlock("media", {"entries": [...]})；
    正文唯一来源是 prompts.render_media_facts。这个函数保留给旧调用与既有测试。
    """
    return prompts.render_media_facts(entries)


def _block_key(block) -> str:
    if isinstance(block, dict):
        return str(block.get("key") or "")
    return str(getattr(block, "key", "") or "")


def _block_data(block):
    if isinstance(block, dict):
        return block.get("data")
    return getattr(block, "data", None)


def _knowledge_snapshot_from_plan(plan) -> list[dict]:
    """旧 InjectionPlan（或 B 提供的等价 plan）里的知识快照。"""
    snapshot = []
    for item in getattr(plan, "knowledge", None) or []:
        text = getattr(item, "text", "") or ""
        snapshot.append(
            {
                "item_id": item.item_id,
                "content": (text.split("] ", 1)[-1] if "] " in text else text),
            }
        )
    return snapshot


def _knowledge_snapshot_from_blocks(blocks) -> list[dict]:
    """B 只返回 blocks 时，从 key=="knowledge" 块派生知识快照。

    兼容工具（correct_knowledge）需要本轮实际注入的知识 id 与内容；
    data["entries"] 的条目字段由 B 约定（id / content，text 为等价兜底）。
    """
    for block in blocks or []:
        if _block_key(block) != "knowledge":
            continue
        data = _block_data(block)
        entries = data.get("entries") if isinstance(data, dict) else None
        snapshot: list[dict] = []
        for entry in entries or []:
            if not isinstance(entry, dict):
                continue
            item_id = entry.get("id") or entry.get("item_id")
            content = entry.get("content")
            if content is None:
                content = entry.get("text") or ""
            if item_id is None and not content:
                continue
            snapshot.append({"item_id": item_id, "content": str(content)})
        return snapshot
    return []


def _context_limits(blocks) -> dict:
    """从结构化上下文里取 limits 块（预算 / 截断事实）；没有就返回空 dict。"""
    for block in blocks or []:
        if _block_key(block) != "limits":
            continue
        data = _block_data(block)
        if isinstance(data, dict):
            return dict(data)
    return {}


def _injection_items_from_blocks(blocks) -> list[dict]:
    """从结构化上下文块派生 trace 注入项（Phase 1：B 不返回 InjectionPlan）。

    * surface = 块 key（current_topic / short_term / knowledge / entity / ...）；
    * item_id = 条目自己的真实 id（id / fragment_id / message_id / topic_id），没有时退回块 key；
    * tokens 用条目 JSON 的 token 估算，score 取条目自带分数（没有就 0），preview 取可读正文。
    这些是**如实**的注入事实，不是编造：只描述真正进入请求的块与条目。
    """
    import json as _json

    from agent.memory.index import estimate_tokens

    items: list[dict] = []
    for block in blocks or []:
        key = str(_block_key(block) or "")
        data = _block_data(block)
        if not key or not isinstance(data, dict):
            continue
        entries = data.get("entries")
        if isinstance(entries, list):
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                item_id = (
                    entry.get("id")
                    or entry.get("item_id")
                    or entry.get("fragment_id")
                    or entry.get("message_id")
                    or entry.get("node_id")
                )
                text = entry.get("content") or entry.get("summary") or entry.get("text") or ""
                payload = _json.dumps(entry, ensure_ascii=False)
                score = entry.get("score")
                try:
                    score_value = float(score) if score is not None else 0.0
                except (TypeError, ValueError):
                    score_value = 0.0
                items.append(
                    {
                        "surface": key,
                        "item_id": str(item_id) if item_id is not None else key,
                        "tokens": estimate_tokens(payload),
                        "score": round(score_value, 4),
                        "preview": str(text)[:160],
                    }
                )
            continue
        payload = _json.dumps(data, ensure_ascii=False)
        item_id = data.get("topic_id") or data.get("fragment_id") or key
        items.append(
            {
                "surface": key,
                "item_id": str(item_id),
                "tokens": estimate_tokens(payload),
                "score": 0.0,
                "preview": payload[:160],
            }
        )
    return items


def _coerce_context_result(result):
    """归一化 B 的 build_context_blocks 返回值（契约形状：list[ContextBlock]）。

    为降低合入摩擦，也接受带 .blocks（可选 .plan）的等价对象，以及
    {"key": ..., "data": ...} 的 dict 形状；一律转成 ContextBlock 列表。
    """
    from agent.core.message_assembly import ContextBlock

    blocks_raw = getattr(result, "blocks", None)
    plan = getattr(result, "plan", None)
    if blocks_raw is None and isinstance(result, (list, tuple)):
        items = list(result)
        looks_like_blocks = bool(items) and (
            isinstance(items[0], ContextBlock)
            or (isinstance(items[0], dict) and "key" in items[0])
            or hasattr(items[0], "key")
        )
        if items and not looks_like_blocks:
            # (blocks, plan) 的二元组形状
            blocks_raw = items[0]
            plan = items[1] if len(items) > 1 else plan
        else:
            blocks_raw = items
    if blocks_raw is None:
        blocks_raw = []
    blocks = []
    for block in blocks_raw:
        if isinstance(block, ContextBlock):
            blocks.append(block)
            continue
        if isinstance(block, dict):
            key = str(block.get("key") or "")
            if key:
                blocks.append(ContextBlock(key, block.get("data")))
            continue
        key = getattr(block, "key", "")
        if key:
            blocks.append(ContextBlock(str(key), getattr(block, "data", None)))
    needs_consolidation = bool(getattr(plan, "needs_consolidation", False)) or bool(
        getattr(result, "needs_consolidation", False)
    )
    return blocks, plan, needs_consolidation


def verification_raw(result) -> dict | None:
    """assistant 消息的 `raw`：把后端核对结论与系统核对注释一起存下来。

    前端在回答下方渲染「后端已核对」那一行就靠 `verified`（见 core/turn_facts.py）；
    `annotation` 是审计 F11 拆出来的**独立追加字段**（系统核对注释不再拼进正文），
    刷新 / 历史分页后仍能恢复。两者都没有时返回 None，落库行为与以前完全一样。
    """
    verification = getattr(result, "verification", None)
    annotation = getattr(result, "final_annotation", None)
    if not verification and not annotation:
        return None
    payload: dict = {}
    if verification:
        payload["verified"] = verification
    if annotation:
        payload["annotation"] = annotation
    return payload


def _user_message_facts(ctx) -> tuple[str, dict | None]:
    """这一轮 user 消息落库用的 (content_type, raw)。

    R2 契约：只有 start_interactive_turn **真实绑定**过的续作 Turn 才带
    content_type="intent_execution" 与程序事实；普通用户消息（含聊天里的续作消息）
    仍是 "text"、raw=None，行为与以前完全一样。
    事实键由 submission.start_interactive_turn 写入 ctx（board_intent_execution），
    这里只做透传，不推断、不补字段；常量只认 interactive.records 的单一定义。
    """
    # 程序轮重试（板面提交 / 意图续作）：原轮 user 消息的类型与事实由
    # /api/turns（或 /api/turns/{id}/resend）从原轮已落库的记录继承，写进 ctx。
    # 这是**重放同一条程序消息**，不是新的事实来源：原样返回，不再推断。
    inherited = getattr(ctx, "inherited_user_facts", None)
    if isinstance(inherited, (tuple, list)) and len(inherited) == 2:
        from agent.interactive import records as inherited_records
        from agent.interactive import submission as inherited_submission

        inherited_type = str(inherited[0] or "").strip()
        inherited_raw = inherited[1] if isinstance(inherited[1], dict) else None
        allowed = (
            inherited_records.CONTENT_TYPE,
            inherited_submission.SUBMISSION_CONTENT_TYPE,
            inherited_records.KIND_QUESTION_RESUME,
        )
        if inherited_type in allowed and inherited_raw:
            return inherited_type, dict(inherited_raw)
    # 问答续作轮（契约 §6）：程序生成的续作消息按 question_resume 落库，
    # 展示层不把它当普通用户消息；重试时按同一条程序事实重放。
    resume = getattr(ctx, "question_resume_facts", None)
    if isinstance(resume, dict) and str(resume.get("group_id") or "").strip():
        from agent.interactive import records as question_records

        return (
            question_records.KIND_QUESTION_RESUME,
            {question_records.QUESTION_RESUME_RAW_KEY: dict(resume)},
        )
    facts = getattr(ctx, "board_intent_execution", None)
    if isinstance(facts, dict) and str(facts.get("record_key") or "").strip():
        from agent.interactive import records as intent_records

        return intent_records.CONTENT_TYPE, {intent_records.RAW_KEY: dict(facts)}
    submission_facts = getattr(ctx, "board_submission_facts", None)
    if isinstance(submission_facts, dict) and submission_facts:
        # R5：互动提交轮也是程序消息。content 原样保留（模型仍拿到 board_id /
        # submission_id 原文），只在落库时标类型 + 事实；展示层不把它当普通用户消息。
        from agent.interactive import submission as interactive_submission

        return (
            interactive_submission.SUBMISSION_CONTENT_TYPE,
            {"board_submission": dict(submission_facts)},
        )
    return "text", None


#: 兼容旧名：重建失败的结构化异常已由 B 的 services.topic_recovery 唯一定义
#: （stage / operation_id / topic_id / detail / as_dict()）。这里只保留别名，
#: 不再有第二套异常定义；orchestrator 失败时抛 TopicContextPrepareError。
TopicContextRebuildError = TopicContextPrepareError


@dataclass
class _Plan:
    topic: str
    prediction: Any = None
    decision: Any = None
    aux_topic_ids: list[str] = field(default_factory=list)
    new_topic_candidate: bool = False
    reason: str = ""
    extra_note: str = ""
    msg_id: str | None = None
    #: 检索计划的引用（旧 InjectionPayload.plan 或 B 提供的等价数据），只用于 trace。
    payload: Any = None
    #: 当前用户原文。上下文（记忆 / 附件 / 媒体事实）走结构化 ContextBlock，
    #: **不再**拼进这条消息正文（契约 §3：不得再用「【用户消息】」标题拼接）。
    user_text: str = ""
    #: 结构化上下文块（key 必须在 prompts.CONTEXT_LABELS 内）。
    blocks: list[Any] = field(default_factory=list)
    #: 是否需要收尾压缩（由预算计划给出；没有计划时为 False）。
    needs_consolidation: bool = False
    #: 本轮真正能交付的媒体内容块（契约 §4）。挂在首条 user 消息上，因此
    #: 「需要再次调用模型的后续步骤」里仍然带着同一份材料依据。
    media_parts: list[Any] = field(default_factory=list)
    #: 本轮媒体材料的事实台账（每条带 read / reason / range / frames / engine）
    media_entries: list[dict] = field(default_factory=list)
    #: 统一话题判断证据（当前讨论状态 + 候选话题 + 拒绝范围）。只作为 system 上下文
    #: 交给本轮主模型；相似度只是证据，不单独驱动任何可执行建议。
    topic_decision_note: str = ""


def _failed_delivery_of(exc: BaseException):
    """循环在异常前已有正式交付段的失败结果（loop 挂在异常上的 _qio_delivered_result）。"""
    value = getattr(exc, "_qio_delivered_result", None)
    if value is None and getattr(exc, "_delivered_failed_turn", False):
        value = getattr(exc, "result", None)
    return value if getattr(value, "answers", None) else None


class TurnOrchestrator:
    def __init__(self, app) -> None:
        self.app = app

    async def execute(self, ctx) -> None:
        """一轮的完整流水线。

        `TurnManager` 负责 turn 的终态与唯一的 TURN_END；本方法只负责推进阶段，
        并在每个阶段之间检查取消（用户点「停止」= 停止这个 turn 的后续一切）。

        Trace 的时间窗从这里打开（而不是等到 begin() 里解析完话题之后）：
        凭据/能力探测也是这一轮的时间，「turn 多久」必须与「时间去哪了」对得上。
        """
        app = self.app
        self._begin_trace(ctx)
        if ctx.notify:
            await app._execute_notify_turn(ctx)
            return
        # 本轮的工具导航（create_topic / switch_topic）要能被认出来：工具在
        # turn 派生的 task 里执行，读得到这个标记；别的请求（用户导航）读不到。
        set_tool_nav_turn(ctx.turn_id)
        # 本轮产生的审批绑定到本 turn + 本会话（工具不需要各自传参）。
        # 会话身份以前从没被传进来，pending_approvals.session_id 永远是 NULL，
        # respond() 里那条比对因此是死代码 —— 现在它真的会被写入并比对。
        app.approvals.set_context(turn_id=ctx.turn_id, session_id=app.session_id)
        failed = False
        try:
            await self._execute_turn(ctx)
        except BaseException:
            failed = True
            raise
        finally:
            app.approvals.set_context(turn_id=None, session_id=app.session_id)
            set_tool_nav_turn(None)
            clear_tool_navigation(ctx.turn_id)
            # 统一提问（契约 §6）：因一组问题暂停的轮次**不是结束**——不释放意图认领、
            # 不按失败对账、不安排自动重试，否则会在等用户回答时自动开下一轮。
            # 续作轮由 start_question_continuation 另行开轮。
            if not bool(getattr(ctx, "paused_for_questions", False)):
                self._finish_interactive_turn(ctx, failed=failed)

    async def _execute_turn(self, ctx) -> None:
        """阶段必须铺满时间轴（见 trace/phases.py）。

        每个阶段是一个顶层区段：上下文装配 / 循环（模型 + 工具 + 审批）/ 落库 /
        收尾记忆处理 / 终态。真实事故里「51.5 秒的 turn 只有 1.7 秒模型耗时」，
        差的那 50 秒必须落进这些具名阶段之一，而不是 unknown。
        """
        app = self.app
        tracer = ctx.trace
        # 取消检查点：每一个都记下终态。上下文装配现在会把推理/检索交给工作线程，
        # 于是「取消正好落在装配期间」变得常见 —— 这里不记，绑定就会停在 None。
        if ctx.cancelled:
            app.bindings.mark_status(ctx.turn_id, "cancelled")
            return
        adapter = await self.begin(ctx)
        if adapter is None:
            return
        if ctx.cancelled:
            app.bindings.mark_status(ctx.turn_id, "cancelled")
            return
        # R15-R1（契约 §3.2.1）：判断依据在 begin 落实绑定之后、**异步上下文装配
        # 之前**一次性冻结。装配期间用户在同一话题改选历史 / 切走再返回 / 改待接续
        # 位置都会推进权威导航版本；快照必须仍是装配前的旧依据 —— 否则模型基于旧
        # 依据返回的话题操作会拿「装配后的当前版本」通过写入前 CAS，覆盖用户的新
        # 选择。整轮只写一次，之后任何情况下不得用当前最新位置补齐。
        self._snapshot_decision_context(ctx)
        with tracer.phase("context_assembly"):
            plan = await self.build_context(ctx, adapter)
        if ctx.cancelled:
            app.bindings.mark_status(ctx.turn_id, "cancelled")
            return
        # R15-R1（契约 §3.2.3）：装配结束、首次模型调用前只读复核本轮依据是否仍是
        # 当前权威位置（版本 + Anchor 仅用于复核）。superseded 只记录事实：不停止
        # 整轮、不改写快照；失效操作由既有写入前 CAS 判 stale，已绑定的回答仍按
        # 原归属完成。
        self._verify_decision_basis(ctx)
        with tracer.phase("agent_loop"):
            result = await self.execute_loop(ctx, adapter, plan)
        if result is None:
            app.bindings.mark_status(ctx.turn_id, ctx.status or "failed")
            return
        # 迟到的系统通知（例如子任务恰好在最后一次 planning 之后完成）：
        # 塞进本轮已经读不到了，别丢掉 —— 让它自己成为一轮。
        for notice in result.unread_notices:
            app.turns.submit(notice, None, notify=True)
        # 取消检查点：不得把取消后产生的内容保存成正常最终回答。
        # Phase 3C（契约 §5/§7）：取消前**已经正式交付**的分段答案 append-only，
        # 仍要保存（final_delivery_status=stopped 等如实记录在 result 里）；取消后
        # 才产生 / 没交付的正文一律不保存。旧 loop（无 answers）保持原行为。
        if ctx.cancelled or result.cancelled:
            ctx.cancelled = True
            delivered = (
                []
                if bool(getattr(result, "delivery_body_suppressed", False))
                else delivered_answers(result)
            )
            if delivered:
                with tracer.phase("persistence"):
                    await self.persist(ctx, adapter, plan, result)
                self._persist_interactive_state(ctx)
                ctx.final_content = getattr(ctx, "final_content", None) or result.final_content
                ctx.final_annotation = getattr(result, "final_annotation", None)
                ctx.usage = {
                    "iterations": result.iterations_used,
                    "tokens": result.tokens_used,
                    "tool_calls": result.tool_calls_made,
                }
                ctx.trace.write("delivered_answers_saved_on_cancel", str(len(delivered)))
            self._mark_cancelled_result(ctx)
            app.bindings.mark_status(ctx.turn_id, "cancelled")
            app.trace_store.finish(ctx.turn_id, "cancelled")
            return
        with tracer.phase("persistence"):
            final_topic = await self.persist(ctx, adapter, plan, result)
        self._persist_interactive_state(ctx)
        # Phase 3C：已交付的分段答案即使在 paused_for_questions 等路径也保存了；
        # persist() 已给出最后逻辑答案的正文，result.final_content 为空时不要抹掉它。
        ctx.final_content = result.final_content or getattr(ctx, "final_content", None)
        ctx.final_annotation = getattr(result, "final_annotation", None)
        ctx.usage = {
            "iterations": result.iterations_used,
            "tokens": result.tokens_used,
            "tool_calls": result.tool_calls_made,
        }
        if ctx.cancelled:
            # 答案已经落库（用户能看见），但不再做收尾记忆处理
            self._mark_cancelled_result(ctx)
            app.bindings.mark_status(ctx.turn_id, "cancelled")
            app.trace_store.finish(
                ctx.turn_id, "cancelled", final_topic=final_topic, final_preview=ctx.final_content or ""
            )
            return
        with tracer.phase("memory_post"):
            await self.post_turn(ctx, adapter, plan, final_topic)
        if ctx.cancelled:
            self._mark_cancelled_result(ctx)
            app.bindings.mark_status(ctx.turn_id, "cancelled")
            app.trace_store.finish(
                ctx.turn_id, "cancelled", final_topic=final_topic, final_preview=ctx.final_content or ""
            )
            return
        with tracer.phase("finalize"):
            # 高影响知识候选：只有在回答真的完成之后才进协议（前端也只在 TURN_END
            # 之后才显示），绝不打断正在进行的回答（spec 第 15~16 条）。
            await app.emit_knowledge_candidates(ctx)
            await self.advance_anchor(ctx, final_topic)
            self.finish(ctx, plan, result, final_topic)

    # -- stages -----------------------------------------------------------

    @staticmethod
    def _mark_cancelled_result(ctx) -> None:
        """取消后对外结果必须保持 {"ok": False, "reason": "cancelled"}。

        已交付正文的逐段事实放在 ctx.delivered_turn_result 供 TURN_END 校准；
        不把取消窗口中被提前写入的 ok=True 结果交给 wait()/HTTP。
        """
        turn_facts = ctx.result.get("turn") if isinstance(ctx.result, dict) else None
        if isinstance(turn_facts, dict):
            turn_facts = dict(turn_facts)
            turn_facts["cancelled"] = True
            ctx.delivered_turn_result = turn_facts
        ctx.result = {"ok": False, "reason": "cancelled"}

    def _begin_trace(self, ctx):
        """打开这一轮的 Trace 时间窗，并登记排队等待时长。

        排队等待不属于「执行」（duration_ms 只覆盖执行期），但它同样是用户等的时间，
        所以单独记一个显式数字（phases.notes.queue_wait_ms），而不是丢掉。
        """
        from agent.trace.recorder import TurnTracer

        app = self.app
        tracer = getattr(ctx, "trace", None)
        if tracer is None:
            tracer = TurnTracer(app.trace_store, ctx.turn_id)
            ctx.trace = tracer
        app.trace_store.ensure_started(ctx.turn_id, initial_topic=ctx.initial_topic)
        accepted = getattr(ctx, "accepted_perf", None)
        started = getattr(ctx, "started_perf", None)
        if accepted is not None and started is not None:
            tracer.note("queue_wait_ms", max(0, int((started - accepted) * 1000)))
        return tracer

    async def begin(self, ctx):
        from agent.memory.fragment import resolve_max_tokens, resolve_max_turns
        from agent.services.app import make_warning
        from agent.services.navigation import PositionCommandRejected
        from agent.trace.recorder import TurnTracer

        app = self.app
        tracer = getattr(ctx, "trace", None)
        if tracer is None:
            tracer = TurnTracer(app.trace_store, ctx.turn_id)
            ctx.trace = tracer
        # 凭据/能力探测（首次可能要真实打一次 provider）：以前这段时间在 Trace
        # 开场之前，既不算时长也没有分区。
        with tracer.phase("adapter_setup"):
            adapter = await app.build_adapter()
        if adapter is None:
            # 凭据不可用：状态进协议（前端据此给人话提示），警告负责显示，
            # 二者职责不同（spec 第 43~46 条）。
            # 设置页改版 §8：原因可能是「显式指定的用途 Key 现在不能用」，此时说
            # 「还没有配置凭据」是错的 —— 文案统一由 AppContext 按真实原因给出。
            #
            # #16：措辞已经能说「额度用完 / 已撤销 / 已停用」，但**结构化原因**以前
            # 仍被压成 no_credential：CREDENTIAL_STATUS 事件、TURN_END 的 reason_code、
            # 轮次记录与恢复记录全都退回「没配 Key」。这里把同一份真实原因传到底。
            await app.announce_credential_unavailable(ctx.turn_id)
            unavailable = app.usage_unavailable.get("main-chat")
            reason_code = (
                unavailable.reason_code if unavailable is not None else "no_credential"
            )
            reason_text = app.main_adapter_unavailable_message()
            await app.bus.publish(
                make_warning(
                    reason_text,
                    turn_id=ctx.turn_id,
                )
            )
            ctx.result = {
                "ok": False,
                "reason": reason_code,
                "reason_code": reason_code,
                "message": reason_text,
            }
            # 终态由 TurnManager 收口：没有凭据也必须产生 TURN_END(unavailable)，
            # 否则前端会永远停在 running。
            ctx.status = "unavailable"
            ctx.error = reason_code
            # TURN_END 的 reason_code / reason 从这两个字段取（旧调用方不设置时
            # core/turn.py 保持原口径 credential_unavailable，行为不变）。
            ctx.unavailable_reason_code = reason_code
            ctx.unavailable_reason = reason_text
            app.bindings.mark_status(ctx.turn_id, "unavailable")
            # 没有凭据也是这一轮的终态：Trace 不能永远停在 running（阶段时间由
            # TurnManager 的兜底收口写入）。
            app.trace_store.finish(ctx.turn_id, "unavailable", error=reason_code)
            return None
        with tracer.phase("turn_setup"):
            # 能力模式与降级：正常时不显示，降级时用户得到一次性低干扰提示
            await app.announce_capability(adapter, ctx.turn_id)
            # 封块阈值是「轮」不是「消息条数」（第三阶段 spec 第 57~60 条）
            app.fragments.max_turns = resolve_max_turns(app.settings_store)
            # 阶段 4：内容长度也参与兜底（长度到点分块，但不代表任务完成）
            app.fragments.max_tokens = resolve_max_tokens(app.settings_store)
            # R17-A：没有显式话题时，受理依据里的 topic 是**提交那一刻**的真实值，
            # 优先于 now 的当前位置（排队期间用户导航走了也不能改变本轮归属）。
            topic = (
                ctx.initial_topic
                or getattr(ctx, "submit_basis_topic_id", None)
                or app.current_topic()
            )

            # ── 轮前：固定本轮归属（Topic / Fragment）──────────────────────
            # P1-01：这里**不做任何自然语言语义识别**——进入主循环之前不判断
            # 「用户是否明确要求切换 / 新建」，本轮位置在这个时间点保持不变。
            # 是否换题只由本轮主模型在工具参数的 intent 里声明，程序不做关键词 /
            # 正则 / 包含匹配式的「明确授权」推断（那会把否定、解释、引用误判成
            # 明确请求）。这里只落实「已授权的历史接续」，最后才写绑定；绑定一旦
            # 写下，本轮的消息归属就不再受后续导航影响。
            ctx.current_topic = topic

            fragment_id: str | None = None
            intent_version: int | None = None
            if ctx.intent_id:
                intent = app.bindings.intent_by_id(ctx.intent_id)
                if intent is not None and intent.state in ("registered", "resolved"):
                    # R16：落实接续经统一入口（apply_continuation 转换，nav 不推进）。
                    # 内部前提被并发真实导航替代时 superseded：如实跳过，不覆盖用户选择。
                    # R17-A：落实接续是本回合自己的内部位置写 —— 有受理依据时必须
                    # 用依据链做 CAS（排队期间用户改选/导航会使旧依据失效 → 被拒后
                    # 只 trace 跳过，不落实旧选择、也不覆盖用户的新选择）。
                    basis_chain = _basis_chain(ctx)
                    try:
                        applied = app.navigation.apply_continuation(
                            intent.topic_id,
                            ctx.intent_id,
                            turn_id=ctx.turn_id,
                            expected_position_version=basis_chain,
                        )
                    except PositionCommandRejected as exc:
                        ctx.trace.write(
                            "apply_continuation_skipped",
                            str(getattr(exc.result, "code", None) or exc),
                        )
                        if basis_chain is not None:
                            ctx.position_basis_superseded = True
                    else:
                        if basis_chain is not None:
                            _accept_basis_command(ctx, "apply_continuation", applied)
                        topic = applied.topic_id
                        fragment_id = applied.fragment_id
                        intent_version = intent.version
                        ctx.current_topic = topic
                        if applied.changed:
                            await app._publish_anchor_event(
                                position=applied.position,
                                command_id=applied.command_id,
                            )
            if fragment_id is None:
                open_fragment = app.fragments.open_fragment(topic)
                fragment_id = open_fragment.id if open_fragment is not None else None

        # Trace 的 initial_topic 以这里解析出的归属为准（开场时还只知道提交时的话题）。
        # trace 在边界判断之前就已经就位：shadow 模式的「建议」就是写进 trace 的。
        app.trace_store.set_initial_topic(ctx.turn_id, topic)

        with tracer.phase("turn_binding"):
            # ── 阶段 4：轮前边界判断（只使用当前输入与此前已完成的上下文）──
            # 确定性规则（明确进入新的交付工作）可以在 enabled 模式下实际生效；
            # shadow 只记录建议；off 不评估。容量仍由 post_turn 在完整轮次边界处理。
            self._apply_boundary_policy(ctx, topic, fragment_id)
            fragment_id = ctx.bound_fragment_id

            ctx.bound_topic = topic
            ctx.bound_fragment_id = fragment_id
            ctx.bound_intent_version = intent_version
            app.bindings.record_binding(
                ctx.turn_id,
                topic,
                fragment_id=fragment_id,
                intent_id=ctx.intent_id,
                intent_version=intent_version,
            )
            # speaking in a topic anchors it (if the anchor is absent or stale)。
            # 写入只走 Navigator：会话起点变化也是「进入话题」这一种导航。
            active_anchor = app.navigation.anchors.get_active()
            if active_anchor is None or active_anchor.topic_id != topic:
                # 例行补锚点：不是用户/工具的导航决策，不推进导航版本（P1-04）。
                # R16：internal_refine 转换（确定性 scope 带 phase，expected_position_version 对前提做 CAS）。
                # R17-A（P1-1）：有受理依据时用**依据链**做 CAS —— 本轮排队期间用户
                # 已经导航走了的话，这次补锚必须被拒（trace 记录 + 跳过），绝不把
                # 当前位置改回轮次话题；无依据旧调用方保持旧行为（临时读当前版本）。
                basis_chain = _basis_chain(ctx)
                expected_position = (
                    basis_chain
                    if basis_chain is not None
                    else _current_position_version(app)
                )
                try:
                    refined = app.navigation.enter_topic(
                        topic,
                        advance_nav_version=False,
                        turn_id=ctx.turn_id,
                        expected_position_version=expected_position,
                        internal_scope=f"{ctx.turn_id}:begin:{topic}",
                        phase="begin",
                    )
                except PositionCommandRejected as exc:
                    if basis_chain is None:
                        raise
                    ctx.position_basis_superseded = True
                    _trace_event(
                        ctx,
                        "begin_anchor_superseded",
                        "expected_position=%s actual_or_code=%s"
                        % (
                            expected_position,
                            getattr(exc.result, "code", None),
                        ),
                    )
                else:
                    if basis_chain is not None:
                        _accept_basis_command(ctx, "begin_anchor", refined)
                    if refined.changed:
                        await app._publish_anchor_event(
                            position=refined.position, command_id=refined.command_id
                        )
        return adapter

    def _snapshot_decision_context(self, ctx) -> None:
        """R15-R1（契约 §3.2）：冻结本轮「判断依据形成时」的真实位置。

        时机：begin() 已落实绑定（含待接续选择）、**build_context 装配之前**，
        一轮只写一次。装配期间用户的任何导航都只影响后续轮次，不会把本轮快照
        更新成新位置（旧模型结果不能借此覆盖用户的新选择）。

        快照内容（TurnContext 字段 + trace decision_snapshot）：

        * decision_turn_id / decision_user_message_id —— 本轮 turn / 原用户消息
          （新轮的 user 消息在装配期才落库，这里如实 None；装配后只补这一条
          身份事实，位置字段仍不再改写）；
        * decision_topic_id / decision_fragment_id —— begin 落实的实际绑定；
        * decision_intent_id / decision_intent_version —— 本轮真正采纳的待接续
          选择及版本（begin 未落实则如实 None）；
        * decision_nav_version —— 权威导航版本（读不到如实 None，不猜数字）；
        * decision_queued —— 受理时是否已排队（TurnContext 的事实标记）。

        边界（契约 §3.2.7）：采用新依据必须显式重建上下文与快照（新一轮由
        begin 重新建立）；本轮**不新增**「装配后自动重取新依据」的路径。
        """
        app = self.app
        version: int | None = None
        conn = getattr(app, "conn", None)
        if conn is not None:
            try:
                from agent.services.navigation_version import current as _current

                version = int(_current(conn))
            except Exception:  # noqa: BLE001 - 迁移/模块未就绪：如实 None，不猜
                version = None
                logging.getLogger(__name__).warning(
                    "failed to read navigation version for decision snapshot",
                    exc_info=True,
                )
        intent_id = getattr(ctx, "intent_id", None)
        intent_version = getattr(ctx, "bound_intent_version", None)
        if intent_version is None:
            # begin 只落实「已授权的历史接续」；没有落实就不是本轮采纳的依据。
            intent_id = None
        ctx.decision_turn_id = str(getattr(ctx, "turn_id", "") or "") or None
        ctx.decision_user_message_id = getattr(ctx, "user_message_id", None)
        ctx.decision_topic_id = getattr(ctx, "bound_topic", None) or getattr(
            ctx, "current_topic", None
        )
        ctx.decision_fragment_id = getattr(ctx, "bound_fragment_id", None)
        ctx.decision_intent_id = intent_id
        ctx.decision_intent_version = intent_version
        ctx.decision_nav_version = version
        ctx.decision_queued = bool(getattr(ctx, "decision_queued", False))
        tracer = getattr(ctx, "trace", None)
        if tracer is not None:
            tracer.write(
                "decision_snapshot",
                "turn=%s user_message=%s intent=%s@%s nav=%s topic=%s fragment=%s queued=%s"
                % (
                    ctx.decision_turn_id,
                    ctx.decision_user_message_id,
                    ctx.decision_intent_id,
                    ctx.decision_intent_version,
                    ctx.decision_nav_version,
                    ctx.decision_topic_id,
                    ctx.decision_fragment_id,
                    ctx.decision_queued,
                ),
            )

    def _verify_decision_basis(self, ctx) -> str:
        """R15-R1（契约 §3.2.3）：装配后、首次模型调用前复核判断依据。

        只读：重新读取当前**权威导航版本**与当前 Anchor，仅用于复核本轮依据是否
        仍是当前位置 —— **绝不把快照更新为新版本**（那等于再次用装配后的当前值
        补齐旧绑定）。状态写入 ctx.decision_basis_state 并记 trace：

        * 版本相同 → "fresh"；
        * 版本已变 → "superseded"，trace 写 decision_basis_superseded（只记录
          事实，不停止整轮；已绑定的回答仍按原归属完成）；
        * 版本读不到（快照或当前任一为 None）→ "unknown"（不把未知伪装成
          fresh / superseded）。

        superseded 后本轮所有话题操作仍只继承快照的 base_nav_version（旧值），
        由既有写入前 CAS 判 stale：不执行、不弹申请、不跳回旧位置、不写拒绝证据。
        采用新依据必须显式重建上下文与快照（新一轮 / 既有显式重建入口），本轮
        不做自动重取（契约 §3.2.7）。
        """
        app = self.app
        tracer = getattr(ctx, "trace", None)
        current_version: int | None = None
        conn = getattr(app, "conn", None)
        if conn is not None:
            try:
                from agent.services.navigation_version import current as _current

                current_version = int(_current(conn))
            except Exception:  # noqa: BLE001 - 读不到版本：unknown，不猜
                current_version = None
                logging.getLogger(__name__).warning(
                    "failed to read navigation version for decision basis check",
                    exc_info=True,
                )
        anchor_topic: str | None = None
        anchor_fragment: str | None = None
        try:
            active = app.navigation.anchors.get_active()
            if active is not None:
                anchor_topic = getattr(active, "topic_id", None)
                anchor_fragment = getattr(active, "fragment_id", None)
        except Exception:  # noqa: BLE001 - Anchor 只是复核证据，读不到不影响判定
            logging.getLogger(__name__).warning(
                "failed to read active anchor for decision basis check", exc_info=True
            )
        snapshot_version = getattr(ctx, "decision_nav_version", None)
        if snapshot_version is None or current_version is None:
            state = "unknown"
        elif int(snapshot_version) == int(current_version):
            state = "fresh"
        else:
            state = "superseded"
        ctx.decision_basis_state = state
        if tracer is not None:
            tracer.write(
                "decision_basis_verified",
                "state=%s snapshot_nav=%s current_nav=%s anchor_topic=%s anchor_fragment=%s"
                % (state, snapshot_version, current_version, anchor_topic, anchor_fragment),
            )
            if state == "superseded":
                tracer.write(
                    "decision_basis_superseded",
                    "state=superseded snapshot_nav=%s current_nav=%s "
                    "snapshot_topic=%s anchor_topic=%s"
                    % (
                        snapshot_version,
                        current_version,
                        getattr(ctx, "decision_topic_id", None),
                        anchor_topic,
                    ),
                )
        # R17-A（P1-1）：受理依据链的只读复核。链与当前权威位置不一致 = 本轮内部
        # 位置写的依据已被用户（装配期间）的新导航替代：只记录事实，不更新链、
        # 也不用当前位置回填；真正写入保护仍由每条内部命令的 CAS 兜底。
        _note_basis_divergence(ctx, app)
        return state

    async def build_context(self, ctx, adapter) -> _Plan:
        from agent.core.message_assembly import ContextBlock
        from agent.entities.cards import EntityCardService
        from agent.graph.anchors import AnchorService
        from agent.services.affinity import (
            NEW_TOPIC_STRICT,
            TopicMode,
            classify,
            related_topics,
        )
        from agent.trace.redact import preview as _preview

        app = self.app
        topic = ctx.current_topic
        message = ctx.message
        tracer = ctx.trace

        # P1-01：begin() 不再做轮前语义识别，这里也没有「程序识别的明确导航」
        # 可读——是否换题只来自本轮主模型调用原工具时在参数里声明的 intent。

        # 话题预判会用嵌入模型（缺本地模型时降级到规则层）——单独成段，
        # 不要让「第一次加载嵌入模型」的几秒钟变成上下文装配里的黑盒。
        #
        # 契约 WS3 §3：读输入 → **线程里纯计算** → 回事件循环提交。ONNX 推理
        # 以前直接跑在事件循环上，期间健康探测 / 取消请求 / 事件流全都要等它。
        with tracer.phase("topic_prediction"):
            prediction = await self._predict_topics(ctx, message, topic)
            decision = classify(message, prediction, topic, app._entity_card_topics(message))
            if decision.mode == TopicMode.IN_TOPIC:
                aux_topic_ids = related_topics(app.conn, topic, top_n=2)
            elif decision.mode == TopicMode.SWITCH and decision.switch_to:
                aux_topic_ids = [decision.switch_to]
            else:
                aux_topic_ids = []
        new_topic_candidate = False
        reason = ""
        if decision.mode == TopicMode.NEW_TOPIC:
            if decision.closest_score < NEW_TOPIC_STRICT or prediction.is_new_topic_candidate:
                new_topic_candidate = True
                reason = f"最高话题相似度 {decision.closest_score:.2f} 低于阈值，无匹配话题"
        extra_note = ""
        if (
            decision.mode == TopicMode.NEW_TOPIC
            and decision.closest_topic
            and decision.closest_score >= NEW_TOPIC_STRICT
        ):
            n = app.topics.nodes.get_topic(decision.closest_topic)
            extra_note += (
                f"；最相似话题「{n.name if n else decision.closest_topic}」"
                f"（相似度 {decision.closest_score:.2f}），如确属新话题需人工确认"
            )
        if decision.entity_hints:
            names = []
            for tid in decision.entity_hints:
                n = app.topics.nodes.get_topic(tid)
                names.append(n.name if n else tid)
            extra_note += "；提及实体关联话题：" + "、".join(names)

        # 统一话题判断（本轮契约 §1）：相似度只是证据，唯一可执行判断来自本轮主模型。
        # 旧的「预测器/分类器各自发可执行切换建议」路径退役：不再登记 pending switch、
        # 不再发布 TOPIC_SWITCH_SUGGESTED —— 需要换题时由模型调用原工具，程序建申请。
        topic_decision_note = ""
        try:
            from agent.services.topic_decision import (
                build_topic_decision_state,
                render_topic_decision_note,
            )

            # 拒绝范围有两个来源：B/C 在本轮申请流程里写到 ctx 的记录，以及
            # app 级 TopicDiscussionGuard 里跨轮保留的真实拒绝。跨轮证据**只**
            # 继承同一段讨论：沿 fragments 的 same_stage / source_fragment_id
            # 来源链（有界 64、防环、去重）收集片段集合（F09）——容量分段继承
            # 原拒绝范围；same_stage 明确不同的来源链不盲目继承；不同话题的
            # 旧拒绝不会变成当前讨论的证据，也不做任何语义猜测。
            refuse_scope = getattr(ctx, "topic_refusal_scope", None)
            try:
                from agent.services.topic_decision import collect_refusal_evidence

                evidence = collect_refusal_evidence(
                    app,
                    ctx,
                    fragment_id=getattr(ctx, "bound_fragment_id", None),
                    same_turn_scope=refuse_scope,
                )
                if evidence:
                    refuse_scope = evidence
            except Exception:  # noqa: BLE001 - 证据缺失不能挡住一轮
                logging.getLogger(__name__).warning(
                    "topic refusal scope unavailable", exc_info=True
                )
            _decision_state = build_topic_decision_state(
                app,
                ctx,
                topic,
                prediction,
                refuse_scope=refuse_scope,
            )
            topic_decision_note = render_topic_decision_note(_decision_state)
            if ctx.trace is not None:
                ctx.trace.write(
                    "topic_decision_evidence",
                    "candidates=%d refuse=%s"
                    % (
                        len(getattr(_decision_state, "candidates", ()) or ()),
                        bool(getattr(_decision_state, "refused_attempts", ()) or ()),
                    ),
                )
        except Exception:  # noqa: BLE001 - 证据渲染失败不能挡住一轮
            logging.getLogger(__name__).warning("topic decision note failed", exc_info=True)

        # write user message into memory domain first
        # R2 契约：互动续作的 user 消息按**真实程序事实**落库（content_type +
        # raw 元数据）；content 原样保留（模型侧上下文一个字都不动）。
        # 事实只来自 start_interactive_turn 绑定的 ctx，不按消息文本 / 前缀判断，
        # 用户输入无法声明自己属于某条已确认记录。
        user_content_type, user_raw = _user_message_facts(ctx)
        with tracer.phase("persistence", "user_message"):
            msg_id, _ = app.memory.append_message(
                topic_id=topic,
                role="user",
                content=message,
                content_type=user_content_type,
                model=adapter.model,
                raw=user_raw,
                turn_id=ctx.turn_id,
            )
        ctx.user_message_id = msg_id
        # 用户消息已经进历史：台账记下来，重启后能如实区分「连消息都没进」
        # 与「消息已保存、只是没生成回答」。
        app.turns.note_user_message(ctx.turn_id, msg_id)
        tracer.write("messages", msg_id)
        # R15-R1：判断依据快照的**位置字段**在装配前已冻结；「原用户消息」身份
        # 到这一刻才产生，只补记这一条身份事实（装配后绝不回填位置字段，否则
        # 等于用当前最新位置补齐旧依据）。
        if getattr(ctx, "decision_user_message_id", None) is None:
            ctx.decision_user_message_id = msg_id
            tracer.write("decision_snapshot_user_message", msg_id)
        # 话题的第一段是懒创建的：这里把真正落库的片段补进本轮绑定（细化，不是改归属）。
        # 不补的话，「本轮正在写入哪个片段」在绑定里是空的 —— 封存时的写入占用检查会漏掉它。
        if not ctx.bound_fragment_id:
            row = app.conn.execute(
                "SELECT fragment_id FROM messages WHERE id = ?", (msg_id,)
            ).fetchone()
            actual_fragment = row["fragment_id"] if row is not None else None
            if actual_fragment:
                ctx.bound_fragment_id = actual_fragment
                app.bindings.record_binding(
                    ctx.turn_id,
                    topic,
                    fragment_id=actual_fragment,
                    intent_id=ctx.intent_id,
                    intent_version=ctx.bound_intent_version,
                )
        # Focus 只服务「用户选中的历史位置」：一旦本轮消息写进当前开放片段，
        # 位置推进后就不再重复强调同一个历史片段（见 advance_anchor）。
        focus_fragment = AnchorService(app.conn).focus_fragment(topic)
        focus_block = app._focus_block(topic, focus_fragment) if focus_fragment else ""
        # 本轮绑定的片段决定「路径前提」：当前片段 → 直接来源 → 祖先，
        # 同话题但不在路径上的片段只能作为「仅参考」出现（阶段 3）。
        short_term = app._short_term_items(
            topic,
            exclude_message_id=ctx.user_message_id,
            fragment_id=ctx.bound_fragment_id,
        )
        topic_note = app._topic_note(topic, prediction)
        if extra_note:
            topic_note = topic_note + extra_note
        card_svc = EntityCardService(app.conn)
        # 实体卡也要标来源与适用范围（阶段 3）：挂在别的话题上的卡、以及没有归属记录的卡，
        # 只能作为「参考」，不能被当成本轮已经接受的前提。
        entity_cards = []
        for card in card_svc.match_cards(message):
            topics = card_svc.topics_of(card)
            if not topics:
                note = "（来源未知：这张卡没有关联话题记录｜只作参考）"
            elif topic not in topics:
                names = []
                for other in topics:
                    node = app.topics.nodes.get_topic(other)
                    names.append(node.name if node is not None else other)
                note = (
                    f"（来自其他话题：{'、'.join(names)}｜只作参考，"
                    "不代表本轮已接受的结论）"
                )
            else:
                note = None
            entity_cards.append(card_svc.format_card(card, note=note))
        # 检索（记忆 + 知识 + 实体卡）单独成段：嵌入与向量检索的耗时以前完全不可见。
        # 契约 WS3 §3：这条路径是**只读**的（没有 INSERT/UPDATE，也没有事务），
        # 但里面的 ONNX 推理 + 向量比较 + 分词打分是实打实的同步计算 —— 放到
        # 有并发上限的工作线程里跑，事件循环在它期间仍能响应健康探测 / 取消 / 事件流。
        # 输入（话题、短期记忆、实体卡、token 预算）都在这里先读好、随参数传进去；
        # 结果提交（`ctx.knowledge_snapshot`）留在 await 之后的事件循环一侧。
        with tracer.phase("retrieval"):
            blocks, injection_plan, needs_consolidation = await self._assemble_context(
                app,
                adapter,
                ctx,
                message=message,
                topic=topic,
                aux_topic_ids=aux_topic_ids,
                fragment_id=ctx.bound_fragment_id,
                focus_fragment_id=focus_fragment,
                exclude_message_id=ctx.user_message_id,
                new_topic_candidate=new_topic_candidate,
                reason=reason,
                # 仅旧桥（B 的 build_context_blocks 不存在时）使用：
                short_term=short_term,
                topic_note=topic_note,
                focus_block=focus_block,
                focus_item_id=focus_fragment,
                entity_cards=entity_cards,
            )
        # 取消之后不再把这次检索的结果提交进本轮上下文（这一轮不会被使用）。
        if not ctx.cancelled:
            if injection_plan is not None:
                ctx.knowledge_snapshot = _knowledge_snapshot_from_plan(injection_plan)
            else:
                # B 只返回 blocks：知识快照从 key=="knowledge" 的块派生。
                ctx.knowledge_snapshot = _knowledge_snapshot_from_blocks(blocks)
        context_limits = _context_limits(blocks)
        if injection_plan is not None:
            plan_items = list(getattr(injection_plan, "all_items", None) or [])
            injection_items = [
                {
                    "surface": it.surface,
                    "item_id": it.item_id,
                    "tokens": it.tokens,
                    "score": round(float(it.score), 4),
                    "preview": _preview(it.text, 160),
                }
                for it in plan_items
            ]
            injection_total_tokens = int(
                getattr(injection_plan, "total_tokens", 0) or 0
            )
            injection_budget = {
                "hard_cap": int(getattr(injection_plan, "hard_cap", 0) or 0),
                "truncated": bool(getattr(injection_plan, "truncated", False)),
                "needs_consolidation": bool(needs_consolidation),
            }
            injection_dropped: list = []
        else:
            # B 不返回 plan：从结构化块派生真实注入项（块 key → surface，条目 id → item_id）；
            # 预算仍取 limits 块里的真实值，不编造分数与 token。
            injection_items = _injection_items_from_blocks(blocks)
            injection_total_tokens = int(
                context_limits.get("used_tokens")
                or context_limits.get("total_tokens")
                or 0
            )
            injection_budget = {
                "hard_cap": int(context_limits.get("hard_cap") or 0),
                "truncated": bool(context_limits.get("truncated", False)),
                "needs_consolidation": bool(needs_consolidation),
            }
            injection_dropped = list(context_limits.get("dropped") or [])
        tracer.injection(
            items=injection_items,
            total_tokens=injection_total_tokens,
            budget=injection_budget,
            dropped=injection_dropped,
        )
        # R9 §3.1：本轮附件的 READ effect 统一授权（异步边界）。同步材料层只查结果表，
        # 不复制任何判定；权限裁决全部来自 W1 的 AuthorizationGateway。
        read_grants: dict = {"allowed": [], "denied": [], "degraded": False}
        try:
            from agent.services import attachment_access as attachment_access_module

            read_grants = await app.authorize_attachment_reads_for_turn(ctx.turn_id)
            attachment_access_module.set_read_grants(read_grants.get("allowed") or [])
        except Exception:  # noqa: BLE001 - 授权失败按本轮没有材料授权处理
            logging.getLogger(__name__).warning(
                "attachment read authorization failed", exc_info=True
            )
        # #01（i-submit 接线）：互动提交轮还要把「提交当时的板面材料」附件 id 并入本轮
        # READ 授权（同一 AuthorizationGateway 口径），否则板面材料的 read_attachment 会被
        # 前置 read_allowed 拦掉。材料层（materials.submission_attachment_scope）未合入时
        # 静默跳过 —— 普通模式行为不变。
        if getattr(ctx, "mode", "normal") == "interactive" and getattr(ctx, "board_submission_id", ""):
            try:
                from agent.interactive import materials as _interactive_materials

                scope_reader = getattr(_interactive_materials, "submission_attachment_scope", None)
                if callable(scope_reader):
                    from agent.services import attachment_access as _attachment_access

                    attachment_service = (
                        app._attachment_service()
                        if callable(getattr(app, "_attachment_service", None))
                        else None
                    )
                    scope = scope_reader(
                        app.conn,
                        board_id=str(getattr(ctx, "board_id", "") or ""),
                        submission_id=str(getattr(ctx, "board_submission_id", "") or ""),
                        attachments=attachment_service,
                    )
                    allowed_now = list(read_grants.get("allowed") or [])
                    gateway = getattr(app, "authorization", None)
                    for attachment_id in list(scope.get("allowed") or []) if isinstance(scope, dict) else []:
                        wanted = str(attachment_id or "").strip()
                        if not wanted or wanted in allowed_now or attachment_service is None:
                            continue
                        try:
                            att = attachment_service.get(wanted, check=False)
                            resolved = (
                                attachment_service.resolve_source(att.id) if att is not None else None
                            )
                            if resolved is None or resolved.path is None:
                                continue
                            identity = (
                                resolved.identity.key
                                if resolved.identity is not None
                                else getattr(att, "file_id", None)
                            )
                            # 注意：这里的裁决结果**不能**复用上面的 `decision`
                            # （话题归属判定 TopicDecision）—— 它在本轮结束时会进
                            # _Plan(decision=...) 并用于 trace；复用会把话题判定覆盖成
                            # 授权结果 dict，收尾时 `decision.mode` 直接崩掉整轮
                            # （真实故障：dict 无 mode 属性，所有带材料附件的互动轮全灭）。
                            read_verdict = await _attachment_access.authorize_read(
                                gateway,
                                path=resolved.path,
                                identity=identity,
                                purpose="本轮互动材料读取",
                                tool="interactive.materials",
                                detail={
                                    "attachment_id": wanted,
                                    "turn_id": str(ctx.turn_id),
                                    "board_id": str(getattr(ctx, "board_id", "") or ""),
                                    "submission_id": str(getattr(ctx, "board_submission_id", "") or ""),
                                },
                            )
                        except Exception:  # noqa: BLE001 - 单个附件失败不影响其它材料
                            continue
                        if read_verdict.get("verdict") == "allow":
                            allowed_now.append(wanted)
                            read_grants["degraded"] = read_grants.get("degraded") or bool(
                                read_verdict.get("degraded")
                            )
                            _attachment_access.set_read_grants(allowed_now)
            except Exception:  # noqa: BLE001 - 材料授权并入是旁路：失败按没有额外材料处理
                logging.getLogger(__name__).warning(
                    "interactive submission read grants failed", exc_info=True
                )
        attachment_materials: list[dict] = []
        try:
            attachment_materials = app.attachment_materials_facts(ctx.turn_id)
        except Exception:  # noqa: BLE001 - 附件事实是旁路
            attachment_materials = []
        # 附件事实（C 的 AttachmentService）：只说明「本轮附加了哪些文件对象」，
        # 内容不进上下文（模型必须按需 read_attachment），也不影响审批权限与工具参数。
        # 作为结构化 ContextBlock("attachments") 注入，不再拼「【系统通知】」。
        attachment_note = app.attachment_turn_note(ctx.turn_id)
        # 本轮媒体材料（契约 §4）：候选清单在事件循环线程上收集（附件服务与数据库
        # 连接按线程纪律只在这里用），ffmpeg 派生处理进工作线程，随后**无论成功失败**
        # 都清掉本轮工作目录里的样本帧 / 音频片段。没有候选时这一步什么都不做。
        media_parts: list[Any] = []
        media_entries: list[dict] = []
        collector = getattr(app, "media_materials_for_turn", None)
        resolver = getattr(app, "resolve_media_materials", None)
        if callable(collector) and callable(resolver):
            try:
                collected = collector(ctx.turn_id, adapter)
                candidates = list(collected.get("candidates") or [])
                if candidates:
                    resolved = await asyncio.to_thread(
                        resolver, candidates, turn_id=ctx.turn_id, adapter=adapter
                    )
                    media_parts = list(resolved.get("parts") or [])
                    media_entries = list(resolved.get("entries") or [])
            except Exception:  # noqa: BLE001 - 媒体是旁路：失败就是这一轮没有媒体材料
                logging.getLogger(__name__).warning("media materials failed", exc_info=True)
                media_parts, media_entries = [], []
            finally:
                from agent.services.media import cleanup_media

                work_root = Path(app.settings.data_dir) / "tmp" / f"media-{ctx.turn_id}"
                cleanup_media(work_root)
        # 附件提示与媒体**实际读到了什么**（转写文字 / 抽样帧时间位置 / 真实降级原因）
        # 都是结构化上下文块；当前用户消息正文只放用户原文（契约 §3）。
        # 附件块：契约 §6.4/§8 要求互动上下文暴露源引用事实 + 用户说明。
        # 只使用 prompts.CONTEXT_LABELS 允许的键（attachments），把材料事实并入同一块，
        # 不新增未注册的块类型（否则消息组装会拒绝未知上下文键）。
        attachment_block: dict = {}
        if attachment_note:
            attachment_block["note"] = str(attachment_note).strip()
        if attachment_materials:
            attachment_block["materials"] = attachment_materials
        denied_materials = list(read_grants.get("denied") or [])
        if denied_materials:
            attachment_block["read_denied"] = denied_materials
            attachment_block["read_denied_note"] = (
                "这些附件本轮没有读取授权或源文件不可用：不要声称读过其内容"
            )
        if attachment_block:
            blocks.append(ContextBlock("attachments", attachment_block))
        if media_entries:
            blocks.append(ContextBlock("media", {"entries": list(media_entries)}))
        # 阶段三契约 §13.2：互动模式的可信运行信息作为结构化块交给同一主循环。
        # 板面身份 / 提交 / 等待来自程序绑定与持久记录；模型不能改写这些值。
        if getattr(ctx, "mode", "normal") == "interactive" and getattr(ctx, "board_id", ""):
            interactive_data: dict[str, Any] = {
                "mode": "interactive",
                "board_id": str(getattr(ctx, "board_id", "")),
                "submission_id": str(getattr(ctx, "board_submission_id", "") or ""),
                "topic_id": str(
                    getattr(ctx, "board_topic_id", "")
                    or getattr(ctx, "current_topic", "")
                    or ""
                ),
                "attempt": int(getattr(ctx, "board_attempt", 1) or 1),
                "resume": bool(getattr(ctx, "board_resume", False)),
                "source": str(getattr(ctx, "board_turn_source", "") or "confirm"),
                "retry": bool(getattr(ctx, "board_retry", False)),
                "retry_series": str(getattr(ctx, "board_retry_series", "") or ""),
                "retry_attempt": int(getattr(ctx, "board_retry_attempt", 0) or 0),
                "intent_ids": list(getattr(ctx, "board_intent_ids", ()) or ()),
                "resolved_question_ids": list(
                    getattr(ctx, "board_resolved_question_ids", ()) or ()
                ),
            }
            try:
                from agent.interactive import submission as _submission

                state_reader = getattr(_submission, "waiting_state", None)
                if callable(state_reader):
                    interactive_data["waiting"] = state_reader(
                        app.conn, str(getattr(ctx, "board_id", ""))
                    )
            except Exception:  # noqa: BLE001 - 等待信息缺失时块仍保留可信绑定
                logging.getLogger(__name__).warning(
                    "interactive waiting state unavailable", exc_info=True
                )
            # #01（i-submit 接线）：首轮材料交付 —— 取**这次提交当时**的 A 版允许可见正文 /
            # 图片（materials.submission_materials 由 i-material 提供）。函数未合入时按不可用
            # 处理，不伪造「已读」；同一轮只调用一次（结果已含全部材料）。
            if str(getattr(ctx, "board_submission_id", "") or ""):
                try:
                    from agent.interactive import materials as _interactive_materials

                    deliver = getattr(_interactive_materials, "submission_materials", None)
                    vision = bool(getattr(adapter, "supports_images", False))
                    if callable(deliver):
                        delivered = deliver(
                            app.conn,
                            board_id=str(getattr(ctx, "board_id", "") or ""),
                            submission_id=str(getattr(ctx, "board_submission_id", "") or ""),
                            attachments=(
                                app._attachment_service()
                                if callable(getattr(app, "_attachment_service", None))
                                else None
                            ),
                            vision=vision,
                        )
                        if isinstance(delivered, dict):
                            interactive_data["materials"] = list(
                                delivered.get("materials") or []
                            )
                            available = bool(delivered.get("available", True))
                            interactive_data["materials_available"] = available
                            # #28：读不到提交当时的材料时，必须是一个**可识别的失败状态**，
                            # 不能让模型把「没有材料」当成正常的空结果；诊断细节放 materials_reason。
                            if available:
                                interactive_data["materials_status"] = "available"
                            else:
                                notice = str(
                                    getattr(
                                        _interactive_materials,
                                        "SUBMISSION_READ_FAILED_NOTICE",
                                        "读不到这次提交的内容，请重新提交。",
                                    )
                                )
                                interactive_data["materials_status"] = "unavailable"
                                interactive_data["materials_notice"] = notice
                                interactive_data["materials_reason"] = str(
                                    delivered.get("reason") or ""
                                )
                            stale = [
                                dict(item)
                                for item in (delivered.get("stale") or [])
                                if isinstance(item, dict)
                            ]
                            if stale:
                                interactive_data["materials_stale"] = stale
                            # 能力位是唯一事实来源：没有视觉能力**不交付字节**，
                            # 材料条目里已如实标 image_unsupported（不声称看懂）。
                            images = list(delivered.get("images") or []) if vision else []
                            if images:
                                from agent.interactive import understanding as _interactive_understanding

                                converter = getattr(
                                    _interactive_understanding, "image_parts_from_context", None
                                )
                                if callable(converter):
                                    media_parts.extend(converter({"imageParts": images}))
                    else:
                        # 材料入口缺失（合并顺序问题）：如实标不可用，不当成没有材料。
                        interactive_data["materials"] = []
                        interactive_data["materials_available"] = False
                        interactive_data["materials_status"] = "unavailable"
                        interactive_data["materials_notice"] = str(
                            getattr(
                                _interactive_materials,
                                "SUBMISSION_READ_FAILED_NOTICE",
                                "读不到这次提交的内容，请重新提交。",
                            )
                        )
                        interactive_data["materials_reason"] = (
                            "提交材料入口不可用：无法读取提交当时的材料范围"
                        )
                except Exception as exc:  # noqa: BLE001 - 材料交付是旁路：失败时如实报不可用
                    logging.getLogger(__name__).warning(
                        "interactive submission materials failed", exc_info=True
                    )
                    # #28：交付失败也是「读不到这次提交的内容」，不能让模型当成空材料。
                    try:
                        from agent.interactive import materials as _failed_materials
                    except Exception:  # noqa: BLE001 - 模块不可用时用固定短文案
                        _failed_materials = None
                    interactive_data["materials"] = []
                    interactive_data["materials_available"] = False
                    interactive_data["materials_status"] = "unavailable"
                    interactive_data["materials_notice"] = str(
                        getattr(
                            _failed_materials,
                            "SUBMISSION_READ_FAILED_NOTICE",
                            "读不到这次提交的内容，请重新提交。",
                        )
                    )
                    interactive_data["materials_reason"] = (
                        "读取提交材料失败：" + type(exc).__name__
                    )
            blocks.append(ContextBlock("interactive", interactive_data))
        return _Plan(
            topic=topic,
            prediction=prediction,
            decision=decision,
            aux_topic_ids=aux_topic_ids,
            new_topic_candidate=new_topic_candidate,
            reason=reason,
            extra_note=extra_note,
            msg_id=msg_id,
            payload=injection_plan,
            user_text=message,
            blocks=blocks,
            needs_consolidation=needs_consolidation,
            media_parts=media_parts,
            media_entries=media_entries,
            topic_decision_note=topic_decision_note,
        )

    async def _assemble_context(
        self,
        app,
        adapter,
        ctx,
        *,
        message: str,
        topic: str,
        aux_topic_ids: list[str],
        fragment_id: str | None,
        focus_fragment_id: str | None,
        exclude_message_id: str | None,
        new_topic_candidate: bool,
        reason: str,
        # 以下参数只给旧桥用；B 的 build_context_blocks 不接收
        short_term: list,
        topic_note: str,
        focus_block: str,
        focus_item_id: str | None,
        entity_cards: list,
    ):
        """组装本轮结构化上下文（契约 §3，已对齐 B 的最终签名）。

        优先走 B 的 ContextAssembler.build_context_blocks（返回 list[ContextBlock]）；
        只传它声明的参数（short_term / 实体卡由 B 内部基于 fragment / query 计算）。
        builder 不存在时（A 分支在 B 合入前）才走旧 payload.text 的**临时桥**。
        """
        from agent.core.message_assembly import ContextBlock

        # 预算必须贴近 Adapter 真正发出去的内容：固定系统规则（所有档位都有）、
        # system prompt（text 档含全部工具说明）与协议开销都要如实扣除。
        system_prompt_tokens = _system_prompt_tokens(
            adapter, app.registry
        ) + _fixed_system_rules_tokens(adapter, app.registry)
        adapter_overhead_tokens = _adapter_overhead_tokens(adapter, app.registry)
        tool_definitions_tokens = _tool_definitions_tokens(adapter, app.registry)

        assembler = getattr(app, "context_assembler", None)
        builder = getattr(assembler, "build_context_blocks", None)
        if callable(builder):
            # 阶段四根因修复：装配本身仍留在 heavy 池里（WS3 的性能契约：慢检索不能
            # 卡住事件循环）。生命周期由 HeavyWork.shutdown(wait=True) 保证：
            # 关闭/测试收尾必须先等已在执行的重活结束，再关闭共享 SQLite 连接；
            # 旧实现 wait=False 会让工作线程在连接关闭后继续使用它 → C 层崩溃。
            result = await app.heavy.run(
                builder,
                message,
                topic_id=topic,
                aux_topic_ids=aux_topic_ids,
                entity_ids=app._topic_entity_ids(topic),
                user_node_id=app._user_root_id(),
                model=adapter.model,
                fragment_id=fragment_id,
                focus_fragment_id=focus_fragment_id,
                exclude_message_id=exclude_message_id,
                new_topic_candidate=new_topic_candidate,
                new_topic_reason=reason,
                system_prompt_tokens=system_prompt_tokens,
                adapter_overhead_tokens=adapter_overhead_tokens,
                tool_definitions_tokens=tool_definitions_tokens,
            )
            blocks = _coerce_context_result(result)[0]
            # B 不返回 plan；整合后由 assembler 的属性给出压缩建议。
            needs_consolidation = bool(
                getattr(assembler, "last_needs_consolidation", False)
            )
            return blocks, None, needs_consolidation
        # ---- 临时桥（B 的 build_context_blocks 不存在时；整合后不应走到这里）----
        payload = await app.heavy.run(
            app.build_injection,
            message,
            topic_id=topic,
            aux_topic_ids=aux_topic_ids,
            entity_ids=app._topic_entity_ids(topic),
            user_node_id=app._user_root_id(),
            model=adapter.model,
            short_term=short_term,
            new_topic_candidate=new_topic_candidate,
            new_topic_reason=reason,
            topic_note=topic_note,
            focus_block=focus_block,
            focus_item_id=focus_item_id,
            entity_cards=entity_cards,
            system_prompt_tokens=system_prompt_tokens,
            adapter_overhead_tokens=adapter_overhead_tokens,
            tool_definitions_tokens=tool_definitions_tokens,
        )
        blocks = []
        legacy_text = getattr(payload, "text", "") or ""
        if legacy_text.strip():
            blocks.append(ContextBlock("memory", {"legacy_text": legacy_text}))
        plan = getattr(payload, "plan", None)
        needs_consolidation = bool(getattr(plan, "needs_consolidation", False))
        return blocks, plan, needs_consolidation

    async def _predict_topics(self, ctx, message: str, topic: str | None):
        """话题预判：读输入 → 工作线程里算 → 工作线程里提交（契约 WS3 §3）。

        三段拆分：`plan_prediction`（只读数据库，留在事件循环一侧）→
        `compute_embedding`（纯 ONNX 推理，进有上限的工作线程）→
        `finish_prediction`（排序 + 冷启动向量写回，进工作线程）。

        为什么提交也在工作线程：写回是若干条 autocommit 落盘，留在事件循环上
        会再占住 20ms 左右。归属与顺序仍然明确 —— 只有这条预判路径写话题向量，
        且一定发生在「算完**且这一轮没有被取消**」之后；取消检查在提交之前。
        """
        app = self.app
        predictor = app.predictor
        plan = predictor.plan_prediction(message, current_topic_id=topic)
        if plan is None:
            return TopicPrediction(
                main_topic_id=None,
                is_new_topic_candidate=True,
                backend_used=predictor.backend_name,
            )
        if plan.backend != "onnx":
            return predictor.finish_prediction(plan, None, commit=False)
        embedded = await app.heavy.run(predictor.compute_embedding, plan)
        if ctx.cancelled:
            # 过时的计算结果不许提交：只排序，不写回
            return predictor.finish_prediction(plan, embedded, commit=False)
        return await app.heavy.run(predictor.finish_prediction, plan, embedded)

    async def _refresh_topic_vector(self, ctx, topic_id: str) -> None:
        """封块之后刷新话题向量：嵌入进线程，写回留在事件循环；取消后不写回。"""
        await self.app.refresh_topic_vector_offloaded(topic_id, ctx=ctx)

    async def execute_loop(self, ctx, adapter, plan: _Plan):
        import logging

        from agent.core.guard import RunawayGuard
        from agent.core.loop import AgentLoop
        from agent.credentials.usage import credential_usage_sink
        from agent.services.app import make_error

        app = self.app
        # 统一消息组装（契约 §3）：system 规则 + 模式规则 + 结构化上下文块，
        # 当前用户消息正文只放用户原文，真实媒体内容块挂在同一条 user 消息上。
        from agent.adapters.base import AudioPart, ImagePart, VideoPart
        from agent.core.message_assembly import ContextBlock, MediaParts, build_initial_messages

        interactive_mode = getattr(ctx, "mode", "normal") == "interactive"
        specs = [
            spec
            for spec in _specs_or_empty(app.registry)
            if interactive_mode or not str(getattr(spec, "name", "")).startswith("board_")
        ]
        mode_rules = self._mode_rules_text(ctx, adapter, specs)
        # 统一判断证据走**结构化上下文块**（契约 §3：system 里的动态内容必须是
        # CONTEXT_LABELS 内的 JSON 数据块，不能自造中文标题）：四结果语义 + 当前
        # 讨论状态 + 候选话题 + 用户此前拒绝范围。它只是本轮模型的输入证据，
        # 不单独触发任何操作。
        # 统一判断证据作为独立 system 小节：四结果语义 + 当前讨论状态 + 候选话题
        # + 用户此前拒绝范围。它是纯文本证据（不含【】标题），不单独触发任何操作；
        # 结构化上下文块仍严格使用冻结的 CONTEXT_LABELS 17 个 key。
        extra_sections = [plan.topic_decision_note] if plan.topic_decision_note else []
        initial_messages = build_initial_messages(
            user_text=plan.user_text,
            media=MediaParts(
                images=tuple(p for p in plan.media_parts if isinstance(p, ImagePart)),
                audios=tuple(p for p in plan.media_parts if isinstance(p, AudioPart)),
                videos=tuple(p for p in plan.media_parts if isinstance(p, VideoPart)),
            ),
            mode_rules=mode_rules,
            blocks=plan.blocks,
            extra_sections=extra_sections,
        )
        # 本轮交付方式（契约 §7）：plan / chat / execute。显式值优先；互动提交轮以
        # 提交记录 delivery_kind 为权威（缺失按 plan）。它决定正文是否整段缓冲，
        # 必须在构造 AgentLoop 之前算出来。
        board_delivery = self._effective_board_delivery(ctx)
        ctx.board_delivery = board_delivery
        # 话题申请桥：模型调用 switch_topic/create_topic 时先建申请（用户确认后
        # 执行原工具 → 重绑定 → 重建目标话题上下文 → 继续正式回答）。
        topic_application = self._build_topic_application(ctx, adapter, plan)
        # Phase 3C：分段回答暂存 + 逻辑答案身份（主答案 ans_<short>，epoch 从 1 起；
        # 批准的话题切换续作才发新身份 ans_<short>_e<epoch>）。
        from agent.core.turn import short_turn_id
        from agent.services.answer_segments import AnswerSegmentStore

        answer_store = AnswerSegmentStore(app, ctx)
        ctx.answer_store = answer_store
        ctx.answer_id = getattr(ctx, "answer_id", None) or f"ans_{short_turn_id(str(ctx.turn_id or ''))}"
        ctx.delivery_epoch = int(getattr(ctx, "delivery_epoch", 1) or 1)
        initial_answer_id = ctx.answer_id
        initial_epoch = ctx.delivery_epoch
        loop = AgentLoop(
            adapter, app.registry, app.bus,
            # 用量归因：这一轮的 token 记到本轮实际用的那把凭据上（上限才有可能真的生效）
            usage_sink=credential_usage_sink(app.credentials, adapter),
            tool_trace=app._record_tool_call,
            tool_selector=app._route_tools,
            max_iterations=app._loop_max_iterations() or None,
            token_budget=app._loop_token_budget() or None,
            approvals=app.approvals,
            guard=RunawayGuard(),
            turn_id=ctx.turn_id,
            trace=ctx.trace,
            # 进程级权威状态：TOOL_END 丢了，这一轮的最终结果仍然查得到
            tool_state=app.tool_state,
            # 取消检查点：本 turn 被取消后循环不再发起新的模型/工具调用
            is_cancelled=lambda: ctx.cancelled,
            # 执行叙事与阶段：模型决定说不说，AppContext 负责落库 + 广播 + 批次结束
            # 补写系统摘要；阶段标识由服务层的状态机给出（plan §1.2）。
            narrative_sink=app._on_narrative,
            narrative_settler=app._settle_narrative,
            # 工具归属只看 stage_id（plan §1.1）：没有阶段时如实为 None。
            stage_id_provider=lambda: app.current_stage_id(ctx.turn_id),
            # 长正文暂存目录（R6 §1.3）：显式给 AppContext 的 data_dir 口径，
            # 不让 AnswerBuffer 去惰性解析 Settings()（那条路在测试里会落到真实数据目录）。
            spill_dir=Path(app.settings.data_dir) / "tmp",
            # 本轮交付的媒体内容块（图片 / 音频 / 视频抽样帧）：挂在首条 user 消息上，
            # 后续每一次模型调用都带着它 —— 依据不会在第二步丢掉。
            media_parts=list(plan.media_parts or []),
            # 阶段三：互动轮允许「已保存意图 / 已记录等待」时不产生聊天回答。
            allow_no_answer=interactive_mode,
            # 统一提问契约 §7：规划交付轮（plan）正文整段缓冲，成功提问只弹窗、
            # 成功提案只出卡；chat / execute 保持既有交付行为。
            board_delivery=board_delivery,
            # 工具执行前申请 / 确认恢复 / 上下文重装配（本轮契约 §2.3）
            topic_application=topic_application,
            # Phase 3C：已交付段落的分段身份 + 轻量暂存（契约 §6/§7）。
            answer_store=answer_store,
            topic_id=str(getattr(ctx, "bound_topic", None) or plan.topic or ""),
            answer_id=initial_answer_id,
            delivery_epoch=initial_epoch,
            user_message_id=getattr(ctx, "user_message_id", None),
        )
        ctx.loop = loop
        # 阶段三契约 §13.2：把程序验证过的板面绑定放进可信运行上下文；
        # 板面工具只从这里取 board_id / submission_id，不接受模型自报。
        board_token = None
        if interactive_mode:
            try:
                from agent.interactive import runtime as _runtime

                board_token = _runtime.set_board_turn(
                    _runtime.BoardTurnContext(
                        turn_id=ctx.turn_id,
                        mode="interactive",
                        board_id=str(getattr(ctx, "board_id", "") or ""),
                        submission_id=str(getattr(ctx, "board_submission_id", "") or ""),
                        topic_id=str(
                            getattr(ctx, "board_topic_id", "")
                            or getattr(ctx, "current_topic", "")
                            or ""
                        ),
                        user_message_id=str(
                            getattr(ctx, "user_message_id", "") or ""
                        ),
                        attempt=int(getattr(ctx, "board_attempt", 1) or 1),
                        intent_ids=tuple(getattr(ctx, "board_intent_ids", ()) or ()),
                    )
                )
            except Exception:  # noqa: BLE001 - 绑定失败时工具会拒绝，不拖垮整轮
                board_token = None
                logging.getLogger(__name__).warning("board runtime set failed", exc_info=True)
        # 统一提问（契约 §6）：把本轮程序验证过的轮次 / 话题 / 模式 / 交付 / 板面 /
        # 提交 / 原请求放进可信运行上下文；ask_user 只从这里取身份，模型不能自报。
        question_token = None
        try:
            from agent.questions import runtime as _question_runtime

            question_token = _question_runtime.set_question_turn(
                _question_runtime.QuestionTurnContext(
                    turn_id=ctx.turn_id,
                    mode="interactive" if interactive_mode else "normal",
                    topic_id=str(
                        getattr(ctx, "bound_topic", None) or plan.topic or ""
                    ),
                    delivery=board_delivery,
                    board_id=str(getattr(ctx, "board_id", "") or ""),
                    submission_id=str(getattr(ctx, "board_submission_id", "") or ""),
                    # 续作轮的原请求是问题组保存的原话，不是本轮内部指令正文。
                    origin_message=str(
                        getattr(ctx, "question_origin_message", None)
                        or plan.user_text
                        or ""
                    ),
                )
            )
        except Exception:  # noqa: BLE001 - 绑定失败时工具会拒绝，不拖垮整轮
            question_token = None
            logging.getLogger(__name__).warning(
                "question runtime set failed", exc_info=True
            )
        try:
            result = await loop.run(plan.user_text, initial_messages=initial_messages)
            # Phase 3C：无论轮次随后走 persisted / paused / cancelled 哪条收口路径，
            # ctx.result 都先带上 turns 的最终结果事实（含 answers / segments /
            # final_delivery_status）。TURN_END 的 answers 校准与前端恢复都读它：
            # 暂停等待回答、用户取消已交付正文后仍然能按段显示已交付内容。
            if isinstance(getattr(result, "__dict__", None), dict):
                ctx.result = {"ok": True, "turn": dict(result.__dict__)}
            else:
                ctx.result = {"ok": True, "turn": {"final_content": getattr(result, "final_content", "")}}
            # Phase 3C：本轮是否已经交付过正式正文（取消 / 结束的持久化判定读它）。
            ctx.answer_delivered = bool(
                callable(getattr(loop, "has_live_delivery", None))
                and loop.has_live_delivery()
            ) or bool(self._delivered_answers_of(result))
            # 统一提问（契约 §6）：本轮因为一组问题暂停时，把事实写进 ctx
            # （persist 抑制正文、TURN_END 带 awaiting 事实都读它）。
            if bool(getattr(result, "paused_for_questions", False)):
                ctx.paused_for_questions = True
                ctx.question_group_id = str(
                    getattr(result, "question_group_id", "") or ""
                )
            # Phase 3C：loop 的活跃答案身份（续作后排游 / 新 topic）同步回 ctx。
            self._sync_answer_identity_from_loop(ctx)
            # 阶段三：board_wait_for_input 写出的问题由程序在本轮呈现一次，
            # 不让模型第二次生成同一问题；允许无回答时把问题当作本轮交付内容。
            if interactive_mode:
                try:
                    from agent.interactive import runtime as _runtime

                    questions = _runtime.take_delivered_questions()
                except Exception:  # noqa: BLE001
                    questions = []
                ctx.board_delivered_questions = questions
                if questions and not (getattr(result, "final_content", "") or "").strip():
                    result.final_content = "\n\n".join(
                        str(item.get("question") or "").strip()
                        for item in questions
                        if str(item.get("question") or "").strip()
                    )
            return result
        except Exception as exc:
            logging.getLogger(__name__).exception("turn failed")
            # 契约 3：错误文本先打码再截断（str(exc)[:N] 的旧写法会把消息末尾的
            # 注册密钥切成只剩前缀，打码器再也识别不到）。
            from agent.trace.redact import sanitize_error_text as _sanitize_err
            error_text = _sanitize_err(str(exc))
            await app.bus.publish(
                make_error(
                    "turn_failed",
                    f"本轮执行失败：{error_text[:160]}",
                    recoverable=True,
                    turn_id=ctx.turn_id,
                )
            )
            app.trace_store.finish(ctx.turn_id, "failed", error=error_text[:200])
            ctx.result = {"ok": False, "reason": "turn_failed"}
            # 终态 + ERROR 事件：ERROR 只说明「出错了」，结束 turn 的只有 TURN_END
            ctx.status = "failed"
            ctx.error = f"{type(exc).__name__}: {error_text[:160]}"
            # Phase 3C：异常前已正式交付的正文段：保存已交付部分并如实带 failed 状态 /
            # 逐段事实给 TURN_END（等待结果仍保持既有 turn_failed 形状）；保存失败走
            # 既有恢复记录，不再调用模型 / 不重复执行工具。
            failed_result = _failed_delivery_of(exc)
            if failed_result is not None and delivered_answers(failed_result):
                try:
                    with ctx.trace.phase("persistence"):
                        await self.persist(ctx, adapter, plan, failed_result)
                    ctx.final_content = (
                        getattr(ctx, "final_content", None)
                        or getattr(failed_result, "final_content", None)
                    )
                    ctx.delivered_turn_result = {
                        "final_delivery_status": "failed",
                        "cancelled": False,
                        "answers": list(getattr(failed_result, "answers", []) or []),
                        "segments": list(getattr(failed_result, "segments", []) or []),
                        "final_answer_id": getattr(failed_result, "final_answer_id", None),
                        "formal_answer": True,
                    }
                except Exception:  # noqa: BLE001 - 恢复记录已写；原失败仍优先返回
                    logging.getLogger(__name__).warning(
                        "failed-delivery persistence also failed", exc_info=True
                    )
                    await self._notify_recovery_inbox_changed(ctx)
            return None
        finally:
            # QIO 0.38 #15：媒体事实的写入时机 —— 只有**真的拿到过模型完成**才算
            # 「媒体进了请求」。model 调用在成功返回后才消耗一次迭代预算（见
            # core/loop.py 的 _account_usage → consume_iteration），所以
            # used_iterations > 0 就证明至少一次请求带着首条 user 消息（含媒体）
            # 真的打出去了；请求直接失败时模型一个字节都没收到，这里就不写「已送达」，
            # 也不发「已交付」事件。
            if int(getattr(getattr(loop, "budget", None), "used_iterations", 0) or 0) > 0:
                await self._record_media_facts(ctx, plan)
            ctx.loop = None
            if question_token is not None:
                try:
                    from agent.questions import runtime as _question_runtime

                    _question_runtime.reset_question_turn(question_token)
                except Exception:  # noqa: BLE001 - 清理失败不影响终态
                    logging.getLogger(__name__).warning(
                        "question runtime reset failed", exc_info=True
                    )
            if board_token is not None:
                try:
                    from agent.interactive import runtime as _runtime

                    _runtime.reset_board_turn(board_token)
                except Exception:  # noqa: BLE001 - 清理失败不影响终态
                    logging.getLogger(__name__).warning("board runtime reset failed", exc_info=True)


    async def _record_media_facts(self, ctx, plan: _Plan) -> None:
        """把本轮**真正放进模型请求**的媒体事实写进用户消息并实时通知前端。

        依据是 `plan.media_entries`（`materials.resolve_media` 对每一项媒体给出的
        诚实回执：交付了字节 / 抽了哪几帧 / 为什么没交付），而 `plan.media_parts`
        就是挂在首条 user 消息上的内容块 —— 两者同源，不会出现「请求里没有、
        事实里却说送达」。调用点已保证至少一次模型请求真的完成过。

        旁路纪律：消息还没进历史（理论上的早退轮）或写库失败就什么都不做；
        任何异常只告警，绝不挡住这一轮回答。
        """
        entries = list(getattr(plan, "media_entries", ()) or ())
        message_id = str(getattr(ctx, "user_message_id", "") or "")
        if not entries or not message_id:
            return
        try:
            from agent.interactive import message_media_facts

            # Phase 3C：case B 已交付正文后轮次绑定已指向目标话题，但原用户消息
            # （媒体实际附着的消息）仍属于原话题——媒体事实不得错挂到目标话题。
            marker = getattr(ctx, "topic_application_continuation", None)
            if isinstance(marker, dict) and marker.get("from_topic"):
                media_topic = str(marker.get("from_topic") or plan.topic or "")
            else:
                media_topic = str(
                    getattr(ctx, "bound_topic", None)
                    or getattr(ctx, "current_topic", None)
                    or plan.topic
                    or ""
                )
            await message_media_facts.record_for_turn(
                self.app.conn,
                message_id=message_id,
                turn_id=str(getattr(ctx, "turn_id", "") or ""),
                topic_id=media_topic,
                entries=entries,
            )
        except Exception:  # noqa: BLE001 - 媒体事实是旁路，绝不挡住这一轮
            logging.getLogger(__name__).warning("record media facts failed", exc_info=True)

    # -- 交付方式 / 提交通道（统一提问契约 §6 / §7）-------------------------

    def _effective_board_delivery(self, ctx) -> str:
        """本轮交付方式：plan / chat / execute（只按程序事实判断）。

        * 显式 plan / execute 直接采用：提交受理轮由受理入口写 plan，
          start_interactive_turn 写 execute；
        * 普通模式一律 chat；
        * 互动轮带提交绑定：以 board_submissions.delivery_kind 为权威
          （缺失按 plan —— 历史提交都是规划轮）；
        * 互动轮没有提交绑定（板上普通聊天）：chat。

        注意：board_submissions.delivery 列是**提交内容 JSON**（迁移 35），
        绝不是交付方式；交付方式只读 delivery_kind。
        """
        from agent.questions import models as question_models

        explicit = str(getattr(ctx, "board_delivery", "") or "").strip()
        if explicit in (
            question_models.DELIVERY_PLAN,
            question_models.DELIVERY_EXECUTE,
        ):
            return explicit
        if str(getattr(ctx, "mode", "normal")) != "interactive":
            return question_models.DELIVERY_CHAT
        submission_id = str(getattr(ctx, "board_submission_id", "") or "")
        if not submission_id:
            return question_models.DELIVERY_CHAT
        try:
            from agent.interactive import submission as _submission

            return _submission.submission_delivery_kind(self.app.conn, submission_id)
        except Exception as exc:  # noqa: BLE001 - 读不到时按规划轮（不发布正文更安全）
            import logging as _logging

            _logging.getLogger(__name__).warning(
                "read submission delivery_kind failed: %s", exc
            )
            return question_models.DELIVERY_PLAN

    # -- 话题申请：确认后的重绑定与上下文重装配（本轮契约 §2.3/§3.5）--------

    def _mode_rules_text(self, ctx, adapter, specs) -> str:
        """本轮模式规则（互动政策 / 适配器模式规则）。execute_loop 与话题重装配共用。"""
        if getattr(ctx, "mode", "normal") == "interactive":
            from agent import prompts as _prompts

            # 阶段三契约 §13.2：互动政策是主循环的模式规则（同一个 QIO，不是第二套模型）。
            mode_rules = (
                self.app.prompts_policy_text()
                if hasattr(self.app, "prompts_policy_text")
                else ""
            )
            if not mode_rules:
                mode_rules = _prompts.PROMPTS["INTERACTIVE_POLICY"]
            # 自动 / 手动重试轮：在基础互动政策后追加固定重试政策；不复制正文到别处。
            if bool(getattr(ctx, "board_retry", False)):
                retry_policy = _prompts.PROMPTS.get("INTERACTIVE_RETRY_POLICY", "")
                if retry_policy:
                    mode_rules = (
                        str(mode_rules).rstrip() + "\n\n" + retry_policy
                    ).strip()
            return str(mode_rules or "")
        mode_getter = getattr(adapter, "mode_rules_text", None)
        if not callable(mode_getter):
            return ""
        try:
            return str(mode_getter(specs) or "")
        except Exception:  # noqa: BLE001 - 模式规则失败不能挡住这一轮
            logging.getLogger(__name__).warning("mode rules failed", exc_info=True)
            return ""

    def _set_topic_phase(self, ctx, phase) -> None:
        """把本轮话题阶段同步给 ctx 与 AgentLoop 的阶段门（B 的 set_topic_phase）。

        bridge 在本轮构造时传入这个同步回调；真正调用发生在 loop.run 内，
        此时 ctx.loop 已就位。没有 loop（单元测试 / 旧路径）时只记在 ctx 上，
        不假装阶段门已经生效。
        """
        ctx.topic_phase = phase
        loop = getattr(ctx, "loop", None)
        setter = getattr(loop, "set_topic_phase", None)
        if callable(setter):
            setter(phase)
        self._sync_answer_identity_from_loop(ctx)

    @staticmethod
    def _sync_answer_identity_from_loop(ctx) -> None:
        """Phase 3C：loop 是当前逻辑答案身份（answer_id / topic_id / delivery_epoch）
        的活权威；在阶段切换点把事实同步回 ctx（续作后旧值不再代表活跃答案）。"""
        loop = getattr(ctx, "loop", None)
        if loop is None:
            return
        # 只在 loop 真正暴露了 Phase 3C 身份属性（新 loop）时才回写；旧 loop / 替身
        # 没有这些属性 → 保持 ctx 原值（不把 None 覆盖成 None）。
        for attr in ("answer_id", "topic_id", "delivery_epoch"):
            if not hasattr(loop, attr):
                continue
            value = getattr(loop, attr, None)
            if value is None or value == "":
                continue
            if attr == "topic_id":
                ctx.current_answer_topic_id = value
            else:
                setattr(ctx, attr, value)

    def _build_topic_application(self, ctx, adapter, plan: _Plan):
        """构造话题申请桥（Lead 冻结签名，C 实现）。

        set_phase 是同步回调：bridge 在等待确认 / 执行 / 上下文准备时调用，
        loop 据此决定本轮能否发布正式正文。桥构造失败不静默退化成语义直执行：
        没有桥时话题工具按普通工具走旧语义，会成为第二条语义路径（P1-01 禁止），
        所以初始化错误如实抛出，由本轮失败通道处理。
        """
        from agent.services.topic_application import TopicApplicationBridge

        return TopicApplicationBridge(
            self.app,
            ctx,
            adapter=adapter,
            plan=plan,
            rebind_turn=lambda topic_id: self.rebind_turn_to_topic(ctx, topic_id),
            rebuild_system=lambda topic_id: self.rebuild_system_after_topic_application(
                ctx, adapter, plan, topic_id
            ),
            set_phase=lambda phase: self._set_topic_phase(ctx, phase),
        )

    @staticmethod
    def _current_operation_id() -> str | None:
        """当前正在处理的话题操作 id（C 的 ContextVar；拿不到就 None）。"""
        try:
            from agent.services.topic_operation import current_operation

            operation = current_operation()
            return getattr(operation, "operation_id", None)
        except Exception:  # noqa: BLE001 - 身份只是恢复记录的附加事实
            return None

    async def rebind_turn_to_topic(self, ctx, topic_id: str) -> str:
        """用户确认换题/新建后、正式回答之前：把本轮提问与绑定迁到目标话题。

        与收尾的 _apply_tool_nav_rebind 是同一组事实，但发生在**正式回答之前**：
        之后装配的目标话题上下文、模型正式回答、以及落库的问答都在同一个话题里，
        不会出现「提问在旧话题、回答在新话题」或两个话题各存一份。

        P1-03：整个搬迁（片段落位 + 绑定改向 + 用户消息移动 + 绑定细化）在一个
        事务里完成，任何一步失败都整体回滚；重复调用是幂等的（已归属到目标话题时
        不再写任何一行，也不产生第二条用户消息）。
        """
        from agent.storage.db import transaction

        app = self.app
        turn_id = str(getattr(ctx, "turn_id", "") or "")
        target_topic = str(topic_id or "").strip()
        if not target_topic:
            raise RuntimeError("目标话题为空，不能改归属")
        binding = app.bindings.binding_for(turn_id)
        if binding is None:
            raise RuntimeError("本轮还没有绑定，不能改归属")
        if binding.write_state != "open":
            raise RuntimeError("本轮绑定已收尾，不能再改归属")
        previous_topic = binding.topic_id
        # ── Phase 3C 契约 §7：已交付正式正文后的话题切换（case B）──────────────
        # 正文已经交付给用户（loop.has_live_delivery() 为真，或本方法已经建立过
        # 关联续作标记）：正文是 append-only，旧话题的提问/回答/绑定一律保持原样；
        # 目标话题里建立新的逻辑答案身份（delivery_epoch + 1），不搬原用户消息、
        # 不复制旧历史 / 工具消息 / 记忆 / 附件。重建只做 system + 原请求文本。
        loop = getattr(ctx, "loop", None)
        marker = getattr(ctx, "topic_application_continuation", None)
        has_delivered = self._has_delivered_answer(ctx, loop)
        if isinstance(marker, dict) or (has_delivered and previous_topic != target_topic):
            return await self._rebind_delivered_topic_continuation(
                ctx,
                loop=loop,
                target_topic=target_topic,
                previous_topic=previous_topic,
                binding=binding,
                target_exists=app.topics.nodes.get_topic(target_topic) is not None,
            )
        # 幂等：重复确认 / 网络重放 / 超时重试不产生第二次搬迁。
        if previous_topic == target_topic:
            if getattr(ctx, "bound_fragment_id", None) is None and ctx.user_message_id:
                row = app.conn.execute(
                    "SELECT fragment_id FROM messages WHERE id = ?",
                    (ctx.user_message_id,),
                ).fetchone()
                actual_fragment = row["fragment_id"] if row is not None else None
                if actual_fragment:
                    ctx.bound_fragment_id = actual_fragment
            ctx.bound_topic = target_topic
            ctx.topic_application_rebound = True
            return target_topic
        if app.topics.nodes.get_topic(target_topic) is None:
            raise RuntimeError(f"目标话题不存在：{target_topic}")
        target_fragment_id: str
        with transaction(app.conn):
            target = app.fragments.get_or_create_open(target_topic)
            target_fragment_id = target.id
            app.bindings.rebind_topic_from_tool_nav(turn_id, target_topic)
            if ctx.user_message_id:
                # 只移动本轮这一条用户消息；其它历史/已排队消息不动。
                app.memory.move_message(
                    ctx.user_message_id, to_fragment_id=target_fragment_id
                )
            app.bindings.record_binding(
                turn_id,
                target_topic,
                fragment_id=target_fragment_id,
                intent_id=binding.intent_id,
                intent_version=getattr(ctx, "bound_intent_version", None),
            )
        ctx.bound_topic = target_topic
        ctx.bound_fragment_id = target_fragment_id
        ctx.topic_application_rebound = True
        if ctx.trace is not None:
            ctx.trace.write(
                "topic_application_rebind",
                f"{previous_topic} -> {target_topic}/{target_fragment_id}",
            )
        # 事务提交之后才广播：失败回滚时不能发出「已经导航」的假事件。
        # 旧申请/旧建议不能覆盖用户的新选择：锚点已由原工具写入，这里广播真实结果。
        await app._publish_anchor_event()
        return target_topic

    @staticmethod
    def _delivered_answers_of(result) -> list:
        try:
            return delivered_answers(result)
        except Exception:  # noqa: BLE001 - 读取事实失败按无交付处理（旧路径）
            return []

    @staticmethod
    def _has_delivered_answer(ctx, loop) -> bool:
        """本轮当前逻辑答案是否已有正式交付正文（只读事实，不猜正文）。

        依据：loop.has_live_delivery()（Phase 3C 新 loop）或 ctx 上已同步的事实。
        没有新 loop（旧替身 / 普通单答案轮）时退回旧行为（False）。
        """
        getter = getattr(loop, "has_live_delivery", None)
        if callable(getter):
            try:
                if bool(getter()):
                    return True
            except Exception:  # noqa: BLE001 - 读不到按旧路径（不阻止旧迁移）
                logging.getLogger(__name__).warning("has_live_delivery failed", exc_info=True)
        return bool(getattr(ctx, "answer_delivered", False))

    async def _rebind_delivered_topic_continuation(
        self,
        ctx,
        *,
        loop,
        target_topic: str,
        previous_topic: str,
        binding,
        target_exists: bool,
    ) -> str:
        """契约 §7 case B：旧答案留原话题；目标话题建立新的关联逻辑答案身份。

        * 不移动 ctx.user_message_id（原提问仍属于旧话题片段）；
        * 不把旧话题的已交付回答 / 工具消息 / 私有附件 / 记忆复制到目标话题；
        * 轮次绑定改向目标话题 + 目标开放片段（同一事务），记录 parent/continuation；
        * loop.begin_topic_continuation(target) 切换活跃 answer_id / topic_id /
          delivery_epoch（epoch 从 1 起，+1）；没有该方法（旧 loop / 替身）时仍写
          ctx.topic_application_continuation 标记，由 loop 的 _apply_topic_rebuilds 消费；
        * 幂等：同一目标重复调用不再递增 epoch，也不第二次写库。
        """
        from agent.core.answer_segments import continuation_answer_id
        from agent.core.turn import short_turn_id
        from agent.storage.db import transaction

        app = self.app
        turn_id = str(getattr(ctx, "turn_id", "") or "")
        marker = getattr(ctx, "topic_application_continuation", None)
        marker = dict(marker) if isinstance(marker, dict) else None
        if marker is not None and str(marker.get("target_topic") or "") == target_topic:
            # 重放 / 已建立续作：保持原身份事实（不 +1 epoch、不搬旧消息）。
            if binding.topic_id != target_topic:
                # 绑定之前没改成功（例如上一事务前失败）：只补绑定，不重新发身份。
                if not target_exists:
                    raise RuntimeError(f"目标话题不存在：{target_topic}")
                with transaction(app.conn):
                    target = app.fragments.get_or_create_open(target_topic)
                    app.bindings.rebind_topic_from_tool_nav(turn_id, target_topic)
                    app.bindings.record_binding(
                        turn_id,
                        target_topic,
                        fragment_id=target.id,
                        intent_id=binding.intent_id,
                        intent_version=getattr(ctx, "bound_intent_version", None),
                    )
                ctx.bound_topic = target_topic
                ctx.bound_fragment_id = target.id
            ctx.topic_application_rebound = True
            return target_topic
        if not target_exists:
            raise RuntimeError(f"目标话题不存在：{target_topic}")
        old_answer_id = str(getattr(ctx, "answer_id", "") or "")
        if not old_answer_id:
            old_answer_id = f"ans_{short_turn_id(turn_id)}"
        try:
            old_epoch = int(getattr(ctx, "delivery_epoch", 1) or 1)
        except (TypeError, ValueError):
            old_epoch = 1
        new_epoch = old_epoch + 1
        new_answer_id = continuation_answer_id(short_turn_id(turn_id), new_epoch)
        # 1) 目标话题的开放片段（不创建重复消息、不移动原用户消息）。
        with transaction(app.conn):
            target = app.fragments.get_or_create_open(target_topic)
            target_fragment_id = target.id
            app.bindings.rebind_topic_from_tool_nav(turn_id, target_topic)
            app.bindings.record_binding(
                turn_id,
                target_topic,
                fragment_id=target_fragment_id,
                intent_id=binding.intent_id,
                intent_version=getattr(ctx, "bound_intent_version", None),
            )
        # 2) 切换到新的逻辑答案身份。loop 的 begin_topic_continuation 是权威
        # （它归档旧答案并切 answer_id/topic_id/delivery_epoch）；旧 loop 替身没有
        # 这个方法时保持 ctx 字段，由 loop 的重建步骤消费 marker。
        begin = getattr(loop, "begin_topic_continuation", None)
        if callable(begin):
            returned = begin(target_topic)
            if hasattr(returned, "__await__"):
                returned = await returned
            if isinstance(returned, str) and returned:
                new_answer_id = returned
            loop_epoch = getattr(loop, "delivery_epoch", None)
            if isinstance(loop_epoch, int) and loop_epoch > 0:
                new_epoch = loop_epoch
            loop_answer = getattr(loop, "answer_id", None)
            if isinstance(loop_answer, str) and loop_answer:
                new_answer_id = loop_answer
        continuation = {
            "from_topic": previous_topic,
            "source_answer_id": old_answer_id,
            "parent_answer_id": old_answer_id,
            "answer_id": new_answer_id,
            "delivery_epoch": new_epoch,
            "target_topic": target_topic,
            "fragment_id": target_fragment_id,
        }
        ctx.topic_application_continuation = dict(continuation)
        ctx.bound_topic = target_topic
        ctx.bound_fragment_id = target_fragment_id
        ctx.topic_application_rebound = True
        ctx.answer_id = new_answer_id
        ctx.delivery_epoch = new_epoch
        ctx.current_answer_topic_id = target_topic
        # 3) 续作来源 / 父答案的持久事实（重启恢复读它；不复制正文或历史）。
        store = getattr(ctx, "answer_store", None)
        if store is not None:
            try:
                await store.mark_continuation(
                    turn_id=turn_id,
                    target_answer_id=new_answer_id,
                    target_topic_id=target_topic,
                    source_answer_id=old_answer_id,
                    epoch=new_epoch,
                    from_topic_id=previous_topic,
                )
            except Exception:  # noqa: BLE001 - 续作元数据旁路失败不影响已建立的归属
                logging.getLogger(__name__).warning(
                    "answer_store.mark_continuation failed", exc_info=True
                )
        if getattr(ctx, "trace", None) is not None:
            ctx.trace.write(
                "topic_application_continuation",
                f"{previous_topic}:{old_answer_id} -> {target_topic}:{new_answer_id}"
                f"@e{new_epoch}/{target_fragment_id}",
            )
        return target_topic

    async def repair_topic_ownership(
        self, *, turn_id: str, topic_id: str, user_message_id: str | None = None
    ) -> str:
        """F06 恢复：只修归属（先修归属 → 再装配上下文 → 再回答 的第一步）。

        由恢复入口在记录 failed_stage=="ownership" 时调用：
        * 不重跑已经成功的 create/switch（话题本身已经真实存在）；
        * 不复制用户消息（只把**本轮这一条**原消息搬到目标话题片段）；
        * 不重开已封存片段、不新建重复轮次、不推进导航版本；
        * 幂等：已经归属目标话题时不写任何一行。

        归属修好后由调用方继续装配目标上下文并生成回答（见
        prepare_topic_answer_messages）。失败如实 raise，记录保持可恢复。
        """
        from agent.storage.db import transaction

        app = self.app
        turn = str(turn_id or "").strip()
        target = str(topic_id or "").strip()
        if not turn or not target:
            raise RuntimeError("归属恢复参数不完整（turn_id/topic_id 必填）")
        if app.topics.nodes.get_topic(target) is None:
            raise RuntimeError(f"目标话题不存在：{target}")
        binding = app.bindings.binding_for(turn)
        if binding is None:
            raise RuntimeError("本轮没有绑定，不能修复归属")
        if binding.topic_id == target and binding.fragment_id:
            return target  # 已修好：重复恢复不写任何一行
        repairer = getattr(app.bindings, "rebind_topic_from_recovery", None)
        if not callable(repairer):
            raise RuntimeError(
                "没有可用的归属恢复入口（TurnBindingService.rebind_topic_from_recovery）"
            )
        user_message = str(user_message_id or "").strip() or None
        with transaction(app.conn):
            target_fragment = app.fragments.get_or_create_open(target)
            repairer(turn, target)
            if user_message:
                row = app.conn.execute(
                    "SELECT turn_id FROM messages WHERE id = ?", (user_message,)
                ).fetchone()
                if row is None:
                    raise RuntimeError(f"本轮用户消息不存在：{user_message}")
                if str(row["turn_id"] or "") not in ("", turn):
                    raise RuntimeError("恢复参数与本轮用户消息不一致（不搬动别的轮次）")
                app.memory.move_message(user_message, to_fragment_id=target_fragment.id)
            app.bindings.record_binding(
                turn,
                target,
                fragment_id=target_fragment.id,
                intent_id=getattr(binding, "intent_id", None),
                intent_version=getattr(binding, "intent_version", None),
            )
        await app._publish_anchor_event()
        return target

    def _topic_specs(self, *, interactive: bool) -> list:
        return [
            spec
            for spec in _specs_or_empty(self.app.registry)
            if interactive or not str(getattr(spec, "name", "")).startswith("board_")
        ]

    async def rebuild_system_after_topic_application(
        self, ctx, adapter, plan: _Plan, topic_id: str
    ) -> str:
        """换题成功后重新装配目标话题上下文，返回给主循环替换的 system 正文。

        不能继续用切换前那套旧上下文：这里是**目标话题**的检索/短期记忆/实体卡/
        焦点位置重新装配；原话题全部历史不会自动复制进新话题。

        P1-03：失败（异常 / 空结果 / 空 system）必须**抛结构化失败**
        （B 的 TopicContextPrepareError：stage=context_prepare + topic_id +
        operation_id），不得 warn 后返回旧 system；由 B 的 loop 进入
        RECOVERABLE_FAILURE 并写恢复记录。本方法只读，抛错前不改 system/messages。
        """
        from agent.core.message_assembly import render_system
        from agent.graph.anchors import AnchorService
        from agent.services.affinity import related_topics
        from agent.trace.redact import sanitize_error_text as _sanitize

        app = self.app
        target = str(topic_id or "").strip()
        turn_id = str(getattr(ctx, "turn_id", "") or "") or None
        operation_id = self._current_operation_id()
        try:
            if not target:
                raise ValueError("目标话题为空")
            node = app.topics.nodes.get_topic(target)
            if node is None:
                raise ValueError(f"目标话题不存在：{target}")
            topic_name = node.name
            fragment_id = getattr(ctx, "bound_fragment_id", None)
            # Phase 3C（契约 §7 case B）：已交付正文后的关联续作——目标话题上下文
            # 只装本话题自己的事实；未交付正文（case A）的旧路径不变（exclude 原消息）。
            marker = getattr(ctx, "topic_application_continuation", None)
            continuation = (
                isinstance(marker, dict)
                and str(marker.get("target_topic") or "") == target
                and bool(marker.get("answer_id"))
            )
            exclude_message_id = (
                marker.get("target_message_id") if continuation else ctx.user_message_id
            )
            focus_fragment = AnchorService(app.conn).focus_fragment(target)
            pivot = TopicPrediction(
                main_topic_id=target,
                backend_used=getattr(plan.prediction, "backend_used", "rules"),
            )
            blocks, _payload, _needs = await self._assemble_context(
                app,
                adapter,
                ctx,
                message=ctx.message,
                topic=target,
                aux_topic_ids=related_topics(app.conn, target, top_n=2),
                fragment_id=fragment_id,
                focus_fragment_id=focus_fragment,
                exclude_message_id=exclude_message_id,
                new_topic_candidate=False,
                reason="",
                short_term=app._short_term_items(
                    target,
                    exclude_message_id=exclude_message_id,
                    fragment_id=fragment_id,
                ),
                topic_note=app._topic_note(target, pivot),
                focus_block=app._focus_block(target, focus_fragment)
                if focus_fragment
                else "",
                focus_item_id=focus_fragment,
                entity_cards=[],
            )
            if not blocks:
                raise RuntimeError("目标话题上下文装配结果为空")
            interactive_mode = getattr(ctx, "mode", "normal") == "interactive"
            specs = self._topic_specs(interactive=interactive_mode)
            if continuation:
                extra = [
                    f"用户已确认把本轮转到话题「{topic_name}」（{target}）。"
                    "此前已正式交付的正文保留在原话题。本消息是在目标话题中经用户确认"
                    "建立的关联续作，只携带完成请求所必需的信息；请基于目标话题的上下文"
                    "与真实工具结果生成新的正式正文，不要再申请切换/新建，也不要把尚未"
                    "发生的操作说成已完成；未获得的信息不要假设。"
                ]
            else:
                extra = [
                    f"用户已确认把本轮转到话题「{topic_name}」（{target}）。"
                    "请基于重新装配的目标话题上下文继续回答用户最初的问题；"
                    "不要再申请切换/新建，也不要把尚未发生的操作说成已完成。"
                ]
            system = render_system(
                mode_rules=self._mode_rules_text(ctx, adapter, specs),
                blocks=blocks,
                extra_sections=extra,
            )
            if not str(system or "").strip():
                raise RuntimeError("目标话题 system 为空")
            return system
        except TopicContextPrepareError:
            raise
        except Exception as exc:  # noqa: BLE001 - 失败必须显式上报，不能返回旧 system
            detail = _sanitize(str(exc))[:300]
            if getattr(ctx, "trace", None) is not None:
                ctx.trace.write(
                    "topic_context_rebuild_failed", f"{target or '?'}: {detail}"
                )
            error = TopicContextPrepareError(
                detail,
                operation_id=operation_id,
                topic_id=target or None,
            )
            # turn_id 是附加诊断事实（B 的 as_dict 只含 stage/operation_id/topic_id/detail）。
            error.turn_id = turn_id
            raise error from exc

    async def prepare_topic_answer_messages(
        self, *, turn_id: str, topic_id: str, user_message_id: str
    ) -> list[ChatMessage]:
        """恢复入口：为目标话题装配「只生成回答」的初始消息（P1-03）。

        只读：不写库、不发事件、不新建用户消息、不重跑话题工具，也**不复制**
        原话题全部历史。system 用目标话题重新装配的上下文；messages 只有
        system + 本轮原始 user 消息（媒体 / 附件事实按本轮真实绑定尽力恢复）。

        失败 raise TopicContextPrepareError（stage=context_prepare），
        由 B 的恢复入口如实写恢复记录，不得回落到旧上下文回答。
        """
        from agent.adapters.base import AudioPart, ImagePart, VideoPart
        from agent.core.message_assembly import MediaParts, build_initial_messages
        from agent.graph.anchors import AnchorService
        from agent.services.affinity import related_topics
        from agent.trace.redact import sanitize_error_text as _sanitize

        app = self.app
        turn = str(turn_id or "").strip()
        target = str(topic_id or "").strip()
        message_id = str(user_message_id or "").strip()
        operation_id = self._current_operation_id()
        try:
            if not turn or not target or not message_id:
                raise ValueError("恢复参数不完整（turn_id/topic_id/user_message_id 必填）")
            node = app.topics.nodes.get_topic(target)
            if node is None:
                raise ValueError(f"目标话题不存在：{target}")
            topic_name = node.name
            row = app.conn.execute(
                "SELECT content, role FROM messages WHERE id = ?", (message_id,)
            ).fetchone()
            if row is None:
                raise ValueError(f"本轮用户消息不存在：{message_id}")
            if str(row["role"]) != "user":
                raise ValueError(f"消息 {message_id} 不是用户消息")
            user_text = str(row["content"] or "")
            adapter = await app.build_adapter()
            if adapter is None:
                raise RuntimeError("模型凭据不可用，无法装配回答上下文")
            # 归属可能已经迁移，也可能迁移失败：只有属于目标话题的片段才作为
            # 「路径前提」；否则按目标话题当前上下文装配（不猜）。
            binding = app.bindings.binding_for(turn)
            fragment_id = None
            if binding is not None and binding.topic_id == target:
                fragment_id = binding.fragment_id
            focus_fragment = AnchorService(app.conn).focus_fragment(target)
            pivot = TopicPrediction(main_topic_id=target, backend_used="rules")
            blocks, _payload, _needs = await self._assemble_context(
                app,
                adapter,
                None,
                message=user_text,
                topic=target,
                aux_topic_ids=related_topics(app.conn, target, top_n=2),
                fragment_id=fragment_id,
                focus_fragment_id=focus_fragment,
                exclude_message_id=message_id,
                new_topic_candidate=False,
                reason="",
                short_term=app._short_term_items(
                    target, exclude_message_id=message_id, fragment_id=fragment_id
                ),
                topic_note=app._topic_note(target, pivot),
                focus_block=app._focus_block(target, focus_fragment)
                if focus_fragment
                else "",
                focus_item_id=focus_fragment,
                entity_cards=[],
            )
            if not blocks:
                raise RuntimeError("目标话题上下文装配结果为空")
            # 附件事实（只读事实表；授权仍是 W1 网关的唯一裁决）。
            read_grants: dict = {"allowed": [], "denied": [], "degraded": False}
            try:
                from agent.services import attachment_access as _attachment_access

                read_grants = await app.authorize_attachment_reads_for_turn(turn)
                _attachment_access.set_read_grants(read_grants.get("allowed") or [])
            except Exception:  # noqa: BLE001 - 授权失败按本轮没有材料授权处理
                logging.getLogger(__name__).warning(
                    "recovery attachment read authorization failed", exc_info=True
                )
            attachment_block: dict = {}
            try:
                note = app.attachment_turn_note(turn)
            except Exception:  # noqa: BLE001 - 附件事实是旁路
                note = ""
            try:
                materials = app.attachment_materials_facts(turn)
            except Exception:  # noqa: BLE001 - 附件事实是旁路
                materials = []
            if note:
                attachment_block["note"] = str(note).strip()
            if materials:
                attachment_block["materials"] = materials
            denied_materials = list(read_grants.get("denied") or [])
            if denied_materials:
                attachment_block["read_denied"] = denied_materials
                attachment_block["read_denied_note"] = (
                    "这些附件本轮没有读取授权或源文件不可用：不要声称读过其内容"
                )
            if attachment_block:
                from agent.core.message_assembly import ContextBlock

                blocks.append(ContextBlock("attachments", attachment_block))
            # 本轮媒体材料：从本轮的持久化候选尽力恢复（失败按没有媒体处理，
            # 不伪造「已读到」）。
            media_parts: list[Any] = []
            collector = getattr(app, "media_materials_for_turn", None)
            resolver = getattr(app, "resolve_media_materials", None)
            if callable(collector) and callable(resolver):
                try:
                    collected = collector(turn, adapter)
                    candidates = list(collected.get("candidates") or [])
                    if candidates:
                        resolved = await asyncio.to_thread(
                            resolver, candidates, turn_id=turn, adapter=adapter
                        )
                        media_parts = list(resolved.get("parts") or [])
                except Exception:  # noqa: BLE001 - 媒体恢复失败不阻断回答
                    logging.getLogger(__name__).warning(
                        "recovery media materials failed", exc_info=True
                    )
                    media_parts = []
                finally:
                    from agent.services.media import cleanup_media

                    work_root = Path(app.settings.data_dir) / "tmp" / f"media-{turn}"
                    cleanup_media(work_root)
            specs = self._topic_specs(interactive=False)
            extra = [
                f"本轮已经转到话题「{topic_name}」（{target}）。请基于重新装配的"
                "目标话题上下文回答用户最初的问题；不要再申请切换/新建，"
                "也不要把尚未发生的操作说成已完成。"
            ]
            return build_initial_messages(
                user_text=user_text,
                media=MediaParts(
                    images=tuple(
                        part for part in media_parts if isinstance(part, ImagePart)
                    ),
                    audios=tuple(
                        part for part in media_parts if isinstance(part, AudioPart)
                    ),
                    videos=tuple(
                        part for part in media_parts if isinstance(part, VideoPart)
                    ),
                ),
                mode_rules=self._mode_rules_text(None, adapter, specs),
                blocks=blocks,
                extra_sections=extra,
            )
        except TopicContextPrepareError:
            raise
        except Exception as exc:  # noqa: BLE001 - 恢复入口必须得到明确失败
            detail = _sanitize(str(exc))[:300]
            error = TopicContextPrepareError(
                detail,
                operation_id=operation_id,
                topic_id=target or None,
            )
            error.turn_id = turn or None
            raise error from exc

    async def persist(self, ctx, adapter, plan: _Plan, result) -> str:
        app = self.app
        # 阶段 1：回答写进**本轮绑定的**话题 / 片段，不再看「此刻的 Anchor」。
        # 旧实现会在这里把已经提交的用户消息搬到当前 Anchor 所在的话题，
        # 于是「回复在跑、用户改了导航」会把这一轮拆家。
        #
        # 唯一的例外是本轮**工具**自己换的话题（阶段 1 的缺口）：那种情况下
        # 整轮跟着走，判定与落实见 _apply_tool_nav_rebind。用户导航不会登记，
        # 所以「回复在跑、用户改导航」的保证一点没动。
        tool_nav_topic = take_tool_navigation(ctx.turn_id)
        if tool_nav_topic:
            self._apply_tool_nav_rebind(ctx, tool_nav_topic)
        final_topic = getattr(ctx, "bound_topic", None) or plan.topic
        if final_topic != plan.topic:
            # 只记录，不搬动：绑定的归属优先
            ctx.trace.write("bound_topic", f"{final_topic} (context={plan.topic})")
        # 阶段三契约 §13.3 + P1-02 输出边界：
        # * 互动轮允许不回复（已保存意图 / 已记录等待）；
        # * 话题阶段门下没有正式回答的轮次（result.formal_answer=False：决策未定 /
        #   等待确认 / 执行中 / 上下文准备中 / 可恢复失败）不得写空助手消息，
        #   也不得把过程说明当正式回答落库。
        # B 的 TurnResult 新增 formal_answer 字段；字段不存在时按旧行为（True）处理。
        formal_answer = bool(getattr(result, "formal_answer", True))
        # 统一提问暂停（契约 §6）与规划交付限制（契约 §7）：
        # * 暂停轮不落正式回答（用户看到的只有弹窗，回答交给续作轮）；
        # * 成功提问 / 成功提案的规划轮正文已被 loop 丢弃，这里同样不落库 ——
        #   两处同时抑制，刷新历史也读不到正文。
        paused_for_questions = bool(getattr(result, "paused_for_questions", False))
        delivery_body_suppressed = bool(
            getattr(result, "delivery_body_suppressed", False)
        )
        # Phase 3C（契约 §3 / §6）：一个轮次可以有多个逻辑答案（只有「批准的话题切换
        # 续作」会开新身份）；每个有已交付正文的答案各自落成一条 assistant 消息，
        # 主答案沿用原 answer_key（user_message_id），续作答案用 operation_id=answer_id。
        # 旧调用方 / 旧结果没有 answers 字段 → 单答案（final_content）旧路径不变。
        raw_answers = getattr(result, "answers", None)
        answers = delivered_answers(result)
        if raw_answers is not None or answers:
            # TurnResult 带 answers（即使为空）：以 answers 为准。answerless / 被 gates
            # 整段丢弃的答案没有任何已交付正文，不落任何正文。
            save_entries = save_plan_for_answers(
                str(ctx.turn_id or ""),
                user_message_id=getattr(ctx, "user_message_id", None),
                answers=answers,
                default_topic_id=final_topic,
            )
            final_answer_text = "\n\n".join(
                str(a.get("content") or "") for a in answers
            ) if answers else ""
        else:
            final_answer_text = getattr(result, "final_content", "") or ""
            save_entries = [
                {
                    "answer": None,
                    "answer_id": None,
                    "continuation": False,
                    "answer_key": answer_key_for(
                        str(ctx.turn_id or ""),
                        user_message_id=getattr(ctx, "user_message_id", None),
                    ),
                    "user_message_id": getattr(ctx, "user_message_id", None),
                    "topic_id": final_topic,
                    "content": final_answer_text,
                }
            ] if str(final_answer_text).strip() else []
        # 规划轮 delivery_body_suppressed：loop 已整段丢弃正文，不交付任何 answers；
        # 即使结果里意外带正文也绝不落库（既有门禁优先）。
        if delivery_body_suppressed:
            save_entries = []
        interactive_no_reply = (
            getattr(ctx, "mode", "normal") == "interactive"
            and not final_answer_text.strip()
            and not save_entries
        )
        # 可保存条件：
        # * 普通轮：formal_answer（有已交付正文）→ 保存每个逻辑答案；
        # * 暂停提问（ask_user）：已交付的 answers 仍要保存（A 的正文已送达用户），
        #   只有没有正文的旧式暂停才跳过（既有 question_paused trace 仍记录）；
        # * 没有任何已交付正文 → 旧门禁跳过，绝不写空 assistant 消息。
        has_saveable = bool(save_entries) and (
            bool(answers) or (not paused_for_questions and formal_answer)
        )
        skip_reason: str | None = None
        if delivery_body_suppressed:
            skip_reason = "delivery_body_suppressed"
        elif not has_saveable:
            if paused_for_questions:
                skip_reason = "question_paused"
            elif interactive_no_reply:
                skip_reason = "interactive_no_reply"
            else:
                skip_reason = "no_formal_answer"
        elif paused_for_questions:
            # 已交付 answers 的暂停轮：保存正文，同时保留既有暂停 trace 标签。
            ctx.trace.write("messages", "question_paused")
        if skip_reason is not None or not save_entries:
            ctx.final_verification = None
            ctx.position_fragment_id = self._position_fragment_for_skip(ctx)
            app.bindings.mark_write_closed(ctx.turn_id)
            ctx.trace.write("messages", skip_reason or "no_formal_answer")
            return final_topic
        # R17-A（契约 §2.5）+ Phase 3C：每个逻辑答案走同一个 save_normal_answer
        # （answer_key 身份 / 唯一性 / 共享暂存收口都在它内部）。按创建顺序主答案先存。
        saved_ids: list[str] = []
        for index, entry in enumerate(save_entries):
            is_continuation = bool(entry.get("continuation")) and bool(entry.get("answer_id"))
            topic_for_answer = str(entry.get("topic_id") or final_topic or "")
            key = str(entry.get("answer_key") or "")
            saved = None
            try:
                fragment_for_answer = self._fragment_for_answer(
                    ctx,
                    entry=entry,
                    topic_id=topic_for_answer,
                    final_topic=final_topic,
                )
                raw_facts = verification_raw(result) if index == len(save_entries) - 1 else None
                # Phase 3C R3: persist compact segment metadata (identity / exact
                # char ranges on the final saved merged body / status) and the real
                # business delivery status (NOT staging `answered`).  Earlier
                # logical answers (topic-switch continuations) keep their own
                # status; the last entry carries the turn's final delivery fact.
                entry_answer = entry.get("answer")
                is_last_entry = index == len(save_entries) - 1
                entry_delivery_status = None
                answer_metadata = None
                if isinstance(entry_answer, dict):
                    entry_status = str(entry_answer.get("status") or "")
                    if is_last_entry:
                        entry_delivery_status = (
                            str(getattr(result, "final_delivery_status", "") or "")
                            or entry_status
                            or "complete"
                        )
                    elif entry_status in ("stopped", "failed", "interrupted", "paused"):
                        entry_delivery_status = entry_status
                    else:
                        entry_delivery_status = "complete"
                    from agent.services.answer_segments import build_saved_answer_metadata

                    answer_metadata = build_saved_answer_metadata(
                        entry_answer,
                        content=str(entry.get("content") or ""),
                        delivery_status=entry_delivery_status,
                        default_topic_id=str(topic_for_answer or ""),
                        default_answer_id=str(entry.get("answer_id") or ""),
                    )
                saved = save_normal_answer(
                    app,
                    topic_id=topic_for_answer,
                    turn_id=ctx.turn_id,
                    user_message_id=entry.get("user_message_id"),
                    content=entry.get("content") or "",
                    content_type="text",
                    model=adapter.model,
                    raw=raw_facts,
                    fragment_id=fragment_for_answer,
                    cross_topic_fragment=bool(fragment_for_answer),
                    answer_key=key,
                    delivery_status=entry_delivery_status,
                    answer_metadata=answer_metadata,
                )
            except Exception:
                # R19-B（契约 §2.2）：save_normal_answer 已在已提交事务里写好该逻辑答案的
                # 共享暂存 + pending 恢复记录（按 key）；这里只在查得到时通知前端刷新。
                # 已保存的前序答案保持已落库（append-only，不回滚），本轮照旧抛出原异常。
                await self._notify_recovery_inbox_changed(ctx, answer_key=key or None)
                raise
            assistant_msg_id = str(saved["answer_id"])
            saved_ids.append(assistant_msg_id)
            ctx.trace.write("messages", assistant_msg_id)
            if isinstance(entry.get("answer"), dict):
                entry["answer"]["message_id"] = assistant_msg_id
                entry["answer"]["saved_answer_key"] = str(saved.get("answer_key") or key)
            if is_continuation:
                ctx.saved_answer_ids = list(saved_ids)
                continue
        # 主答案 / 最后保存的答案绑定到 ctx（旧调用方兼容：ctx.final_content = 最后答案）。
        last_entry = save_entries[-1]
        last_saved_id = saved_ids[-1] if saved_ids else ""
        ctx.final_content = str(last_entry.get("content") or result.final_content or "")
        # 兼容字段：最终保存的回答片段（即「当前位置」），续作答案用目标话题片段。
        ctx.final_verification = getattr(result, "verification", None)
        app.bindings.mark_write_closed(ctx.turn_id)
        row = app.conn.execute(
            "SELECT fragment_id FROM messages WHERE id = ?", (last_saved_id,)
        ).fetchone()
        ctx.position_fragment_id = row["fragment_id"] if row is not None else None
        ctx.saved_answer_message_ids = list(saved_ids)
        return final_topic

    def _position_fragment_for_skip(self, ctx) -> str | None:
        """旧跳过路径的片段事实（原用户消息所在片段；缺失时退回本轮绑定片段）。"""
        app = self.app
        row = None
        if getattr(ctx, "user_message_id", None):
            row = app.conn.execute(
                "SELECT fragment_id FROM messages WHERE id = ?",
                (ctx.user_message_id,),
            ).fetchone()
        return row["fragment_id"] if row is not None else getattr(ctx, "bound_fragment_id", None)

    def _fragment_for_answer(self, ctx, *, entry, topic_id: str, final_topic: str) -> str | None:
        """已交付逻辑答案最终属于哪个片段（只读，不搬任何行）。

        * 主答案 / 旧单答案：原用户消息所在片段（仍是该答案的话题片段）；
        * 续作答案（新身份）：目标话题的绑定片段 / 目标片段。
        返回不存在或不属于 topic_id 时返回 None，由 save_normal_answer / memory 的归属
        校验如实拒绝（不猜归属）。"""
        app = self.app
        answer = entry.get("answer")
        explicit = None
        if isinstance(answer, dict):
            explicit = answer.get("fragment_id")
        if not explicit and not entry.get("continuation"):
            if str(getattr(ctx, "bound_topic", "") or "") == str(topic_id or ""):
                explicit = getattr(ctx, "bound_fragment_id", None)
        if explicit:
            frow = app.conn.execute(
                "SELECT topic_id FROM fragments WHERE id = ?", (str(explicit),)
            ).fetchone()
            if frow is None or str(frow["topic_id"]) != str(topic_id or ""):
                explicit = None
        return _answer_fragment_id(
            app.conn,
            turn_id=str(getattr(ctx, "turn_id", "") or ""),
            user_message_id=entry.get("user_message_id"),
            topic_id=str(topic_id or ""),
            answer_key=str(entry.get("answer_key") or ""),
            explicit_fragment_id=explicit,
        )

    async def _notify_recovery_inbox_changed(self, ctx, *, answer_key: str | None = None) -> None:
        """保存失败后通知前端刷新恢复清单（事件只表示「可能变了」）。

        只在按 answer_key 查到**已提交** pending 记录时发布；查不到（暂存 / 记录
        没写成功、被另一活跃执行者持有）就不发 —— 绝不伪造「清单已变化」的事实。
        Phase 3C：answer_key 可由调用方显式传入（续作答案用 operation_id=answer_id），
        缺省仍按本轮原始用户消息推导（旧行为不变）。
        事件不是清单权威：前端收到后仍走既有 GET /api/recovery/records。
        """
        try:
            key = str(answer_key or "").strip() or answer_key_for(
                str(getattr(ctx, "turn_id", "") or ""),
                user_message_id=getattr(ctx, "user_message_id", None),
            )
            record = find_pending_by_answer_key(self.app, key)
            if record is None:
                return
            await self.app.bus.publish(
                make_event(
                    EventType.RECOVERY_INBOX_CHANGED,
                    {
                        "record_id": str(record.get("record_id") or ""),
                        "turn_id": str(
                            record.get("turn_id") or getattr(ctx, "turn_id", "") or ""
                        ),
                        "topic_id": str(record.get("topic_id") or ""),
                        "kind": str(record.get("kind") or RECOVERY_KIND),
                        "failed_stage": str(record.get("failed_stage") or "answer"),
                        "action": ACTION_RETRY_ANSWER,
                    },
                )
            )
        except Exception:  # noqa: BLE001 - 通知任何异常都不得掩盖原异常
            logging.getLogger(__name__).warning(
                "RECOVERY_INBOX_CHANGED 通知失败（原异常优先抛出）", exc_info=True
            )

    def _finish_interactive_turn(self, ctx, *, failed: bool = False) -> None:
        """互动 Turn 收尾：释放意图执行认领、记录真实失败、由服务端安排自动重试。

        这里只依据程序事实（ctx.status / ctx.error / 意图行 / 重试表）：
        - 成功：只关闭已经 completed 的意图对应重试系列；
        - 失败：首次失败不占自动次数；最多三次自动尝试由本方法排下一轮；
        - 取消 / 用户停止 / 不可恢复原因：停止自动重试，只记录一次最终说明时间；
        - 主循环不可提交时如实把系列标为 stopped，不伪造已重试。
        """
        if getattr(ctx, "mode", "normal") != "interactive" or bool(getattr(ctx, "notify", False)):
            return
        board_id = str(getattr(ctx, "board_id", "") or "")
        if not board_id:
            return
        intent_ids = [str(item) for item in (getattr(ctx, "board_intent_ids", ()) or ()) if str(item)]
        status = str(getattr(ctx, "status", "") or "")
        error_text = str(getattr(ctx, "error", "") or "")
        cancelled = bool(getattr(ctx, "cancelled", False)) or status == "cancelled"
        turn_failed = bool(failed) or status in ("failed", "unavailable")
        reason = error_text or ("turn_cancelled" if cancelled else "turn_failed")
        try:
            from agent.interactive import intent_service as _intent_service
            from agent.interactive import submission as _submission

            conn = self.app.conn
            release_status = "cancelled" if cancelled else ("failed" if turn_failed else "done")
            _submission.release_intent_turns(
                conn,
                intent_ids=intent_ids,
                turn_id=str(getattr(ctx, "turn_id", "") or ""),
                status=release_status,
                reason=reason[:300],
            )
            if intent_ids and (cancelled or turn_failed):
                if cancelled:
                    # 用户停止不是临时故障：不自动重试，但保留一次最终事实。
                    for intent_id in intent_ids:
                        series = _intent_service.retry_state(conn, intent_id)
                        if series is not None:
                            _intent_service.release_retry(
                                conn,
                                series["series_id"],
                                status="stopped",
                                reason="user_stopped",
                            )
                else:
                    _intent_service.record_retry_failure(
                        conn,
                        board_id=board_id,
                        intent_ids=intent_ids,
                        reason=reason,
                        turn_id=str(getattr(ctx, "turn_id", "") or ""),
                        retryable=_intent_service.retry_reason_is_recoverable(reason),
                    )
                # 失败 / 取消轮里**已经真实应用**的写入必须对账（按 board_operations
                # 已应用项）：否则意图停在 running/paused，授权额度被已应用操作永久占住，
                # 之后每一轮都会被 scope_limit 挡住 —— 这就是「写已应用但轮次失败」的
                # 永久卡死。对账只记录真实事实，不重置额度、不伪造完成。
                self._reconcile_applied_writes(
                    conn, board_id=board_id, intent_ids=intent_ids, reason=reason
                )
            elif intent_ids:
                # 成功轮也必须对账「已应用写入但没收口」的意图：模型本轮没有调用
                # finish_intent（真实故障 2026-12-10：想 finish 但猜错 operation_key 被
                # 拒，写又被额度挡住）时，意图会永远停在 approved —— 前端如实显示
                # 「已确认（等待执行）」，已生成的结果卡与意图卡/详情同时存在，用户再点
                # 确认只会重复一轮。对账把它改成 partially_completed 并写明「本轮已结束、
                # 尚未收口」，不伪造完成、不重置额度。
                self._reconcile_applied_writes(
                    conn,
                    board_id=board_id,
                    intent_ids=intent_ids,
                    reason="turn_ended_without_completion",
                    progress_text=(
                        "本轮已结束，已应用 {applied} 项写入但还没有收口"
                        "（结果在板面上，可按账本 finish_intent）"
                    ),
                    only_statuses=("approved", "running"),
                )
                # 成功轮：只关闭真的 completed 的意图；failed / paused 仍保留重试系列。
                placeholders = ", ".join("?" for _ in intent_ids)
                rows = conn.execute(
                    # outcome 用于区分「模型本轮自己声明的 failed/partial」与「对账出来的未收口」：
                    # 前者是模型的最终判断，不再自动重试（否则同一个阻塞被反复烧轮）。
                    "SELECT id, status, outcome FROM board_intents WHERE id IN ("
                    + placeholders
                    + ")",
                    tuple(intent_ids),
                ).fetchall()
                completed = [str(row["id"]) for row in rows if str(row["status"]) == "completed"]
                if completed:
                    _intent_service.complete_retries_for_intents(conn, completed)
                # Turn 正常结束但意图没有 completed：不能让重试系列停在 running。
                # failed / partially_completed 记一次真实失败；其余非完成状态停止自动重试，
                # 由用户查看实际状态后再决定，不伪造完成。
                for row in rows:
                    intent_id = str(row["id"])
                    intent_status = str(row["status"])
                    if intent_id in completed:
                        continue
                    series = _intent_service.retry_state(conn, intent_id)
                    # 模型已声明的结论（outcome 非空）不再自动重试；只有对账出来的未收口
                    # （outcome 为空）才允许自动补一轮。
                    declared = str(row["outcome"] or "").strip()
                    retryable = not bool(declared)
                    if series is None:
                        if intent_status in ("failed", "partially_completed"):
                            _intent_service.record_retry_failure(
                                conn,
                                board_id=board_id,
                                intent_ids=[intent_id],
                                reason="turn_ended_without_completion",
                                turn_id=str(getattr(ctx, "turn_id", "") or ""),
                                retryable=retryable,
                            )
                        continue
                    if intent_status in ("failed", "partially_completed"):
                        _intent_service.record_retry_failure(
                            conn,
                            board_id=board_id,
                            intent_ids=[intent_id],
                            reason="turn_ended_without_completion",
                            turn_id=str(getattr(ctx, "turn_id", "") or ""),
                            retryable=retryable,
                        )
                    else:
                        _intent_service.release_retry(
                            conn,
                            str(series["series_id"]),
                            status="stopped",
                            reason="turn_ended_without_completion",
                        )
            # 服务端调度：每轮最多排一条自动重试，避免一次失败引发并发风暴。
            # 只调度本轮真正相关的意图：聊天型互动 Turn（没有 intent_ids）不得
            # 顺手触发整板其它工作的自动重试。
            candidates = _intent_service.pending_auto_retries(
                conn,
                board_id=board_id,
                intent_ids=intent_ids,
            )
            if not candidates:
                return
            series = candidates[0]
            claim = _intent_service.claim_auto_retry(conn, str(series["series_id"]))
            if not claim.get("ok"):
                return
            started = _submission.start_interactive_turn(
                conn,
                turn_submitter=lambda message, topic: self.app.turns.submit(message, topic),
                board_id=board_id,
                intent_ids=[str(series["intent_id"])],
                submission_id=str(series.get("submission_id") or ""),
                source="retry",
                resume=True,
                retry_series_id=str(series["series_id"]),
                retry_attempt=int(claim.get("attempt") or 1),
                retry_limit=int(claim.get("limit") or 3),
            )
            if started.get("ok") and started.get("turnId"):
                _intent_service.set_retry_turn(
                    conn, str(series["series_id"]), str(started["turnId"])
                )
            else:
                reason = str(started.get("reason") or "retry_turn_unavailable")
                # 主循环暂时不可用不是业务失败：放回 pending，不把剩余次数永久停掉。
                transient = any(
                    token in reason.lower()
                    for token in ("turn_unavailable", "temporarily", "暂时", "不可用")
                )
                _intent_service.release_retry(
                    conn,
                    str(series["series_id"]),
                    status="pending" if transient else "stopped",
                    reason=reason,
                )
        except Exception:  # noqa: BLE001 - 互动收尾失败不能吞掉主轮事实，只记日志
            logging.getLogger(__name__).warning(
                "finish interactive turn failed board=%s turn=%s",
                board_id,
                getattr(ctx, "turn_id", ""),
                exc_info=True,
            )


    def _reconcile_applied_writes(
        self,
        conn,
        *,
        board_id: str,
        intent_ids,
        reason: str,
        progress_text: str = "",
        only_statuses: tuple[str, ...] | None = None,
    ) -> None:
        """按 board_operations 已应用项对账失败 / 取消 / 成功未收口的意图（不重置额度）。

        对账语义见 intent_service.reconcile_applied_operations；这里只做逐条调用与
        失败告警 —— 对账是收尾旁路，失败不能吞掉主轮的真实终态。

        only_statuses 用于「成功轮」：只对账还在 approved / running 的意图（模型本轮
        没有调用 finish_intent），不覆盖模型已声明的 failed / partially_completed。
        """
        if not intent_ids:
            return
        try:
            from agent.interactive import intent_service as _intent_service
        except Exception:  # noqa: BLE001 - 模块未合入时没有可对账的账本
            return
        for intent_id in intent_ids:
            try:
                if only_statuses is not None:
                    row = conn.execute(
                        "SELECT status FROM board_intents WHERE id = ?", (str(intent_id),)
                    ).fetchone()
                    if row is None or str(row["status"]) not in only_statuses:
                        continue
                _intent_service.reconcile_applied_operations(
                    conn,
                    board_id=board_id,
                    intent_id=str(intent_id),
                    reason=reason,
                    progress_text=progress_text,
                )
            except Exception:  # noqa: BLE001 - 单条对账失败不影响其它意图/主轮事实
                logging.getLogger(__name__).warning(
                    "reconcile applied operations failed intent=%s", intent_id, exc_info=True
                )

    def _persist_interactive_state(self, ctx) -> None:
        """阶段三：把本轮互动结果持久化到提交等待 / 续作绑定。

        只调用 A 的公开函数；任何失败只告警，不改变已经产生的用户可见结果。
        """
        if getattr(ctx, "mode", "normal") != "interactive":
            return
        board_id = str(getattr(ctx, "board_id", "") or "")
        submission_id = str(getattr(ctx, "board_submission_id", "") or "")
        if not board_id:
            return
        app = self.app
        try:
            from agent.interactive import submission as submission_module
        except Exception:  # noqa: BLE001 - 模块未合入时保留已有进行中状态
            return
        resolved = tuple(getattr(ctx, "board_resolved_question_ids", ()) or ())
        if resolved and submission_id:
            resolver = getattr(submission_module, "resolve_waiting", None)
            if callable(resolver):
                try:
                    resolver(
                        app.conn,
                        board_id=board_id,
                        submission_id=submission_id,
                        question_ids=resolved,
                    )
                except Exception:  # noqa: BLE001
                    logging.getLogger(__name__).warning(
                        "resolve interactive waiting failed", exc_info=True
                    )
        questions = list(getattr(ctx, "board_delivered_questions", []) or [])
        if questions and submission_id:
            recorder = getattr(submission_module, "record_waiting", None)
            if callable(recorder):
                try:
                    first = questions[0]
                    recorder(
                        app.conn,
                        board_id=board_id,
                        submission_id=submission_id,
                        question=str(first.get("question") or ""),
                        missing_fields=list(first.get("missing_fields") or []),
                        turn_id=ctx.turn_id,
                    )
                except Exception:  # noqa: BLE001
                    logging.getLogger(__name__).warning(
                        "record interactive waiting failed", exc_info=True
                    )
        if submission_id:
            binder = getattr(submission_module, "bind_submission_turn", None)
            if callable(binder):
                try:
                    binder(
                        app.conn,
                        submission_id=submission_id,
                        turn_id=ctx.turn_id,
                        resume_state={"resume": bool(getattr(ctx, "board_resume", False))},
                    )
                except Exception:  # noqa: BLE001
                    logging.getLogger(__name__).warning(
                        "bind interactive submission turn failed", exc_info=True
                    )

    def _apply_tool_nav_rebind(self, ctx, topic_id: str) -> bool:
        """本轮模型自己换了话题：把这一轮整体搬到那个话题。

        两个前提缺一不可，任何一条不成立都退回阶段 1 的默认行为（留在原绑定）：

        * Anchor 仍停在 `topic_id` —— 用户在本轮之后又导航过，用户优先；
        * 本轮绑定还没收尾（`write_state='open'`）；

        目标片段由 `get_or_create_open` 懒创建（按定义是开放片段）；搬不动
        （片段已封存 / 消息不存在）就抛 `BindingMismatch` 让本轮显式失败 ——
        与「归属对不上时绝不就近写」的既有约定一致。
        """
        app = self.app
        binding = app.bindings.binding_for(ctx.turn_id)
        active = app.navigation.anchors.get_active()
        if (
            binding is None
            or binding.write_state != "open"
            or active is None
            or active.topic_id != topic_id
        ):
            ctx.trace.write("tool_nav_rebind_skipped", topic_id)
            return False
        # R17-A（契约 §2.1）：本回合自己的工具导航/已获批准操作是**真实因果**，
        # 必须把权威命令结果并进依据链，否则轮末 advance_anchor 会把自己的工具
        # 导航误判成 stale。捕获放在前提全成立之后：用户若在本轮之后又导航走了
        # （binding 收尾 / Anchor 已不在工具目标话题），这里绝不更新链。
        self._capture_tool_nav_basis(ctx)
        previous_topic = binding.topic_id
        # Phase 3C（契约 §7）：已交付正式正文后，旧话题的消息 / 绑定 / 回答一律不搬。
        # 轮末工具导航（直接切换 / 新建）同样只建立目标话题的关联续作身份；已交付
        # 过的轮次（ctx.topic_application_continuation 标记或 loop 曾交付）绝不把
        # 已交付的 assistant 消息、原用户消息或旧工具消息搬到新话题。
        marker = getattr(ctx, "topic_application_continuation", None)
        delivered_ever = bool(
            getattr(ctx, "answer_delivered", False)
            or isinstance(marker, dict)
        )
        loop = getattr(ctx, "loop", None)
        live_getter = getattr(loop, "has_live_delivery", None)
        if callable(live_getter):
            try:
                if bool(live_getter()):
                    delivered_ever = True
            except Exception:  # noqa: BLE001 - 既有 loop 替身没有该方法
                pass
        getter = getattr(loop, "delivered_answers", None)
        if callable(getter):
            try:
                if any(
                    str((a or {}).get("content") or "").strip()
                    for a in (getter() or [])
                    if isinstance(a, dict)
                ):
                    delivered_ever = True
            except Exception:  # noqa: BLE001 - 既有 loop 替身没有该方法
                pass
        if delivered_ever:
            if previous_topic == topic_id:
                return False
            # 绑定这里不再走 move_message / 直接改 topic（旧轮次正文的归属由持久
            # 续作身份记录）；目标话题由 loop 的续作重建消费（build_system / marker）。
            ctx.trace.write(
                "tool_nav_rebind_skipped_delivered",
                f"{previous_topic} -> {topic_id} (delivered answer keeps source topic)",
            )
            return False
        if previous_topic == topic_id:
            return False
        # 新话题的片段是懒创建的：建话题那一刻还没有片段，这里才落下第一段。
        target = app.fragments.get_or_create_open(topic_id)
        app.bindings.rebind_topic_from_tool_nav(ctx.turn_id, topic_id)
        if ctx.user_message_id:
            app.memory.move_message(ctx.user_message_id, to_fragment_id=target.id)
        # 片段靠已有的「懒创建补全」分支补进绑定，不另开一条改片段的路径。
        app.bindings.record_binding(
            ctx.turn_id,
            topic_id,
            fragment_id=target.id,
            intent_id=binding.intent_id,
            intent_version=getattr(ctx, "bound_intent_version", None),
        )
        ctx.bound_topic = topic_id
        ctx.bound_fragment_id = target.id
        ctx.trace.write("tool_nav_rebind", f"{previous_topic} -> {topic_id}/{target.id}")
        return True

    def _capture_tool_nav_basis(self, ctx) -> bool:
        """本回合自己的工具导航命令结果 → 依据链的因果更新（R17-A 契约 §2.1）。

        为什么只能在文件内最小捕获：现有工具导航钩子
        services/navigation.py::note_tool_navigation 只暴露 topic_id，不透出
        position_version（该文件不归 A 改）。这里**不读当前权威位置**（那会把用户
        后来的导航误当成本回合因果），只读统一入口按 turn_id 落下的**本回合自己
        的命令结果行**（identity_kind=operation = 工具/审批的真实执行身份）；没有
        本回合命令行就不更新链。调用点保证：本回合绑定仍未收尾、Anchor 仍停在工具
        目标话题 —— 任一不成立（用户后来导航走了）都不会走到这里。
        """
        current = _basis_chain(ctx)
        if current is None:
            return False
        turn_id = str(getattr(ctx, "turn_id", "") or "")
        if not turn_id:
            return False
        try:
            row = self.app.conn.execute(
                "SELECT position_version, nav_version FROM navigation_commands "
                "WHERE turn_id = ? AND status = 'applied' AND identity_kind = 'operation' "
                "ORDER BY rowid DESC LIMIT 1",
                (turn_id,),
            ).fetchone()
        except Exception:  # noqa: BLE001 - 台账只读辅助，读不到就不更新链
            return False
        if row is None:
            return False
        try:
            position_version = int(row["position_version"])
        except (TypeError, ValueError):
            return False
        if position_version < current:
            # 单调：更旧的命令行不得把依据链回退。
            return False
        ctx.position_basis_version = position_version
        try:
            nav_version = int(row["nav_version"])
        except (TypeError, ValueError):
            nav_version = None
        if nav_version is not None:
            ctx.position_basis_nav_version = nav_version
        _trace_event(
            ctx,
            "tool_nav_basis_captured",
            "position=%s nav=%s" % (position_version, nav_version),
        )
        return True

    async def post_turn(self, ctx, adapter, plan: _Plan, final_topic: str) -> None:
        app = self.app
        tracer = getattr(ctx, "trace", None)
        fragment = app.fragments.get_or_create_open(final_topic)
        if app.fragments.should_close(fragment):
            # 阶段 2：这里**只封存**（事务内、不等模型）。
            # 摘要与索引是派生数据，失败可以重试，不能拖住这一轮的终态 ——
            # 也不能让「模型调用失败」把已经封存的片段回退成未封存。
            sealed = app.memory_lifecycle.seal_fragment(
                final_topic,
                reason="capacity",
                tracer=ctx.trace,
                # 容量分段是「同一阶段接着往下」：记住来源与同阶段，
                # 路径不会在容量边界断掉（阶段 4）
                continue_same_stage=True,
            )
            if sealed is not None:
                # R16（§3.3/§14.5）：封存完成后由 orchestrator 调 auto_segment 转换
                #（position_version 一律 +1，nav_version 不推进，pending 不动），
                # 再广播一次同源完整位置事件 —— 内部推进也让前端能接受。
                # R17-A（契约 §2.1）：轮末容量分段同样是本回合自己的内部位置写：
                # 有受理依据时以依据链做 CAS（排队期间用户导航走了 → 被拒后只
                # trace，不强行把位置/版本推进到旧轮次的片段上）。
                basis_chain = _basis_chain(ctx)
                segment = app.navigation.apply_auto_segment(
                    final_topic,
                    sealed.id,
                    turn_id=getattr(ctx, "turn_id", None),
                    expected_position_version=(
                        basis_chain
                        if basis_chain is not None
                        else _current_position_version(app)
                    ),
                )
                if basis_chain is not None:
                    _accept_basis_command(ctx, "auto_segment", segment)
                if segment.status == "applied":
                    await app._publish_anchor_event(
                        position=segment.position, command_id=segment.command_id
                    )
                elif segment.status != "replay" and ctx.trace is not None:
                    ctx.trace.write(
                        "auto_segment_skipped",
                        str(segment.code or segment.status),
                    )
                await self._refresh_topic_vector(ctx, final_topic)
                # 派生工作（摘要 / 知识抽取）是后台任务：把 tracer 交下去，
                # 失败与本地修正才会落进这一轮的 trace，而不是只留在日志里。
                self._schedule_derived_work(
                    adapter, getattr(ctx, "trace", None), fragment_id=sealed.id
                )
        if plan.needs_consolidation:
            # 收尾的压缩整理会发起**额外**的模型调用（不进 model_calls）：
            # 它同样要能在阶段账本里被看见，否则又是一段无法解释的等待。
            # 设置页改版 §8：整理用「记忆整理」这个用途自己的模型，而不是主对话那把
            # （用户改了用途分配就必须真的换；不可用时如实跳过，见 consolidate_for_usage）。
            with tracer.phase("model_wait", "consolidate"):
                await app.consolidate_for_usage(final_topic, tracer=getattr(ctx, "trace", None))

    def _schedule_derived_work(
        self, adapter, tracer=None, *, fragment_id: str | None = None
    ) -> None:
        """后台把派生任务做掉。失败只记录：派生数据不影响对话与导航。

        但「只记录在日志里」是不够的（可观测性缺口）：派生任务的结构性失败与
        本地修正必须落进这一轮的 trace（tracer 走 drain_derived_tasks 既有的
        tracer 通道），耗时则作为 **turn 结束之后** 的工作单独记账 ——
        它不阻塞这一轮的终态，因此不能算进 duration_ms（见 phases.after_turn）。

        M06：这条后台协程**统一登记**在 `app.background`（services/background.py）
        里，由 `app.aclose` 关闭：先拒绝新建 → 有界等待 → 取消 → 确认结束。
        以前是裸 `loop.create_task()`，没有任何人持有句柄 —— 关闭后它可能还在写库，
        进程退出时认领状态也只能等时限兜底。
        """
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return

        from agent.services.background import BackgroundClosed, registry_for

        registry = registry_for(self.app, loop=loop)

        async def _run() -> None:
            import time as _time

            _t0 = _time.perf_counter()
            try:
                # 三种派生各自走自己的用途 adapter（记忆整理 / 知识提炼 / 实体提炼）。
                # 先在这里**冻结**解析结果：后台任务开始执行之后用户再改用途分配，
                # 这一批任务仍按原配置归属（下一次派发才用新保存值）。
                adapters = await self.app.build_derived_adapters()
                lifecycle = self.app.memory_lifecycle
                with lifecycle.use_adapters(adapters):
                    await lifecycle.drain_derived_tasks(
                        adapter, limit=3, tracer=tracer
                    )
            except Exception as exc:  # noqa: BLE001 - 派生失败不得影响会话
                logging.getLogger(__name__).warning("derived work failed", exc_info=True)
                writer = getattr(tracer, "warning", None)
                if writer is not None:
                    try:
                        writer("derived_work_failed", f"{type(exc).__name__}: {exc}"[:200])
                    except Exception:  # noqa: BLE001 - trace 写入不得影响后台任务
                        pass
            finally:
                record = getattr(tracer, "record_after_turn", None)
                if record is not None:
                    try:
                        record(
                            "derived_work",
                            int((_time.perf_counter() - _t0) * 1000),
                            detail="summary/knowledge/entities derivation",
                        )
                    except Exception:  # noqa: BLE001 - 记账不得影响后台任务
                        pass

        # 名字带片段：同一个片段的派生工作不会重复调度；不同片段各自持有句柄，
        # 关闭时全部能被等/被取消。
        name = f"derived_work:{fragment_id}" if fragment_id else "derived_work"
        try:
            # shutdown_policy="cancel"：关闭开始即取消，不走 drain 等待窗口。
            # 安全性由 MemoryLifecycle._drain_batch 保证：取消时把当前 + 后续尚未执行
            # 的已认领任务按「所有权 + 代次」释放回持久队列（已完成的前序任务不回滚、
            # 不重复；旧代次迟到结果由 hold 丢弃）；下一次启动/认领继续做。
            registry.register(name, _run, shutdown_policy="cancel")
        except BackgroundClosed:
            # 关闭流程已经开始：不再新建派生工作。这一份工作没有丢 ——
            # 派生任务仍在持久队列里，下一次启动由恢复路径接手。
            logging.getLogger(__name__).info("应用关闭中：跳过派生工作调度 %s", name)

    def _apply_boundary_policy(self, ctx, topic: str, fragment_id: str | None) -> None:
        """轮前边界判断（阶段 4）：只使用当前输入与此前已完成的上下文。

        * `off`：不评估；
        * `shadow`：只把建议写进 trace，不实际切分；
        * `enabled`：**确定性规则**（明确进入新的交付工作）实际生效 ——
          在当前片段上做一次原子交接（封存 → 新建同话题的下一段），
          本轮绑定到新片段。容量边界不在这里处理（它由 post_turn 在完整轮次边界执行）。

        绝不在有未结束写入的片段上交接（安全边界）。
        """
        from agent.memory.boundary import REASON_PHASE_CHANGE, FragmentBoundaryPolicy

        app = self.app
        mode = str(app.settings_store.get(BOUNDARY_MODE_KEY, DEFAULT_BOUNDARY_MODE))
        if mode == "off" or not fragment_id:
            ctx.bound_fragment_id = fragment_id
            return

        current = app.fragments.get(fragment_id)
        if current is None or current.closed_at is not None:
            ctx.bound_fragment_id = fragment_id
            return
        if app.bindings.fragment_write_busy(fragment_id):
            ctx.bound_fragment_id = fragment_id
            return

        policy = FragmentBoundaryPolicy(
            max_turns=app.fragments.max_turns, max_tokens=app.fragments.max_tokens
        )
        decision = policy.decide(
            user_input=ctx.message,
            fragment_turns=app.fragments.turn_count(fragment_id),
            fragment_tokens=app.fragments.content_tokens(fragment_id),
        )
        ctx.bound_fragment_id = fragment_id
        if ctx.trace is not None:
            ctx.trace.write(
                "boundary", f"{mode}:{decision.action}:{decision.reason}:{decision.confidence}"
            )

        if mode != "enabled" or not decision.is_split or decision.reason != REASON_PHASE_CHANGE:
            return
        # R17-A（契约 §2.1）：边界分段是本回合自己的内部位置写，有受理依据时以
        # 依据链做 CAS；被拒只 trace，不强行推进（不能把旧轮次的分段落到用户
        # 后来导航到的位置上）。
        basis_chain = _basis_chain(ctx)
        before_position = (
            basis_chain if basis_chain is not None else _current_position_version(app)
        )
        sealed = app.memory_lifecycle.seal_fragment(
            topic, reason="stage_change", tracer=ctx.trace
        )
        if sealed is None:
            return
        # R16（§3.3 补充冻结）：封存 + 新建子片段按 auto_segment + internal_refine
        # 两条转换分别记账，不得合并成一次「用户导航」。
        segment = app.navigation.apply_auto_segment(
            topic,
            sealed.id,
            turn_id=getattr(ctx, "turn_id", None),
            expected_position_version=before_position,
            source="turn.boundary_segment",
        )
        if basis_chain is not None:
            _accept_basis_command(ctx, "boundary_segment", segment)
        if segment.status not in ("applied", "replay"):
            if ctx.trace is not None:
                ctx.trace.write("boundary_segment_skipped", str(segment.code or segment.status))
            return
        child = app.fragments.create_child(
            topic,
            source_fragment_id=sealed.id,
            relation_type="normal",
            boundary_reason="stage_change",
            same_stage=False,
        )
        ctx.bound_fragment_id = child
        refine_expected = (
            _basis_chain(ctx)
            if basis_chain is not None
            else int(segment.position_version)
        )
        if refine_expected is None:
            if ctx.trace is not None:
                ctx.trace.write("boundary_refine_skipped", "position_basis_missing")
            return
        refined = app.navigation.apply_internal_refine(
            topic,
            child,
            turn_id=getattr(ctx, "turn_id", None),
            phase="boundary",
            expected_position_version=refine_expected,
            source="turn.boundary_split",
            internal_scope=f"{getattr(ctx, 'turn_id', None)}:boundary:{child}",
            causal={"sealed_fragment_id": sealed.id},
        )
        if basis_chain is not None:
            _accept_basis_command(ctx, "boundary_refine", refined)
        if refined.status not in ("applied", "replay") and ctx.trace is not None:
            ctx.trace.write("boundary_refine_skipped", str(refined.code or refined.status))
        if ctx.trace is not None:
            ctx.trace.write("boundary_split", f"{sealed.id} -> {child}")

    async def advance_anchor(self, ctx, final_topic: str) -> None:
        """成功一轮：把当前位置推进到本轮真实片段（用户的历史选择就此消费）。

        失败 / 取消 / 没写出消息的轮次不推进 —— 用户「从这里开始」的选择必须
        留给下一次重试，而不是因为一次失败就被静默丢弃。

        版本比较：如果用户在本轮绑定之后又做了更新的接续选择（version 更大），
        本轮不得推进 Anchor —— 否则旧轮次收尾会覆盖用户刚做的导航。
        """
        if getattr(ctx, "cancelled", False):
            return
        fragment_id = getattr(ctx, "position_fragment_id", None)
        if not fragment_id:
            return
        app = self.app
        pending = app.bindings.peek_intent()
        bound_version = getattr(ctx, "bound_intent_version", None) or 0
        if pending is not None and pending.version > bound_version:
            # 用户在本轮绑定之后又做了更新的接续选择：本轮不推进 Anchor（用户优先）。
            ctx.trace.write(
                "anchor_skipped", "%s pending_intent=%s" % (fragment_id, pending.intent_id)
            )
            _note_basis_divergence(ctx, app)
            return
        anchors = app.navigation.anchors
        active = anchors.get_active()
        # 本轮执行期间发生了更新的导航（工具切/建话题）：位置归新的导航，
        # 本轮只把自己的片段推进限制在**仍然停在同一个话题**时。
        if active is not None and active.topic_id and active.topic_id != final_topic:
            ctx.trace.write("anchor_kept", f"{active.topic_id} (turn_fragment={fragment_id})")
            _note_basis_divergence(ctx, app)
            return
        # R16：轮末推进到本轮真实片段 + 成功收尾消费接续意图 = 同一个 internal_refine
        # 转换（nav_version 不推进，position_version 在真实变化时 +1；无变化不广播）。
        from agent.services.position_state import (
            KIND_INTERNAL_REFINE,
            NavCommandIdentity,
            PositionTransition,
        )

        # R17-A（P1-1）：轮末推进必须用**受理依据链**做 CAS。用户在排队期间/轮次
        # 期间做过新的导航 → 链与权威位置不一致 → 这里被拒（trace + skipped），
        # 绝不临时读 current_position_version() 洗白旧动作、覆盖用户的新位置。
        basis_chain = _basis_chain(ctx)
        result = app.position_state.apply(
            PositionTransition(
                kind=KIND_INTERNAL_REFINE,
                source="turn.advance_anchor",
                identity=NavCommandIdentity.internal(
                    KIND_INTERNAL_REFINE,
                    f"{ctx.turn_id}:post_turn:{fragment_id}",
                ),
                initiator="internal",
                target_topic_id=final_topic,
                target_fragment_id=fragment_id,
                expected_position_version=(
                    basis_chain
                    if basis_chain is not None
                    else _current_position_version(app)
                ),
                pending="consume" if ctx.intent_id else "keep",
                pending_intent_id=ctx.intent_id if ctx.intent_id else None,
                turn_id=ctx.turn_id,
            )
        )
        if result.status not in ("applied", "replay"):
            ctx.trace.write("anchor_skipped", str(result.code or result.status))
            if basis_chain is not None:
                _accept_basis_command(ctx, "advance_anchor", result)
            return
        if basis_chain is not None:
            _accept_basis_command(ctx, "advance_anchor", result)
        if result.replay or not result.changed:
            return
        await app._publish_anchor_event(
            position=result.position, command_id=result.command_id
        )

    def finish(self, ctx, plan: _Plan, result, final_topic: str) -> None:
        app = self.app
        app.bindings.mark_status(ctx.turn_id, "completed")
        decision = plan.decision
        prediction = plan.prediction
        # trace 注解绝不能成为「一轮已经跑完却收尾失败」的原因：decision 的预期类型
        # 是 TopicDecision，但这里只读展示字段，取不到就当 none（宁可少记一条注解，
        # 也不能让已经产生的回答 / 已应用的写入因为一行 trace 崩掉）。
        decision_mode = getattr(decision, "mode", None)
        ctx.trace.topic(
            initial=plan.topic,
            predictor_backend=getattr(prediction, "backend_used", None),
            scores={k: round(v, 4) for k, v in dict(getattr(prediction, "scores", None) or {}).items()},
            suspected_new=plan.new_topic_candidate,
            operation=(
                "switch" if final_topic != plan.topic else getattr(decision_mode, "value", "none")
            ),
            final=final_topic,
        )
        app.trace_store.finish(
            ctx.turn_id,
            "done",
            final_topic=final_topic,
            final_preview=result.final_content or "",
        )
        # Phase 3C：暂停提问轮可能已保存口头交付的 A（result.final_content 为空），
        # 收尾不要把它抹回空串。
        ctx.final_content = result.final_content or getattr(ctx, "final_content", None) or ""
        ctx.final_annotation = getattr(result, "final_annotation", None)
        ctx.result = {"ok": True, "turn": result.__dict__}
        # 阶段二（契约 §12.3）：只有**真实成功完成的用户 turn** 才计入知识维护的等待轮数。
        # 通知轮在 execute() 已分流；失败 / 取消不会走到 finish()。按 turn_id 去重由调度器负责。
        scheduler = getattr(app, "knowledge_maintenance", None)
        if scheduler is not None:
            try:
                scheduler.note_user_turn_completed(ctx.turn_id)
            except Exception:  # noqa: BLE001 - 计数失败不能影响用户轮
                import logging

                logging.getLogger(__name__).warning(
                    "knowledge maintenance turn note failed", exc_info=True
                )


def _tool_spec_tokens(registry) -> int:
    """估算 tool definitions 占用的 token（供预算扣除）。"""
    import json

    from agent.memory.index import estimate_tokens

    try:
        specs = registry.specs()
        blob = json.dumps(
            [
                {"name": s.name, "description": s.description, "parameters": s.parameters}
                for s in specs
            ],
            ensure_ascii=False,
        )
        return estimate_tokens(blob)
    except Exception:  # noqa: BLE001 - budget estimate must never break a turn
        return 0


def adapter_prompt_costs(adapter, registry) -> tuple[int, int, int]:
    """(system_prompt_tokens, adapter_overhead_tokens, tool_definitions_tokens)。

    供应商差异交给 Adapter：由它回答「我会额外拼多少 prompt、协议本身有多少固定
    开销、工具定义是走 API 字段还是已经拼进 prompt」，业务层只负责扣减。
    """
    return (
        _system_prompt_tokens(adapter, registry),
        _adapter_overhead_tokens(adapter, registry),
        _tool_definitions_tokens(adapter, registry),
    )


def _specs_or_empty(registry) -> list:
    try:
        return list(registry.specs())
    except Exception:  # noqa: BLE001 - 预算估算不得影响本轮
        return []


def _fixed_system_rules_tokens(adapter, registry) -> int:
    """所有档位都会收到的固定系统规则（QIO_CORE + 政策）的 token 估算。

    消息组装（core/message_assembly）把它放进唯一 system 消息：
    * text 档的 system_prompt_text 已经把这段规则算进去，这里返回 0（只算一次）；
    * native / anthropic 的 adapter 不自拼 system，规则由调用方组装，
      所以在这里单独计入，避免预算高估可用空间。
    """
    from agent.memory.index import estimate_tokens

    try:
        adapter_text = adapter.system_prompt_text(_specs_or_empty(registry))
    except Exception:  # noqa: BLE001 - 预算估算不得影响本轮
        adapter_text = ""
    marker = prompts.PROMPTS["QIO_CORE"].splitlines()[0]
    if adapter_text and marker in adapter_text:
        return 0
    return estimate_tokens(prompts.system_rules(""))


def _system_prompt_tokens(adapter, registry) -> int:
    from agent.memory.index import estimate_tokens

    specs = _specs_or_empty(registry)
    if not specs:
        return 0
    try:
        text = adapter.system_prompt_text(specs)
    except Exception:  # noqa: BLE001
        return 0
    return estimate_tokens(text) if text else 0


def _adapter_overhead_tokens(adapter, registry) -> int:
    specs = _specs_or_empty(registry)
    try:
        return max(0, int(adapter.protocol_overhead_tokens(specs)))
    except Exception:  # noqa: BLE001
        return 0


def _tool_definitions_tokens(adapter, registry) -> int:
    specs = _specs_or_empty(registry)
    if not specs:
        return 0
    # 工具说明已经拼进 system prompt 的档位不再按 API tools 计一遍
    if getattr(adapter, "tools_in_prompt", False):
        return 0
    return _tool_spec_tokens(registry)
