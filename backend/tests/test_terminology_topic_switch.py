# -*- coding: utf-8 -*-
"""术语接入 · 话题切换 A→B 的完成标准（讨论归属 / 板面归属 / 回答依据）。

契约：C:\\Users\\zxy\\Downloads\\QIO-Terminology.md §五「已切换话题」的完成标准。
本文件只补现有大文件没钉住的三件事，其余交给既有用例：

* test_topic_application_flow.py：确认前不执行、确认后改归属、system 换成目标话题、
  失败如实上报（本文件复用它的 ScriptedAdapter / FakeApprovals / _prepare_turn 形状）；
* test_topic_application_approval.py：审批通道与单次消费；
* test_fu3_chat_topic_binding.py：续作只认原提交保存的话题；
* test_r29_topic_board.py：一话题一板、并发收敛。

新增断言（现有用例没覆盖的部分）：

1. **板面归属**：话题 A / B 各有一块自己的板；确认后「当前话题=B」解析到的就是 B 的板，
   A 的板仍是 A 的（切换只改讨论位置，不改板面归属）；
2. **重建后的 B 上下文不含 A 的标记**：用真实 orchestrator.rebuild_system_after_topic_application
   装配目标话题（不是假字符串），B 的记忆标记在 system 里、A 的标记不在；
3. **A 的独立提交仍按 A 的记录处理**：切换后按 A 的提交显式续作，解析出的仍是 A 的话题；
4. **上下文装配失败**：按真实阶段 context_prepare 上报、保留恢复记录、B 的正式回答零发布。

不联网、不用真实 Key；只用 fake adapter + 真实 SQLite。

运行：cd backend; ./.venv/Scripts/python.exe -m pytest tests/test_terminology_topic_switch.py -q
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from agent.adapters.base import ChatMessage
from agent.api.bus import EventBus
from agent.api.events import EventType
from agent.config import Settings
from agent.core.loop import AgentLoop
from agent.credentials.store import MemoryKeyring
from agent.interactive import board_store, submission
from agent.services import topic_recovery
from agent.services.app import AppContext
from agent.services.topic_application import TopicApplicationBridge
from agent.services.turn_orchestrator import TurnOrchestrator
from agent.storage.db import connect
from agent.storage.migrate import apply_migrations

from test_p3_b_support import add_submission
from test_topic_application_flow import (
    FakeApprovals,
    ScriptedAdapter,
    _prepare_turn,
    _switch_call,
    _wait_until,
)

ANSWER_MARKER = "[[QIO:ANSWER]]"

TOPIC_A_NAME = "话题甲·甲标记"
TOPIC_B_NAME = "话题乙·乙标记"
MARKER_A = "只在甲话题出现的材料：甲标记-ONLY-A"
MARKER_B = "只在乙话题出现的材料：乙标记-ONLY-B"
QUESTION = "我们换成乙话题接着说这件事"


# ---------------------------------------------------------------------------
# 脚手架（与 test_topic_application_flow.py 同一形状：真实 AppContext + 真桥）
# ---------------------------------------------------------------------------


@pytest.fixture()
def app(tmp_path) -> AppContext:
    conn = connect(tmp_path / "term_topic_switch.db")
    apply_migrations(conn)
    ctx = AppContext(Settings(data_dir=tmp_path), conn, EventBus())
    ctx.credentials._kr = MemoryKeyring()
    return ctx


def _topic(app: AppContext, name: str) -> str:
    return app.topics.nodes.create_topic(name).id


def _board(app: AppContext, topic_id: str) -> str:
    """话题的板面（与 GET /api/interactive/topics/{id}/board 同一个解析函数）。"""
    return str(board_store.ensure_topic_board(app.conn, topic_id)["boardId"])


def _binding(app: AppContext, turn_id: str):
    return app.bindings.binding_for(turn_id)


def _message_fragment(app: AppContext, message_id: str) -> str | None:
    row = app.conn.execute(
        "SELECT fragment_id FROM messages WHERE id = ?", (message_id,)
    ).fetchone()
    return row["fragment_id"] if row is not None else None


def _seed_history(app: AppContext, topic_id: str, content: str) -> str:
    app.fragments.get_or_create_open(topic_id)
    message_id, _closed = app.memory.append_message(
        topic_id=topic_id,
        role="user",
        content=content,
        content_type="text",
        model="fake",
        turn_id="turn_history",
    )
    return message_id


def _events(app: AppContext) -> list:
    captured: list = []
    original = app.bus.publish

    async def spy(event):
        captured.append(event)
        await original(event)

    app.bus.publish = spy
    return captured


def _formal(events: list) -> list[dict]:
    out: list[dict] = []
    for event in events:
        if getattr(event, "type", None) != EventType.ASSISTANT:
            continue
        data = dict(getattr(event, "data", None) or {})
        if not data.get("interim"):
            out.append(data)
    return out


def _errors(events: list, code: str) -> list[dict]:
    return [
        dict(getattr(event, "data", None) or {})
        for event in events
        if getattr(event, "type", None) == EventType.ERROR
        and (event.data or {}).get("code") == code
    ]


def _bridge(app: AppContext, ctx, adapter, approvals: FakeApprovals):
    """真桥：rebind / rebuild 都走生产 orchestrator，不用假字符串。"""
    app.approvals = approvals
    orch = TurnOrchestrator(app)
    plan = SimpleNamespace(prediction=SimpleNamespace(backend_used="rules"))
    phases: list[str] = []

    bridge = TopicApplicationBridge(
        app,
        ctx,
        adapter=adapter,
        plan=plan,
        rebind_turn=lambda topic_id: orch.rebind_turn_to_topic(ctx, topic_id),
        rebuild_system=lambda topic_id: orch.rebuild_system_after_topic_application(
            ctx, adapter, plan, topic_id
        ),
        set_phase=lambda phase: phases.append(str(phase)),
    )
    return bridge, phases


def _loop(app: AppContext, adapter, approvals: FakeApprovals, bridge) -> AgentLoop:
    return AgentLoop(
        adapter,
        app.registry,
        app.bus,
        approvals=approvals,
        topic_application=bridge,
        turn_id="turn_topic_app",
    )


def _seed_interactive_turn(app: AppContext, topic_id: str):
    """A 上的互动轮：真实 turn 上下文 + 绑定 + 互动模式（_prepare_turn 的原形状）。"""
    ctx, _fragment = _prepare_turn(app, message=QUESTION, topic_id=topic_id)
    ctx.mode = "interactive"
    # TurnContext 生产实例由 loop 装配 trace；这里没有 loop，显式置空（rebind 会跳过写 trace）。
    ctx.trace = None
    return ctx


def _initial_messages() -> list:
    """初始 system 故意带 A 的标记：重建必须把它换掉，不能沿用旧上下文。"""
    return [
        ChatMessage(role="system", content=f"旧上下文：{MARKER_A}"),
        ChatMessage(role="user", content=QUESTION),
    ]


# ---------------------------------------------------------------------------
# 1) 确认后：当前话题 / 板面 / 重建上下文 / 轮次绑定 全部对齐 B
# ---------------------------------------------------------------------------


async def test_confirmed_switch_aligns_topic_board_turn_binding_and_rebuilt_context(app):
    topic_a = _topic(app, TOPIC_A_NAME)
    topic_b = _topic(app, TOPIC_B_NAME)
    board_a = _board(app, topic_a)
    board_b = _board(app, topic_b)
    assert board_a != board_b, "一话题一板：A/B 必须是两块不同的板"

    # 两个话题各有一条只属于自己的记忆标记（B 的回答依据只能来自 B 的装配）。
    a_marker_id = _seed_history(app, topic_a, MARKER_A)
    b_marker_id = _seed_history(app, topic_b, MARKER_B)

    # A 原有的独立提交（原话题 + 原板面 + 已保存的续作话题）。
    sub_a = add_submission(app.conn, board_id=board_a, submission_id="sub_a_independent")
    submission.bind_submission_turn(
        app.conn,
        submission_id=sub_a,
        turn_id="turn_a_original",
        resume_state={"kind": "submission", "topicId": topic_a},
    )

    ctx = _seed_interactive_turn(app, topic_a)
    adapter = ScriptedAdapter(
        [
            ("好的，我先确认一下。", [_switch_call("c1", topic_b)]),
            (ANSWER_MARKER + "\n这是乙话题里的正式回答", None),
        ]
    )
    approvals = FakeApprovals(decisions=[{"decision": "approved"}])
    approvals.manual = True
    bridge, phases = _bridge(app, ctx, adapter, approvals)
    loop = _loop(app, adapter, approvals, bridge)
    events = _events(app)

    run = asyncio.create_task(
        loop.run(QUESTION, initial_messages=_initial_messages())
    )
    try:
        await _wait_until(lambda: bool(approvals.requests))

        # ---- 待确认阶段：当前话题仍是 A，没有宣称已切换 ----
        payload = approvals.requests[0]["payload"]
        assert approvals.requests[0]["kind"] == "topic_switch"
        assert payload["from_topic_id"] == topic_a
        assert payload["target_topic_id"] == topic_b
        assert app.navigation.anchors.get_active().topic_id == topic_a
        assert _binding(app, ctx.turn_id).topic_id == topic_a
        assert _message_fragment(app, ctx.user_message_id) == ctx.bound_fragment_id
        assert board_store.board_of_topic(app.conn, topic_a) == board_a
        assert board_store.board_of_topic(app.conn, topic_b) == board_b
        assert _formal(events) == [], "确认前不得发布正式回答"
        assert len(adapter.requests) == 1, "确认前只有一次模型请求（提交申请的那次）"
        print(
            "[topic-switch-evidence] awaiting:"
            f" nav={app.navigation.anchors.get_active().topic_id!r}"
            f" binding={_binding(app, ctx.turn_id).topic_id!r}"
            f" boardA={board_a!r} boardB={board_b!r}"
        )

        approvals.release("approved")
        result = await asyncio.wait_for(run, timeout=20)
    finally:
        if not run.done():
            run.cancel()

    # ---- 确认后：程序导航 / 显示板 / 轮次绑定 / 回答依据 全部是 B ----
    assert result.final_content == "这是乙话题里的正式回答"
    assert app.navigation.anchors.get_active().topic_id == topic_b
    binding = _binding(app, ctx.turn_id)
    assert binding.topic_id == topic_b
    assert _message_fragment(app, ctx.user_message_id) == binding.fragment_id
    target_fragment = app.fragments.get(binding.fragment_id)
    assert target_fragment is not None and target_fragment.topic_id == topic_b

    # 显示的互动板 = 当前话题（B）的板；A 的板仍归属 A，没有被改绑。
    displayed = board_store.resolve_topic_board(app.conn, topic_b)
    assert displayed["topicId"] == topic_b
    assert displayed["boardId"] == board_b
    assert board_store.board_of_topic(app.conn, topic_a) == board_a

    # 重建后的 B 上下文：真装配，不是假字符串；B 标记在、A 标记不在。
    assert len(adapter.requests) >= 2
    rebuilt = str(adapter.requests[1]["messages"][0].content)
    assert adapter.requests[1]["messages"][0].role == "system"
    assert "本轮转到话题" in rebuilt
    assert TOPIC_B_NAME in rebuilt
    assert MARKER_B in rebuilt, "目标话题的短期记忆必须进入重建后的 system"
    assert MARKER_A not in rebuilt, "A 的标记不得冒充 B 的回答依据"
    assert TOPIC_A_NAME not in rebuilt, "重建后的 system 不得仍指向 A"
    # 互动模式的重建 system 同样带互动政策（同一轮的模式规则不因换题丢失）。
    from agent import prompts

    assert rebuilt.count(prompts.PROMPTS["INTERACTIVE_POLICY"].splitlines()[0]) == 1

    assert [data["content"] for data in _formal(events)] == [
        "这是乙话题里的正式回答"
    ], "正式回答只出现一次"
    # 阶段事实：上下文准备完成才进 ANSWERABLE（只有它能发布正式正文）。
    assert loop.topic_phase.value == "answerable"
    assert phases == [
        "TopicPhase.AWAITING_CONFIRMATION",
        "TopicPhase.EXECUTING",
        "TopicPhase.CONTEXT_PREPARING",
    ]
    print(
        "[topic-switch-evidence] after:"
        f" nav={app.navigation.anchors.get_active().topic_id!r}"
        f" binding={binding.topic_id!r} fragment={binding.fragment_id!r}"
        f" displayed_board={displayed['boardId']!r}"
        f" markers={{'B': {MARKER_B in rebuilt}, 'A': {MARKER_A in rebuilt}}}"
        f" phases={phases!r} loop_phase={loop.topic_phase.value!r}"
    )

    # A 原有的独立提交仍按 A 的记录处理：显式续作用保存的话题，不被当前话题覆盖。
    row = app.conn.execute(
        "SELECT board_id, turn_id FROM board_submissions WHERE id = ?", (sub_a,)
    ).fetchone()
    assert row["board_id"] == board_a and row["turn_id"] == "turn_a_original"
    resolved = submission.resolve_chat_binding(
        app.conn,
        mode="interactive",
        board_id=board_a,
        submission_id=sub_a,
        current_topic=topic_b,
    )
    assert resolved["topicId"] == topic_a, "A 的提交续作仍以 A 为归属"
    assert resolved["resume"] is True

    # B 上的新互动轮：没有旧提交绑定时按当前话题 B 解析到 B 的板面，
    # 不会因为刚从 A 切过来就沿用 A 的板。
    new_interactive = submission.resolve_chat_binding(
        app.conn,
        mode="interactive",
        board_id=board_b,
        submission_id="",
        current_topic=topic_b,
    )
    assert new_interactive["topicId"] == topic_b
    assert new_interactive["resume"] is False
    assert a_marker_id and b_marker_id, "两条话题历史标记都必须真实写入"


# ---------------------------------------------------------------------------
# 2) 上下文装配失败：真实阶段上报、保留恢复入口、B 的正式回答零发布
# ---------------------------------------------------------------------------


async def test_context_prepare_failure_keeps_recovery_and_publishes_no_answer(app, monkeypatch):
    topic_a = _topic(app, TOPIC_A_NAME)
    topic_b = _topic(app, TOPIC_B_NAME)
    _board(app, topic_a)
    board_b = _board(app, topic_b)
    _seed_history(app, topic_b, MARKER_B)

    ctx = _seed_interactive_turn(app, topic_a)
    adapter = ScriptedAdapter(
        [
            (None, [_switch_call("c1", topic_b)]),
            (ANSWER_MARKER + "\n不应出现的乙话题回答", None),
        ]
    )
    approvals = FakeApprovals(decisions=[{"decision": "approved"}])
    bridge, _phases = _bridge(app, ctx, adapter, approvals)
    loop = _loop(app, adapter, approvals, bridge)
    events = _events(app)

    # 模拟目标上下文装配失败：打断真实装配器（不是伪造状态）。
    def _boom(*args, **kwargs):  # noqa: ANN002, ANN003
        raise RuntimeError("注入：目标话题上下文装配失败")

    monkeypatch.setattr(app.context_assembler, "build_context_blocks", _boom)

    result = await asyncio.wait_for(
        loop.run(QUESTION, initial_messages=_initial_messages()),
        timeout=20,
    )

    # 工具真实执行 → 导航与归属已在 B；失败的是「回答准备」这一步。
    assert app.navigation.anchors.get_active().topic_id == topic_b
    assert _binding(app, ctx.turn_id).topic_id == topic_b
    assert board_store.board_of_topic(app.conn, topic_b) == board_b, "板面归属不因装配失败回滚"

    # B 的正式回答不发布，也没有用旧 system 回答。
    assert _formal(events) == [], "上下文装配失败不得发布正式回答"
    assert result.final_content is None
    assert result.formal_answer is False
    assert adapter.calls == 1, "装配失败后不得再发起模型调用"

    # 按真实阶段上报 + 恢复入口保留。
    errors = _errors(events, "topic_context_prepare_failed")
    assert errors, "必须发出可观察的 topic_context_prepare_failed"
    assert errors[0]["recovery"]["failed_stage"] == "context_prepare"
    record_id = errors[0]["recovery"]["record_id"]
    stored = topic_recovery.get_record(app, record_id)
    assert stored is not None
    assert stored["status"] == "pending"
    assert stored["failed_stage"] == "context_prepare"
    assert stored["topic_id"] == topic_b
    assert stored["turn_id"] == ctx.turn_id
    assert stored["user_message_id"] == ctx.user_message_id
    assert errors[0]["recovery"]["retryable"] is True
    print(
        "[topic-switch-evidence] failure:"
        f" nav={app.navigation.anchors.get_active().topic_id!r}"
        f" binding={_binding(app, ctx.turn_id).topic_id!r}"
        f" failed_stage={stored['failed_stage']!r}"
        f" recovery={stored['status']!r} formal_answers={len(_formal(events))}"
    )


def test_topic_policy_separates_switched_from_answer_preparation_failure():
    """话题规则必须按程序阶段区分：批准前仍在 A、导航后已到 B、准备失败不等于未切换。"""
    from agent import prompts

    text = prompts.PROMPTS["TOPIC_POLICY"]
    assert "等待批准时仍在原话题" in text
    assert "导航落实后当前位置已到目标话题" in text
    assert "可以说已经切换" in text
    assert "已切换到目标话题，回答准备失败" in text
    assert "正式回答等待恢复" in text
    assert "若导航本身失败" in text
    assert "不宣称已经切换" in text
