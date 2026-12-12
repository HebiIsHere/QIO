# -*- coding: utf-8 -*-
"""B 定向测试：问答续作的 reserve → 写绑定 → activate 顺序与「只放行一次」。

口径（契约 docs/ask-user-contract-20261212.md §6）：

* `AppContext.start_question_continuation(group)` 是**同步**函数，直接返回 dict；
* 只按库中真实状态判断：state=="answered"、continuation_turn_id 为空；
* reserve() 拿到 turn → 写续作绑定（service.mark_continuation_turn）→ 才 activate()；
* 同一组只放行一次；失败返回 {ok:false, state:"failed", code, reason, retryable:true}，
  答案保留、可重试；
* 续作消息是程序消息（message_kind=question_resume），含原请求 / 逐题问答 /
  「已保存结果在话题历史里」；轮次事实带 question_group_id / question_answers /
  board_delivery。

只跑本文件：cd backend && uv run --frozen pytest tests/test_ask_user_resume.py -q
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from agent.api.bus import EventBus
from agent.config import Settings
from agent.interactive import intent_service as interactive_intents
from agent.interactive import program_turn_retry
from agent.interactive import records as interactive_records
from agent.interactive import submission as interactive_submission
from agent.questions import models as question_models
from agent.questions import service as question_service
from agent.services.app import AppContext
from agent.services.turn_orchestrator import _user_message_facts

from test_p3_a_support import BOARD, add_submission, make_board
from test_p3_b_support import intent_spec


class _Turns:
    """记录顺序的 TurnManager 替身（reserve / activate / abandon）。"""

    def __init__(self, *, fail_reserve: bool = False) -> None:
        self.calls: list[tuple] = []
        self.turns: list[SimpleNamespace] = []
        self.fail_reserve = fail_reserve

    def reserve(self, message, topic_id=None, *, request_id=None, **kwargs):  # noqa: ANN001
        if self.fail_reserve:
            raise RuntimeError("journal write failed")
        self.calls.append(("reserve", request_id))
        turn = SimpleNamespace(
            turn_id=f"turn_resume_{len(self.turns) + 1}",
            message=message,
            initial_topic=topic_id,
            current_topic=topic_id,
        )
        self.turns.append(turn)
        return turn

    def activate(self, turn) -> None:  # noqa: ANN001
        self.calls.append(("activate", turn.turn_id))

    def abandon(self, turn, *, reason: str = "") -> None:  # noqa: ANN001
        self.calls.append(("abandon", turn.turn_id, reason))


@pytest.fixture()
def app_ctx(db_conn, tmp_path):
    return AppContext(Settings(data_dir=tmp_path), db_conn, EventBus())


@pytest.fixture()
def turns(app_ctx):
    replacement = _Turns()
    app_ctx.turns = replacement
    return replacement


@pytest.fixture()
def marks(monkeypatch):
    recorder: list[tuple] = []

    def _mark(conn, group_id, turn_id):  # noqa: ANN001
        recorder.append((group_id, turn_id))

    # 本分支里 A 的 service 还是冻结骨架（mark_continuation_turn 在 A 的分支上实现）：
    # raising=False 让定向测试在两边都能跑，断言的是 B 的调用顺序与参数。
    monkeypatch.setattr(
        question_service, "mark_continuation_turn", _mark, raising=False
    )
    return recorder


def _group(**overrides) -> question_models.QuestionGroup:
    values = dict(
        group_id="qgrp_resume_1",
        instance_id="qio_test_instance",
        turn_id="turn_original",
        topic_id="topic_1",
        mode="normal",
        delivery="chat",
        origin_message="帮我整理这份材料",
        intro="补齐两个关键点",
        questions=[
            question_models.Question(
                question_id="q1", kind="text", prompt="这次要覆盖哪些场景？"
            ),
            question_models.Question(
                question_id="q2",
                kind="choice",
                prompt="放到哪个板面？",
                options=[
                    question_models.QuestionOption(option_id="o1", label="当前板面"),
                    question_models.QuestionOption(option_id="o2", label="新建板面"),
                ],
            ),
        ],
        answers=[
            question_models.AnswerItem(question_id="q1", text="登录与支付"),
            question_models.AnswerItem(question_id="q2", option_ids=["o1"]),
        ],
        state="answered",
    )
    values.update(overrides)
    return question_models.QuestionGroup(**values)


def test_start_question_continuation_reserve_bind_activate_in_order(
    app_ctx, turns, marks
):
    group = _group()
    result = app_ctx.start_question_continuation(group)

    assert result["ok"] is True
    assert result["state"] == "started"
    assert result["turnId"] == "turn_resume_1"
    assert result["retryable"] is False
    # 顺序：reserve → mark_continuation_turn → activate
    assert turns.calls == [
        ("reserve", "qresume:qgrp_resume_1"),
        ("activate", "turn_resume_1"),
    ]
    assert marks == [("qgrp_resume_1", "turn_resume_1")]
    turn = turns.turns[0]
    # 普通轮继承原话题
    assert turn.current_topic == "topic_1"
    # 程序消息 + 问答续作事实
    assert turn.message_kind == interactive_records.KIND_QUESTION_RESUME
    assert turn.message_label == "问答续作"
    assert turn.question_group_id == "qgrp_resume_1"
    assert [item["questionId"] for item in turn.question_answers] == ["q1", "q2"]
    assert turn.question_resume_facts["delivery"] == "chat"
    assert turn.board_delivery == "chat"
    # 续作消息：原请求 + 逐题问答 + 已保存结果指引
    message = turn.message
    assert "帮我整理这份材料" in message
    assert "这次要覆盖哪些场景？" in message
    assert "登录与支付" in message
    assert "当前板面" in message
    assert "已保存结果在话题历史里" in message
    assert "不要重复" in message


def test_interactive_plan_group_inherits_board_and_delivery(app_ctx, turns, marks):
    group = _group(
        mode="interactive",
        delivery="plan",
        board_id="board_1",
        submission_id="sub_1",
    )
    result = app_ctx.start_question_continuation(group)

    assert result["ok"] is True
    turn = turns.turns[0]
    assert turn.mode == "interactive"
    assert turn.board_id == "board_1"
    assert turn.board_submission_id == "sub_1"
    assert turn.board_topic_id == "topic_1"
    assert turn.board_resume is True
    assert turn.board_delivery == "plan"
    # 规划交付轮的续作消息要说明「只出意图卡」
    assert "只呈现意图卡" in turn.message


def test_already_started_group_is_not_activated_again(app_ctx, turns, marks):
    group = _group(continuation_turn_id="turn_resume_old")
    result = app_ctx.start_question_continuation(group)

    assert result["ok"] is False
    assert result["state"] == "failed"
    assert result["code"] == question_models.CODE_CONTINUATION_NOT_READY
    assert result["retryable"] is False
    assert turns.calls == []
    assert marks == []


def test_unanswered_group_cannot_start_continuation(app_ctx, turns, marks):
    result = app_ctx.start_question_continuation(_group(state="waiting"))

    assert result["ok"] is False
    assert result["state"] == "failed"
    assert result["retryable"] is False
    assert turns.calls == []


def test_inflight_group_is_refused_with_retryable_failure(app_ctx, turns, marks):
    app_ctx._question_continuations.add("qgrp_resume_1")
    try:
        result = app_ctx.start_question_continuation(_group())
    finally:
        app_ctx._question_continuations.discard("qgrp_resume_1")

    assert result["ok"] is False
    assert result["retryable"] is True
    assert turns.calls == []


def test_reserve_failure_returns_retryable_failure_without_activate(
    app_ctx, marks
):
    app_ctx.turns = _Turns(fail_reserve=True)
    result = app_ctx.start_question_continuation(_group())

    assert result["ok"] is False
    assert result["state"] == "failed"
    assert result["retryable"] is True
    assert "主循环没有受理" in result["reason"]
    assert marks == []


def test_binding_failure_abandons_reserved_turn(app_ctx, turns, monkeypatch):
    def _boom(conn, group_id, turn_id):  # noqa: ANN001
        raise RuntimeError("bind failed")

    monkeypatch.setattr(
        question_service, "mark_continuation_turn", _boom, raising=False
    )
    result = app_ctx.start_question_continuation(_group())

    assert result["ok"] is False
    assert result["state"] == "failed"
    assert result["retryable"] is True
    # 预留被丢弃，绝不 activate（同一组不会开两轮）
    assert turns.calls[0][0] == "reserve"
    assert turns.calls[-1][0] == "abandon"
    assert ("activate", "turn_resume_1") not in turns.calls


def test_execute_round_continuation_inherits_active_intent_claims(
    app_ctx, turns, marks
):
    """执行轮暂停：续作轮接管活跃意图认领，续作收尾时才能正常释放/对账。"""
    conn = app_ctx.conn
    make_board(conn)
    sid = add_submission(conn)
    proposed = interactive_intents.propose_intents(
        conn, board_id=BOARD, submission_id=sid, intents=[intent_spec("a")]
    )
    assert proposed["ok"], proposed
    intent_id = proposed["intents"][0]["intent_id"]
    interactive_submission.claim_intent_turns(
        conn, board_id=BOARD, intent_ids=[intent_id], submission_id=sid
    )
    interactive_submission.bind_claimed_turn(
        conn, intent_ids=[intent_id], turn_id="turn_original"
    )
    group = _group(
        mode="interactive",
        delivery="plan",  # question_groups 只存 chat|plan，execute 由活跃认领还原
        board_id=BOARD,
        submission_id=sid,
        turn_id="turn_original",
        topic_id="topic_1",
    )

    result = app_ctx.start_question_continuation(group)

    assert result["ok"] is True
    turn = turns.turns[0]
    assert tuple(turn.board_intent_ids) == (intent_id,)
    assert turn.board_delivery == "execute"
    # 续作消息按执行轮说明（不是重新提案）
    assert "执行轮" in turn.message
    row = conn.execute(
        "SELECT turn_id, status FROM board_intent_turns WHERE intent_id = ?",
        (intent_id,),
    ).fetchone()
    assert row["status"] == "active"
    assert row["turn_id"] == "turn_resume_1"


def test_answers_start_continuation_through_real_service(app_ctx, turns):
    """A 的真实 service + B 的续作回调：答案落库 → starting → started + turn_id。"""
    conn = app_ctx.conn
    make_board(conn)
    sid = add_submission(conn)
    created = question_service.create_group(
        conn,
        instance_id=app_ctx.instance_id,
        turn_id="turn_original",
        topic_id="topic_1",
        mode="interactive",
        delivery="plan",
        board_id=BOARD,
        submission_id=sid,
        origin_message="帮我整理这份材料",
        intro="补齐关键点",
        questions=[
            question_models.Question(
                question_id="q1", kind="text", prompt="这次要覆盖哪些场景？"
            )
        ],
    )
    group_id = created["questionGroupId"]

    result = question_service.submit_answers(
        conn,
        group_id,
        answers=[{"questionId": "q1", "text": "登录与支付"}],
        request_id="req_answer_1",
        start_continuation=app_ctx.start_question_continuation,
    )

    assert result["ok"] is True
    assert result["replayed"] is False
    assert result["continuation"]["state"] == "started"
    assert result["continuation"]["turnId"] == "turn_resume_1"
    assert len(turns.turns) == 1
    turn = turns.turns[0]
    assert "登录与支付" in turn.message
    assert turn.mode == "interactive" and turn.board_delivery == "plan"
    # 库里：答案保留 + 续作只放行一次
    group = question_service.get_group(conn, group_id)
    assert group.state == question_models.GROUP_ANSWERED
    assert group.continuation_state == question_models.CONTINUATION_STARTED
    assert group.continuation_turn_id == "turn_resume_1"

    # 同一个 requestId 重放：不再校验、不再启动续作
    replay = question_service.submit_answers(
        conn,
        group_id,
        answers=[{"questionId": "q1", "text": "随便改一下"}],
        request_id="req_answer_1",
        start_continuation=app_ctx.start_question_continuation,
    )
    assert replay["replayed"] is True
    assert len(turns.turns) == 1
    assert len(turns.calls) == 2  # 只有第一次的 reserve + activate


def test_program_turn_retry_inherits_question_resume_facts(app_ctx):
    """重试程序轮：question_resume 的交付方式与问答事实按已落库记录继承。"""
    conn = app_ctx.conn
    make_board(conn)
    sid = add_submission(conn)
    answer = {"questionId": "q1", "text": "登录"}
    raw = {
        interactive_records.QUESTION_RESUME_RAW_KEY: {
            "group_id": "qgrp_retry_1",
            "board_id": BOARD,
            "submission_id": sid,
            "topic_id": "topic_1",
            "mode": "interactive",
            "delivery": "plan",
            "answers": [answer],
        }
    }

    facts = program_turn_retry._question_resume_facts(
        conn, raw=raw, content="【问答续作】", topic_id="topic_1"
    )

    assert facts is not None
    assert facts.content_type == interactive_records.KIND_QUESTION_RESUME
    assert facts.runtime_ok is True
    assert facts.board_delivery == "plan"
    assert facts.question_group_id == "qgrp_retry_1"
    assert facts.question_answers == (answer,)

    turn = SimpleNamespace()
    program_turn_retry.apply_inherited_facts(turn, facts)
    assert turn.board_delivery == "plan"
    assert turn.question_group_id == "qgrp_retry_1"
    assert turn.question_answers == [answer]
    assert turn.message_kind == interactive_records.KIND_QUESTION_RESUME
    assert turn.question_resume_facts["delivery"] == "plan"


def test_question_resume_user_message_facts():
    ctx = SimpleNamespace(
        question_resume_facts={
            "group_id": "qgrp_resume_1",
            "board_id": "board_1",
            "submission_id": "sub_1",
            "topic_id": "topic_1",
            "mode": "interactive",
            "delivery": "plan",
            "answers": [{"questionId": "q1", "text": "登录"}],
        }
    )
    content_type, raw = _user_message_facts(ctx)

    assert content_type == interactive_records.KIND_QUESTION_RESUME
    assert raw[interactive_records.QUESTION_RESUME_RAW_KEY]["group_id"] == "qgrp_resume_1"
    # 重试同一条程序消息：inherited_user_facts 原样重放（不重新推断）
    inherited_raw = {interactive_records.QUESTION_RESUME_RAW_KEY: {"group_id": "g1"}}
    inherited_ctx = SimpleNamespace(
        inherited_user_facts=(
            interactive_records.KIND_QUESTION_RESUME,
            inherited_raw,
        )
    )
    assert _user_message_facts(inherited_ctx) == (
        interactive_records.KIND_QUESTION_RESUME,
        inherited_raw,
    )


def test_plain_turn_keeps_text_content_type():
    ctx = SimpleNamespace()
    assert _user_message_facts(ctx) == ("text", None)
