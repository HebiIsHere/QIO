# -*- coding: utf-8 -*-
"""Phase 3C · Agent B：已交付正式正文后的话题切换（契约 §7 case B）。

用真实 AppContext + 真实 SQLite + TurnOrchestrator.rebind_turn_to_topic 的公开
入口；loop 用最小替身（提供 has_live_delivery / begin_topic_continuation 等公开
方法）模拟「已交付 / 尚未交付」。不联网、不调用真实模型。

覆盖：
* 已交付正文（has_live_delivery() True）后已批准换题：
  - 原用户消息不移动（仍属原话题 / 原片段）；
  - 旧话题的回答 / 绑定不被搬到新话题，不复制旧历史 / 工具消息 / 记忆 / 附件；
  - 目标话题建立新的关联续作身份（answer_id=ans_<short>_e2、delivery_epoch=2、
    parent/source 元数据入 answer_segments）；
  - 轮次绑定改向目标话题 + 目标开放片段（anchor 仍由原工具写入）；
  - 重放幂等：epoch 不再次递增、不新增消息、重复调用同一结果；
* 未交付正文（case A）保持既有机制：移动原用户消息、绑定改向目标话题；
* 重建目标 system 用真实 rebuild_system_after_topic_application（目标话题上下文），
  失败必须抛 TopicContextPrepareError（stage=context_prepare），不得返回旧 system，
  记录保持未改写（loop 负责 RECOVERABLE_FAILURE）；
* 轮末 _apply_tool_nav_rebind 不再移动已交付消息（case B 已建立标记后）；
* context 连续性：目标话题的 system 不含旧话题记忆，原话题历史 / 附件事实不复制。
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from agent.api.bus import EventBus
from agent.config import Settings
from agent.core.answer_segments import continuation_answer_id
from agent.core.turn import short_turn_id
from agent.credentials.store import MemoryKeyring
from agent.services.answer_segments import AnswerSegmentStore
from agent.services.app import AppContext
from agent.services.topic_recovery import TopicContextPrepareError, answer_key_for
from agent.services.turn_orchestrator import TurnOrchestrator
from agent.storage.db import connect
from agent.storage.migrate import apply_migrations

TURN = "turn_p3c_b_switch"
PRIMARY = f"ans_{short_turn_id(TURN)}"
OLD_TEXT = "问题"
DELIVERED = "旧话题里已经正式交付的正文"
TARGET_DELIVERED = "目标话题里的新正式正文"
ATTACHMENT_SECRET = "私有附件正文-只在旧话题材料中"


@pytest.fixture()
def app(tmp_path) -> AppContext:
    conn = connect(tmp_path / "p3c_b_switch.db")
    apply_migrations(conn)
    ctx = AppContext(Settings(data_dir=tmp_path), conn, EventBus())
    ctx.credentials._kr = MemoryKeyring()
    return ctx


class FakeLoop:
    """最小 loop 替身：公开 API 与 Lead 冻结契约 §7 对齐。"""

    def __init__(self, *, delivered: bool, new_answer_id: str | None = None) -> None:
        self.delivered = delivered
        self.answer_id = PRIMARY
        self.topic_id = ""
        self.delivery_epoch = 1
        self.begin_calls: list[str] = []
        self._new_answer_id = new_answer_id

    def has_live_delivery(self) -> bool:
        return self.delivered

    def begin_topic_continuation(self, topic_id: str) -> str:
        self.begin_calls.append(topic_id)
        if self.delivered:
            self.delivered = False
            self.delivery_epoch += 1
            self.answer_id = self._new_answer_id or continuation_answer_id(
                short_turn_id(TURN), self.delivery_epoch
            )
            self.topic_id = topic_id
        return self.answer_id


def _prepare(app: AppContext):
    old_topic = app.topics.nodes.create_topic("旧话题B").id
    target_topic = app.topics.nodes.create_topic("目标话题B").id
    old_fragment = app.fragments.get_or_create_open(old_topic)
    app.fragments.get_or_create_open(target_topic)
    # 旧话题里已有的历史 / 工具消息 / 私有记忆（都不允许被复制进目标话题）。
    old_history = app.memory.append_message(
        topic_id=old_topic, role="assistant", content="更早的旧话题历史-不应复制", model="m", fragment_id=old_fragment.id
    )[0]
    old_tool = app.memory.append_message(
        topic_id=old_topic, role="tool", content="旧工具输出-不应复制", model=None, fragment_id=old_fragment.id
    )[0]
    app.memory.append_message(
        topic_id=old_topic, role="assistant", content=ATTACHMENT_SECRET, model="m", fragment_id=old_fragment.id
    )
    # 目标话题自己的短记忆标记（必须出现在重建 system 里）。
    app.memory.append_message(
        topic_id=target_topic, role="user", content="目标话题自己的记忆标记-TARGET-VISIBLE", model="m"
    )
    user_message_id, _ = app.memory.append_message(
        topic_id=old_topic,
        role="user",
        content=OLD_TEXT,
        content_type="text",
        model="fake-user",
        fragment_id=old_fragment.id,
        turn_id=TURN,
    )
    app.navigation.enter_topic(old_topic)
    app.bindings.record_binding(TURN, old_topic, fragment_id=old_fragment.id)
    loop = FakeLoop(delivered=True)
    loop.topic_id = old_topic
    loop.last_user_text = OLD_TEXT
    ctx = SimpleNamespace(
        turn_id=TURN,
        user_message_id=user_message_id,
        message=OLD_TEXT,
        bound_topic=old_topic,
        bound_fragment_id=old_fragment.id,
        current_topic=old_topic,
        bound_intent_version=None,
        topic_phase=None,
        trace=_Trace(),
        loop=loop,
        mode="normal",
        cancelled=False,
    )
    ctx.answer_store = AnswerSegmentStore(app, ctx)
    return SimpleNamespace(
        old_topic=old_topic,
        target_topic=target_topic,
        old_fragment=old_fragment.id,
        user_message_id=user_message_id,
        ctx=ctx,
        loop=loop,
        old_history=old_history,
        old_tool=old_tool,
    )


class _Trace:
    def __init__(self) -> None:
        self.writes: list[tuple] = []

    def write(self, key, value) -> None:  # noqa: ANN001
        self.writes.append((key, value))


class _RebuildAdapter:
    mode = "native"
    model = "fake-p3c-b"
    supports_images = False

    def mode_rules_text(self, specs):  # noqa: ANN001, ARG002
        return ""

    def system_prompt_text(self, specs):  # noqa: ANN001, ARG002
        return ""

    def protocol_overhead_tokens(self, specs):  # noqa: ANN001, ARG002
        return 0


def _fragment(app: AppContext, message_id: str) -> str | None:
    row = app.conn.execute("SELECT fragment_id FROM messages WHERE id = ?", (message_id,)).fetchone()
    return row["fragment_id"] if row is not None else None


def _topic_of_fragment(app: AppContext, fragment_id: str | None) -> str | None:
    if not fragment_id:
        return None
    row = app.conn.execute("SELECT topic_id FROM fragments WHERE id = ?", (fragment_id,)).fetchone()
    return row["topic_id"] if row is not None else None


def _messages(app: AppContext, topic_id: str) -> list[dict]:
    return [
        dict(row)
        for row in app.conn.execute(
            "SELECT m.id, m.role, m.content, m.turn_id, m.fragment_id FROM messages m "
            "JOIN fragments f ON f.id = m.fragment_id WHERE f.topic_id = ? ORDER BY m.created_at, m.id",
            (topic_id,),
        )
    ]


# ── 1. case B：已交付正文后批准换题 ──────────────────────────────────────


async def test_approved_switch_after_delivery_keeps_old_answer_and_issues_continuation(app):
    facts = _prepare(app)
    ctx = facts.ctx
    orch = TurnOrchestrator(app)
    # 当前活跃答案是旧话题的已交付答案（带段落）。
    ctx.answer_delivered = True
    assert await ctx.answer_store.stage(
        turn_id=TURN,
        user_message_id=facts.user_message_id,
        answers=[
            {
                "answer_id": PRIMARY,
                "topic_id": facts.old_topic,
                "delivery_epoch": 1,
                "status": "sealed",
                "segments": [
                    {
                        "segment_id": "dl_abc_1",
                        "answer_id": PRIMARY,
                        "sequence": 1,
                        "topic_id": facts.old_topic,
                        "content": DELIVERED,
                        "status": "sealed",
                        "delivery_epoch": 1,
                    }
                ],
            }
        ],
        status="sealed",
    )
    messages_before = len(_messages(app, facts.old_topic))

    applied = await orch.rebind_turn_to_topic(ctx, facts.target_topic)

    expected_new = continuation_answer_id(short_turn_id(TURN), 2)
    assert applied == facts.target_topic
    # loop：调用 begin_topic_continuation 一次，新身份 + 新 epoch + 目标话题。
    assert facts.loop.begin_calls == [facts.target_topic]
    assert facts.loop.answer_id == expected_new
    assert facts.loop.topic_id == facts.target_topic
    assert facts.loop.delivery_epoch == 2
    # ctx：原用户消息身份不动；新 answer / epoch / marker 事实。
    assert ctx.user_message_id == facts.user_message_id
    assert ctx.answer_id == expected_new
    assert ctx.delivery_epoch == 2
    assert ctx.bound_topic == facts.target_topic
    assert ctx.topic_application_continuation["from_topic"] == facts.old_topic
    assert ctx.topic_application_continuation["target_topic"] == facts.target_topic
    assert ctx.topic_application_continuation["source_answer_id"] == PRIMARY
    assert ctx.topic_application_continuation["parent_answer_id"] == PRIMARY
    assert ctx.topic_application_continuation["answer_id"] == expected_new
    assert ctx.topic_application_continuation["delivery_epoch"] == 2
    # 旧用户消息仍在原话题 / 原片段。
    assert _fragment(app, facts.user_message_id) == facts.old_fragment
    assert _topic_of_fragment(app, ctx.topic_application_continuation["fragment_id"]) == facts.target_topic
    # 绑定改向目标话题 + 目标开放片段。
    binding = app.bindings.binding_for(TURN)
    assert binding.topic_id == facts.target_topic
    assert _topic_of_fragment(app, binding.fragment_id) == facts.target_topic
    assert binding.fragment_id == ctx.topic_application_continuation["fragment_id"]
    # 没有复制原问题 / 旧历史 / 旧工具消息到目标话题。
    target_msgs = _messages(app, facts.target_topic)
    assert [m["content"] for m in target_msgs if "TARGET-VISIBLE" not in m["content"]] == [], (
        "目标话题里不得复制原问题 / 旧历史 / 旧工具消息"
    )
    assert [m["content"] for m in target_msgs if "TARGET-VISIBLE" in m["content"]] == [
        "目标话题自己的记忆标记-TARGET-VISIBLE"
    ]
    assert ATTACHMENT_SECRET not in [m["content"] for m in target_msgs]
    # 原话题一条消息都没少 / 没搬。
    assert len(_messages(app, facts.old_topic)) == messages_before
    assert _fragment(app, facts.old_history) == facts.old_fragment
    assert _fragment(app, facts.old_tool) == facts.old_fragment
    # 续作元数据入 answer_segments：新 key = operation_id=answer_id；父 / 旧话题记录在内。
    new_key = answer_key_for(TURN, user_message_id=None, operation_id=expected_new)
    row = dict(app.conn.execute("SELECT * FROM answer_segments WHERE answer_key = ?", (new_key,)).fetchone())
    assert row["answer_id"] == expected_new
    assert row["delivery_epoch"] == 2
    assert row["parent_answer_id"] == PRIMARY
    assert row["from_topic_id"] == facts.old_topic
    assert row["topic_id"] == facts.target_topic
    # 旧答案的暂存行仍在旧话题 / 旧 epoch（没有被指定成目标 / 新 epoch）。
    old_key = answer_key_for(TURN, user_message_id=facts.user_message_id)
    old_row = dict(app.conn.execute("SELECT * FROM answer_segments WHERE answer_key = ?", (old_key,)).fetchone())
    assert old_row["topic_id"] == facts.old_topic and old_row["delivery_epoch"] == 1
    assert old_row["answer_id"] == PRIMARY


async def test_continuation_rebind_is_idempotent_on_replay_and_never_double_epoch(app):
    facts = _prepare(app)
    ctx = facts.ctx
    orch = TurnOrchestrator(app)
    first = await orch.rebind_turn_to_topic(ctx, facts.target_topic)
    marker_first = dict(ctx.topic_application_continuation)
    second = await orch.rebind_turn_to_topic(ctx, facts.target_topic)
    third = await orch.rebind_turn_to_topic(ctx, facts.target_topic)
    assert first == second == third == facts.target_topic
    assert ctx.topic_application_continuation == marker_first
    assert ctx.delivery_epoch == 2
    assert facts.loop.delivery_epoch == 2
    assert facts.loop.begin_calls == [facts.target_topic]
    rows = list(app.conn.execute("SELECT * FROM answer_segments ORDER BY answer_key"))
    assert len(rows) == 1  # 重复确认不产生第二条续作行
    assert len(_messages(app, facts.target_topic)) == 1
    assert _fragment(app, facts.user_message_id) == facts.old_fragment


async def test_end_of_turn_tool_nav_rebind_does_not_move_delivered_messages(app):
    facts = _prepare(app)
    ctx = facts.ctx
    orch = TurnOrchestrator(app)
    # 用户导航记录：工具切换 / 新建话题后的轮末导航（legacy hook）。
    from agent.services.navigation import set_tool_nav_turn, take_tool_navigation
    # 已交付正文（即使没走 rebind_turn_to_topic 的 marker，loop.has_live_delivery 或
    # delivered answers 也足以判定「已交付」）。
    facts.loop.delivered = True
    ctx.loop = facts.loop
    ctx.bound_topic = facts.old_topic
    # 锚点已在目标话题（原工具写入）。
    app.navigation.enter_topic(facts.target_topic)
    before_messages = [dict(r) for r in app.conn.execute("SELECT id, role, fragment_id, content FROM messages ORDER BY id")]
    before_binding = app.bindings.binding_for(TURN)

    moved = orch._apply_tool_nav_rebind(ctx, facts.target_topic)

    assert moved is False
    assert _fragment(app, facts.user_message_id) == facts.old_fragment
    assert app.bindings.binding_for(TURN).topic_id == facts.old_topic  # 绑定不搬
    after_messages = [dict(r) for r in app.conn.execute("SELECT id, role, fragment_id, content FROM messages ORDER BY id")]
    assert after_messages == before_messages, "已交付轮次的所有消息（含用户 / 旧工具 / 旧回答）一律不得搬动"


# ── 2. case A：尚无正式正文交付时保持原机制 ─────────────────────────────


async def test_switch_before_delivery_keeps_existing_move_mechanism(app):
    facts = _prepare(app)
    ctx = facts.ctx
    orch = TurnOrchestrator(app)
    facts.loop.delivered = False  # 尚未交付任何正式正文
    assert await orch.rebind_turn_to_topic(ctx, facts.target_topic) == facts.target_topic
    # 既有行为：原用户消息整轮迁往目标话题片段（同一条消息，不复制）。
    binding = app.bindings.binding_for(TURN)
    assert binding.topic_id == facts.target_topic
    assert _fragment(app, facts.user_message_id) == binding.fragment_id
    assert _topic_of_fragment(app, _fragment(app, facts.user_message_id)) == facts.target_topic
    assert not getattr(ctx, "topic_application_continuation", None)
    assert facts.loop.begin_calls == []
    assert app.conn.execute(
        "SELECT COUNT(*) c FROM messages WHERE content = ?", (OLD_TEXT,)
    ).fetchone()["c"] == 1, "原问题仍只有一份"


async def test_switch_before_delivery_tool_nav_rebind_still_moves_legacy_turn(app):
    facts = _prepare(app)
    ctx = facts.ctx
    orch = TurnOrchestrator(app)
    facts.loop.delivered = False
    ctx.answer_delivered = False
    app.navigation.enter_topic(facts.target_topic)
    moved = orch._apply_tool_nav_rebind(ctx, facts.target_topic)
    assert moved is True
    assert _topic_of_fragment(app, _fragment(app, facts.user_message_id)) == facts.target_topic
    assert app.bindings.binding_for(TURN).topic_id == facts.target_topic


# ── 3. 目标上下文重建：目标 system 成功 / 失败必须显式 ──────────────────


async def test_rebuild_target_context_excludes_old_topic_and_keeps_target_facts(app):
    facts = _prepare(app)
    ctx = facts.ctx
    orch = TurnOrchestrator(app)
    await orch.rebind_turn_to_topic(ctx, facts.target_topic)
    adapter = _RebuildAdapter()
    plan = SimpleNamespace(prediction=SimpleNamespace(backend_used="rules", main_topic_id=facts.target_topic))
    system = await orch.rebuild_system_after_topic_application(ctx, adapter, plan, facts.target_topic)
    assert isinstance(system, str) and system.strip()
    assert "目标话题自己的记忆标记-TARGET-VISIBLE" in system, "目标话题的上下文必须来自目标话题"
    assert ATTACHMENT_SECRET not in system, "旧话题的私有材料 / 记忆不得复制进目标话题 system"
    assert "更早的旧话题历史-不应复制" not in system
    assert "旧工具输出-不应复制" not in system
    # 重建只读：不改任何消息归属 / 不新增消息。
    assert _fragment(app, facts.user_message_id) == facts.old_fragment
    assert len(_messages(app, facts.target_topic)) == 1


async def test_rebuild_target_context_failure_raises_structured_preparable_error(app, monkeypatch):
    facts = _prepare(app)
    ctx = facts.ctx
    orch = TurnOrchestrator(app)
    await orch.rebind_turn_to_topic(ctx, facts.target_topic)
    adapter = _RebuildAdapter()

    def _boom(*args, **kwargs):  # noqa: ANN001, ANN002, ANN003
        raise RuntimeError("注入：目标上下文装配失败")

    monkeypatch.setattr(app.context_assembler, "build_context_blocks", _boom)
    plan = SimpleNamespace(prediction=SimpleNamespace(backend_used="rules", main_topic_id=facts.target_topic))
    with pytest.raises(TopicContextPrepareError) as captured:
        await orch.rebuild_system_after_topic_application(ctx, adapter, plan, facts.target_topic)
    assert captured.value.stage == "context_prepare"
    assert captured.value.topic_id == facts.target_topic
    # 失败不改写已建立的新身份 / 旧消息归属；回退到旧上下文由 loop 禁止。
    assert ctx.bound_topic == facts.target_topic
    assert _fragment(app, facts.user_message_id) == facts.old_fragment
    assert any("topic_context_rebuild_failed" == k for k, _ in ctx.trace.writes)
    # 空结果同样必须抛结构化失败（不得返回旧 system）。
    async def _empty(*args, **kwargs):  # noqa: ANN001, ANN002, ANN003
        return []

    monkeypatch.setattr(app.context_assembler, "build_context_blocks", _empty)
    with pytest.raises(TopicContextPrepareError):
        await orch.rebuild_system_after_topic_application(ctx, adapter, plan, facts.target_topic)


# ── 4. bridge 接线：批准后 rebinder 返回 + directive 仍工作 / 拒绝不改归属 ──


def _make_bridge(app: AppContext, ctx, *, rebind_fail: bool = False):
    from agent.services.topic_application import TopicApplicationBridge

    captured: dict[str, list] = {"rebind": [], "systems": []}

    async def _rebind_turn(topic_id: str) -> str:
        captured["rebind"].append(topic_id)
        if rebind_fail:
            raise RuntimeError("注入：rebind 失败")
        return await orch.rebind_turn_to_topic(ctx, topic_id)

    async def _rebuild(topic_id: str) -> str:
        captured["systems"].append(topic_id)
        return f"SYS_FOR:{topic_id}"

    orch = TurnOrchestrator(app)
    bridge = TopicApplicationBridge(
        app, ctx, rebind_turn=_rebind_turn, rebuild_system=_rebuild
    )
    return bridge, captured


def _pending_for_bridge(facts):
    from agent.services.topic_application import _PendingApplication

    return _PendingApplication(
        kind="topic_switch",
        operation_id="op_x",
        param_version=1,
        key=facts.target_topic,
        from_topic=facts.old_topic,
        base_nav_version=None,
        target_topic_id=facts.target_topic,
        approval_id=None,
    )


async def test_bridge_refusal_keeps_answerable_same_answer_and_epoch(app):
    facts = _prepare(app)
    ctx = facts.ctx
    bridge, captured = _make_bridge(app, ctx)
    from agent.services.topic_operation import TopicPhase
    from agent.tools.base import ToolResult

    failed = ToolResult(
        ok=False, content="用户拒绝", error="topic_application_rejected",
        code="topic_application_rejected", facts={"topic_application": "rejected"},
    )
    phases: list = []
    bridge.set_phase = lambda phase: phases.append(phase)
    directive = await bridge._after_tool_failure(_pending_for_bridge(facts), None, failed)
    assert TopicPhase.ANSWERABLE in phases, phases
    assert directive is not None and directive.get("target_topic_id") is None
    # 拒绝不调用 rebind、不改旧答案身份 / 话题 / epoch、不移动任何消息。
    assert facts.loop.begin_calls == []
    assert ctx.bound_topic == facts.old_topic
    assert facts.loop.answer_id == PRIMARY and facts.loop.delivery_epoch == 1
    assert facts.loop.has_live_delivery() is True, "拒绝后同一答案继续追加新段落"
    assert _fragment(app, facts.user_message_id) == facts.old_fragment
    assert app.bindings.binding_for(TURN).topic_id == facts.old_topic
    assert not getattr(ctx, "topic_application_continuation", None)
    assert len(_messages(app, facts.target_topic)) == 1
    assert captured["rebind"] == []


async def test_bridge_approved_success_returns_continuation_directive(app):
    facts = _prepare(app)
    ctx = facts.ctx
    bridge, captured = _make_bridge(app, ctx)
    from agent.services.topic_operation import TopicPhase
    from agent.tools.base import ToolResult

    phases: list = []
    bridge.set_phase = lambda phase: phases.append(phase)
    success = ToolResult(ok=True, content="已切换", facts={"topic_id": facts.target_topic})
    directive = await bridge._after_tool_success(_pending_for_bridge(facts), None, success)
    assert captured["rebind"] == [facts.target_topic]
    assert captured["systems"] == []  # 上下文重建由 loop 调 build_system 后置；这里只验证归属/指令
    assert TopicPhase.CONTEXT_PREPARING in phases
    assert directive["target_topic_id"] == facts.target_topic
    assert directive["rebind_topic_id"] == facts.target_topic
    continued = directive.get("topic_application_continuation") or {}
    assert continued["target_topic"] == facts.target_topic
    assert continued["from_topic"] == facts.old_topic
    assert continued["source_answer_id"] == PRIMARY
    assert continued["answer_id"] == ctx.answer_id == facts.loop.answer_id
    assert continued["delivery_epoch"] == 2
    assert _fragment(app, facts.user_message_id) == facts.old_fragment
    # 拒绝分支写入的操作状态：被拒绝不是 ANSWERABLE 的旧语义？桥里 _set_phase(ANSWERABLE)；
    # 这里只确认成功路径仍保留旧 directive 字段（operation_status / stages 等）。
    assert "operation_status" in directive and "stages" in directive
    # 重建闭包（真实 orchestrator.rebuild... 不在本 bridge 里；由 orchestrator 传 lambda）：
    # 调用 bridge.build_system 走 _rebuild 替身，返回目标话题 system。
    assert await bridge.build_system(facts.target_topic) == f"SYS_FOR:{facts.target_topic}"
    assert captured["systems"] == [facts.target_topic]


# ── 5. persist 已交付旧答案 + 目标答案分别保存（与 topic 归属一致） ───────


async def test_delivered_primary_still_saved_under_old_topic_after_continuation_rebind(app):
    facts = _prepare(app)
    ctx = facts.ctx
    orch = TurnOrchestrator(app)
    ctx.answer_id = PRIMARY
    ctx.delivery_epoch = 1
    await orch.rebind_turn_to_topic(ctx, facts.target_topic)
    new_answer_id = ctx.answer_id
    old_answer = {
        "answer_id": PRIMARY,
        "topic_id": facts.old_topic,
        "delivery_epoch": 1,
        "status": "complete",
        "content": DELIVERED,
        "segments": [
            {
                "segment_id": "dl_abc_1",
                "answer_id": PRIMARY,
                "sequence": 1,
                "topic_id": facts.old_topic,
                "content": DELIVERED,
                "status": "complete",
                "delivery_epoch": 1,
            }
        ],
    }
    new_answer = {
        "answer_id": new_answer_id,
        "topic_id": facts.target_topic,
        "delivery_epoch": 2,
        "status": "complete",
        "content": TARGET_DELIVERED,
        "segments": [
            {
                "segment_id": "dl_abc_2",
                "answer_id": new_answer_id,
                "sequence": 1,
                "topic_id": facts.target_topic,
                "content": TARGET_DELIVERED,
                "status": "complete",
                "delivery_epoch": 2,
            }
        ],
    }
    result = SimpleNamespace(
        final_content=TARGET_DELIVERED,
        final_answer_id="dl_abc_2",
        final_delivery_status="complete",
        formal_answer=True,
        paused_for_questions=False,
        delivery_body_suppressed=False,
        verification=None,
        final_annotation=None,
        answers=[old_answer, new_answer],
        segments=old_answer["segments"] + new_answer["segments"],
    )
    from agent.services.turn_orchestrator import _Plan

    await orch.persist(ctx, SimpleNamespace(model="fake-p3c-b"), _Plan(topic=facts.old_topic), result)
    rows = {
        row["answer_key"]: dict(row)
        for row in app.conn.execute("SELECT id, content, answer_key, fragment_id FROM messages WHERE role='assistant' AND turn_id= ? AND content IN (?, ?)", (TURN, DELIVERED, TARGET_DELIVERED))
    }
    primary_key = answer_key_for(TURN, user_message_id=facts.user_message_id)
    cont_key = answer_key_for(TURN, user_message_id=None, operation_id=new_answer_id)
    assert set(rows) == {primary_key, cont_key}
    assert rows[primary_key]["content"] == DELIVERED
    assert rows[primary_key]["fragment_id"] == facts.old_fragment
    assert rows[cont_key]["content"] == TARGET_DELIVERED
    assert _topic_of_fragment(app, rows[cont_key]["fragment_id"]) == facts.target_topic
    # 旧提问仍在旧话题、目标话题里没有原问题副本。
    assert _fragment(app, facts.user_message_id) == facts.old_fragment
    assert [m["role"] for m in _messages(app, facts.target_topic) if m["content"] != "目标话题自己的记忆标记-TARGET-VISIBLE"] == ["assistant"]
