# -*- coding: utf-8 -*-
"""Phase 3C · Agent B：交付正文后 ask_user 暂停 / 续作（契约 §7）。

交付后的正文 append-only：ask_user 暂停只丢弃「当前这一次调用」的正文，之前已经
正式交付的逻辑答案必须落库（question_paused trace 标签仍保留）；暂停轮不以
formal_answer=False 丢掉已交付正文；空正文的旧式暂停仍不落任何正文；plan 档
delivery_body_suppressed 仍完整抑制落库；续作轮沿用既有 question_resume 机制，
是新的轮次 / 新逻辑答案身份（不重复用户输入、不合并旧答案 key）。

只用真实 AppContext + SQLite + TurnOrchestrator.persist（公开入口）+ fake result /
fake loop，不联网、不调真实模型。
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from agent.api.bus import EventBus
from agent.config import Settings
from agent.core.answer_segments import join_answer_segments
from agent.core.turn import short_turn_id
from agent.credentials.store import MemoryKeyring
from agent.services import topic_recovery
from agent.services.answer_segments import AnswerSegmentStore
from agent.services.app import AppContext
from agent.services.turn_orchestrator import TurnOrchestrator, _Plan
from agent.storage.db import connect
from agent.storage.migrate import apply_migrations

TURN = "turn_p3c_b_ask"
DELIVERED_A = "已经正式交付给用户的 A 段正文"
QUESTION_GROUP = "qgrp_p3c_b_1"
TOPIC_NAME = "交付后提问话题"


@pytest.fixture()
def app(tmp_path) -> AppContext:
    conn = connect(tmp_path / "p3c_b_ask.db")
    apply_migrations(conn)
    ctx = AppContext(Settings(data_dir=tmp_path), conn, EventBus())
    ctx.credentials._kr = MemoryKeyring()
    return ctx


class _Trace:
    def __init__(self) -> None:
        self.writes: list[tuple] = []

    def write(self, key, value) -> None:  # noqa: ANN001
        self.writes.append((key, value))

    def values(self, key: str) -> list:
        return [v for k, v in self.writes if k == key]


def _prepare(app: AppContext, *, turn_id: str = TURN):
    topic_id = app.topics.nodes.create_topic(TOPIC_NAME).id
    fragment = app.fragments.get_or_create_open(topic_id)
    app.bindings.record_binding(turn_id, topic_id, fragment_id=fragment.id)
    user_message_id, _ = app.memory.append_message(
        topic_id=topic_id,
        role="user",
        content="帮我规划行程",
        content_type="text",
        model="fake-user",
        turn_id=turn_id,
    )
    ctx = SimpleNamespace(
        turn_id=turn_id,
        user_message_id=user_message_id,
        bound_topic=topic_id,
        bound_fragment_id=fragment.id,
        current_topic=topic_id,
        mode="normal",
        trace=_Trace(),
        loop=None,
    )
    ctx.answer_store = AnswerSegmentStore(app, ctx)
    return ctx, topic_id, fragment.id, user_message_id


def _answer(text_a: str, text_b: str | None = None, *, turn_id: str = TURN) -> dict:
    short = short_turn_id(turn_id)
    chunks = [text_a] + ([text_b] if text_b is not None else [])
    segments = [
        {
            "segment_id": f"dl_{short}_{i + 1}",
            "delta_id": f"dl_{short}_{i + 1}",
            "answer_id": f"ans_{short}",
            "sequence": i + 1,
            "topic_id": None,
            "content": chunk,
            "status": "complete",
            "delivery_epoch": 1,
            "created_at": "",
            "tool_call_ids": [],
        }
        for i, chunk in enumerate(chunks)
    ]
    return {
        "answer_id": f"ans_{short}",
        "topic_id": None,
        "delivery_epoch": 1,
        "status": "complete",
        "content": join_answer_segments(chunks),
        "segments": segments,
    }


def _paused_result(answers: list[dict], *, suppress: bool = False, final_content: str | None = None):
    return SimpleNamespace(
        final_content="",
        final_answer_id=None,
        final_delivery_status="paused",
        formal_answer=False,
        paused_for_questions=True,
        question_group_id=QUESTION_GROUP,
        delivery_body_suppressed=suppress,
        verification=None,
        final_annotation=None,
        answers=answers,
        segments=[seg for a in answers for seg in a["segments"]],
    )


def _rows(app: AppContext, turn_id: str = TURN) -> list[dict]:
    return [
        dict(row)
        for row in app.conn.execute(
            "SELECT id, role, content, answer_key, fragment_id, turn_id, raw FROM messages "
            "WHERE role = 'assistant' AND turn_id = ? ORDER BY created_at, id",
            (turn_id,),
        )
    ]


def _user_rows(app: AppContext, turn_id: str = TURN) -> list[dict]:
    return [
        dict(row)
        for row in app.conn.execute(
            "SELECT id, role, content, content_type, raw FROM messages WHERE role='user' AND turn_id = ? ORDER BY created_at, id",
            (turn_id,),
        )
    ]


async def test_paused_after_delivered_answer_saves_it_and_keeps_question_paused_trace(app):
    ctx, topic_id, fragment_id, user_message_id = _prepare(app)
    answer = _answer(DELIVERED_A)
    result = _paused_result([answer])
    # 交付过的 truth：store 有 sealed snapshot + ctx.answer_delivered。
    ctx.answer_delivered = True
    assert await ctx.answer_store.stage(
        turn_id=TURN,
        user_message_id=user_message_id,
        answers=[{**answer, "topic_id": topic_id, "status": "sealed"}],
        status="sealed",
        force=True,
    )
    orch = TurnOrchestrator(app)
    final_topic = await orch.persist(ctx, SimpleNamespace(model="fake-p3c-b"), _Plan(topic=topic_id), result)
    assert final_topic == topic_id
    rows = _rows(app)
    assert len(rows) == 1, "A（已交付正文）在暂停轮必须落库；只有当前 ask_user 调用正文被丢弃"
    assert rows[0]["content"] == DELIVERED_A
    assert rows[0]["answer_key"] == topic_recovery.answer_key_for(TURN, user_message_id=user_message_id)
    assert rows[0]["fragment_id"] == fragment_id
    # 仍带 question_paused trace 标签（既有口径），不是 no_formal_answer / 无消息。
    assert "question_paused" in ctx.trace.values("messages")
    assert "no_formal_answer" not in ctx.trace.values("messages")
    assert ctx.position_fragment_id == fragment_id
    assert ctx.final_content == DELIVERED_A, "paused 轮 final_content 也保留已交付 A"
    # 暂存行被同一保存事务收口。
    snap = ctx.answer_store.get(turn_id=TURN, user_message_id=user_message_id)
    assert snap is not None and snap["status"] == "answered"
    # 数据库暂停事实：轮次绑定收尾、原用户消息仍只有一条。
    assert app.bindings.binding_for(TURN).write_state == "closed"
    assert len(_user_rows(app)) == 1
    # 结果里的 answers 也带回保存后的 message_id（供 TURN_END 校准）。
    assert answer["message_id"] == rows[0]["id"]


async def test_paused_after_delivered_multi_segment_saves_one_merged_message(app):
    ctx, topic_id, fragment_id, user_message_id = _prepare(app)
    answer = _answer("先说明已知条件。", "再说下一步：需要你选择其中一个方案。")
    orch = TurnOrchestrator(app)
    await orch.persist(ctx, SimpleNamespace(model="fake-p3c-b"), _Plan(topic=topic_id), _paused_result([answer]))
    rows = _rows(app)
    assert len(rows) == 1
    assert rows[0]["content"] == "先说明已知条件。\n\n再说下一步：需要你选择其中一个方案。"
    assert "question_paused" in ctx.trace.values("messages")


async def test_paused_after_only_question_without_delivery_still_saves_nothing(app):
    ctx, topic_id, fragment_id, user_message_id = _prepare(app)
    result = _paused_result([])
    orch = TurnOrchestrator(app)
    await orch.persist(ctx, SimpleNamespace(model="fake-p3c-b"), _Plan(topic=topic_id), result)
    assert _rows(app) == []
    assert "question_paused" in ctx.trace.values("messages")
    assert "no_formal_answer" not in ctx.trace.values("messages")
    assert app.bindings.binding_for(TURN).write_state == "closed"
    assert ctx.position_fragment_id == fragment_id


async def test_paused_legacy_result_with_content_but_no_answers_still_skips(app):
    """旧式 paused 结果（没有 answers 字段，却有非空的 final_content）：既有行为
    是暂停轮不落正式回答；没有已交付段落事实时不把它当成交付过的 A。"""
    ctx, topic_id, _fragment_id, _user_message_id = _prepare(app)
    result = SimpleNamespace(
        final_content="这段正文不能落库（旧式暂停）",
        final_delivery_status="paused",
        formal_answer=False,
        paused_for_questions=True,
        question_group_id=QUESTION_GROUP,
        delivery_body_suppressed=False,
        verification=None,
        final_annotation=None,
    )
    orch = TurnOrchestrator(app)
    await orch.persist(ctx, SimpleNamespace(model="fake-p3c-b"), _Plan(topic=topic_id), result)
    assert _rows(app) == []
    assert "question_paused" in ctx.trace.values("messages")


async def test_plan_delivery_suppressed_body_is_never_saved_even_if_result_has_answers(app):
    ctx, topic_id, _fragment_id, _user_message_id = _prepare(app)
    # 规划轮成功提问 / 提案：loop 已丢弃当前调用正文；即使 result 意外携带 answers，
    # orchestrator 的既有 delivery_body_suppressed 门禁优先，绝不落库。
    answer = _answer("规划轮正文不能落库")
    answer["topic_id"] = topic_id
    orch = TurnOrchestrator(app)
    await orch.persist(
        ctx,
        SimpleNamespace(model="fake-p3c-b"),
        _Plan(topic=topic_id),
        _paused_result([answer], suppress=True),
    )
    assert _rows(app) == []
    assert "delivery_body_suppressed" in ctx.trace.values("messages")


async def test_interactive_no_reply_rule_only_when_no_content(app):
    ctx, topic_id, fragment_id, user_message_id = _prepare(app)
    ctx.mode = "interactive"
    orch = TurnOrchestrator(app)
    # 1) 无内容：保持 allow_no_answer → 不落空助手消息、trace interactive_no_reply。
    no_reply = SimpleNamespace(
        final_content="", final_delivery_status="complete", formal_answer=True,
        paused_for_questions=False, delivery_body_suppressed=False, verification=None,
        final_annotation=None, answers=[],
    )
    await orch.persist(ctx, SimpleNamespace(model="fake-p3c-b"), _Plan(topic=topic_id), no_reply)
    assert _rows(app) == []
    assert "interactive_no_reply" in ctx.trace.values("messages")
    # 2) 有已交付正文（即使 final_content 为空但 answers 有内容）：必须落库。
    ctx2, topic2, _f2, message2 = _prepare(app, turn_id="turn_p3c_b_ask_i2")
    ctx2.mode = "interactive"
    answer = _answer("互动聊天的已交付回答", turn_id="turn_p3c_b_ask_i2")
    answer["topic_id"] = topic2
    delivered = SimpleNamespace(
        final_content=answer["content"], final_delivery_status="complete", formal_answer=True,
        paused_for_questions=False, delivery_body_suppressed=False, verification=None,
        final_annotation=None, answers=[answer], segments=answer["segments"],
    )
    await orch.persist(ctx2, SimpleNamespace(model="fake-p3c-b"), _Plan(topic=topic2), delivered)
    rows = _rows(app, "turn_p3c_b_ask_i2")
    assert len(rows) == 1 and rows[0]["content"] == "互动聊天的已交付回答"


# ── ask_user 失败（不暂停）→ 续作继续同一答案：不落重复 / 不丢正文 ────────


async def test_ask_user_question_does_not_create_extra_answer_identity_or_skip_delivery_save(app):
    """暂停只是同一逻辑答案的一次「当前调用正文丢弃」，不是新的答案身份的墓碑：
    A 落库 key 仍是主答案 key；不产生第二条同内容消息；续作轮是另一轮 turn_id / 新 key。"""
    ctx, topic_id, fragment_id, user_message_id = _prepare(app)
    answer = _answer(DELIVERED_A)
    orch = TurnOrchestrator(app)
    await orch.persist(ctx, SimpleNamespace(model="fake-p3c-b"), _Plan(topic=topic_id), _paused_result([answer]))
    # 同一轮重放 persist（网络 / 重试）→ 同一消息复用，不新增第二条。
    await orch.persist(ctx, SimpleNamespace(model="fake-p3c-b"), _Plan(topic=topic_id), _paused_result([answer]))
    assert len(_rows(app)) == 1
    # 续作轮：新 turn / 新原程序消息（question_resume），独立落库；旧 A 消息保持原样。
    resume_turn = "turn_p3c_b_ask_resume"
    resume_user_id, _ = app.memory.append_message(
        topic_id=topic_id,
        role="user",
        content="用户补答：选方案二",
        content_type="question_resume",
        raw={"question_resume": {"group_id": QUESTION_GROUP}},
        model="fake-user",
        fragment_id=fragment_id,
        turn_id=resume_turn,
    )
    app.bindings.record_binding(resume_turn, topic_id, fragment_id=fragment_id)
    ctx2 = SimpleNamespace(
        turn_id=resume_turn, user_message_id=resume_user_id, bound_topic=topic_id,
        bound_fragment_id=fragment_id, current_topic=topic_id, mode="normal", trace=_Trace(),
    )
    resumed_answer = _answer("根据你的选择继续给出的回答", turn_id=resume_turn)
    resumed_answer["topic_id"] = topic_id
    resumed = SimpleNamespace(
        final_content=resumed_answer["content"], final_answer_id=resumed_answer["segments"][-1]["segment_id"],
        final_delivery_status="complete", formal_answer=True, paused_for_questions=False,
        delivery_body_suppressed=False, verification=None, final_annotation=None,
        answers=[resumed_answer], segments=resumed_answer["segments"],
    )
    await orch.persist(ctx2, SimpleNamespace(model="fake-p3c-b"), _Plan(topic=topic_id), resumed)
    old_rows = _rows(app, TURN)
    new_rows = _rows(app, resume_turn)
    assert len(old_rows) == 1 and old_rows[0]["content"] == DELIVERED_A
    assert len(new_rows) == 1 and new_rows[0]["content"] == resumed_answer["content"]
    assert old_rows[0]["answer_key"] != new_rows[0]["answer_key"]
    assert new_rows[0]["answer_key"] == topic_recovery.answer_key_for(
        resume_turn, user_message_id=resume_user_id
    )
    # 用户输入事实：原问题一条 + 续作用的程序消息一条，没有重复的普通用户消息。
    users = [
        (u["turn_id"], u["content"], u["content_type"])
        for u in app.conn.execute("SELECT turn_id, content, content_type FROM messages WHERE role='user'")
    ]
    assert set(users) == {
        (TURN, "帮我规划行程", "text"),
        (resume_turn, "用户补答：选方案二", "question_resume"),
    }
    assert len(users) == 2
