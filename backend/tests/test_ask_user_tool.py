# -*- coding: utf-8 -*-
"""B 定向测试：ask_user 工具的参数校验、结果形状与「绑定只从 runtime 取」。

口径（契约 docs/ask-user-contract-20261212.md §6）：

* 1..5 题、choice 2..8 个选项、首版单选、题干非空；非法参数是**结构化失败**，
  不落库、不暂停；
* 成功结果固定 ok=True / status="awaiting_input" / protocol_version=1 /
  code="question_pending" / data 含 questionGroupId / state / questions；
* 轮次 / 话题 / 模式 / 交付 / 板面 / 提交 / 原请求**只从 runtime 取**，
  模型自报同名参数会被 extra=forbid 拒绝。

只跑本文件：cd backend && uv run --frozen pytest tests/test_ask_user_tool.py -q
"""

from __future__ import annotations

import pytest

from agent.questions import runtime as question_runtime
from agent.questions import service as question_service
from agent.questions.tool import AskUserTool


def _questions(**overrides):
    item = {
        "kind": "text",
        "prompt": "这次要覆盖哪些场景？",
    }
    item.update(overrides)
    return [item]


class _Recorder:
    """记录 create_group 的真实入参与返回。"""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def __call__(self, conn, **kwargs):
        self.calls.append({"conn": conn, "kwargs": dict(kwargs)})
        questions = [
            question.public() for question in (kwargs.get("questions") or [])
        ]
        return {
            "questionGroupId": "qgrp_test",
            "state": "waiting",
            "mode": kwargs.get("mode") or "normal",
            "delivery": kwargs.get("delivery") or "chat",
            "questions": questions,
        }


class _Bus:
    """收集工具发布的事件（不连真实总线）。"""

    def __init__(self) -> None:
        self.events: list = []

    async def publish(self, event) -> None:  # noqa: ANN001
        self.events.append(event)


@pytest.fixture()
def recorder(monkeypatch):
    rec = _Recorder()
    monkeypatch.setattr(question_service, "create_group", rec)
    return rec


@pytest.fixture()
def tool():
    return AskUserTool(object(), instance_id="qio_test_instance")


@pytest.fixture(autouse=True)
def _no_leftover_binding():
    """每个用例结束后不留上下文（用例内部自己 set / reset）。"""
    yield
    question_runtime.reset_question_turn(None)


def _bind(**overrides):
    values = {
        "turn_id": "turn_q1",
        "mode": "normal",
        "topic_id": "topic_a",
        "delivery": "chat",
        "board_id": "",
        "submission_id": "",
        "origin_message": "帮我整理这份材料",
    }
    values.update(overrides)
    token = question_runtime.set_question_turn(
        question_runtime.QuestionTurnContext(**values)
    )
    return token


async def test_success_shape_and_runtime_binding(tool, recorder):
    token = _bind(
        mode="interactive",
        delivery="plan",
        board_id="board_1",
        submission_id="sub_1",
    )
    try:
        result = await tool.run(
            intro="补齐两个关键点",
            questions=[
                {"kind": "text", "prompt": "这次要覆盖哪些场景？", "placeholder": "例如登录"},
                {
                    "kind": "choice",
                    "prompt": "放到哪个板面？",
                    "options": [{"label": "当前板面"}, {"label": "新建板面"}],
                },
            ],
        )
    finally:
        question_runtime.reset_question_turn(token)

    assert result.ok is True
    assert result.status == "awaiting_input"
    assert result.protocol_version == 1
    assert result.code == "question_pending"
    assert result.data["questionGroupId"] == "qgrp_test"
    assert result.data["state"] == "waiting"
    # 题目 id / 选项 id 由 parse_questions 统一分配，模型不能自报
    assert [q["questionId"] for q in result.data["questions"]] == ["q1", "q2"]
    assert result.data["questions"][1]["options"] == [
        {"optionId": "o1", "label": "当前板面"},
        {"optionId": "o2", "label": "新建板面"},
    ]
    assert result.content.strip()

    assert len(recorder.calls) == 1
    kwargs = recorder.calls[0]["kwargs"]
    assert kwargs["instance_id"] == "qio_test_instance"
    assert kwargs["turn_id"] == "turn_q1"
    assert kwargs["topic_id"] == "topic_a"
    assert kwargs["mode"] == "interactive"
    assert kwargs["delivery"] == "plan"
    assert kwargs["board_id"] == "board_1"
    assert kwargs["submission_id"] == "sub_1"
    assert kwargs["origin_message"] == "帮我整理这份材料"
    assert kwargs["intro"] == "补齐两个关键点"


async def test_invalid_delivery_falls_back_to_chat(tool, recorder):
    token = _bind(delivery="weird")
    try:
        result = await tool.run(questions=_questions())
    finally:
        question_runtime.reset_question_turn(token)

    assert result.ok is True
    assert recorder.calls[0]["kwargs"]["delivery"] == "chat"


async def test_execute_delivery_is_recorded_as_plan_for_schema(recorder):
    # question_groups.delivery 的 CHECK 只有 chat|plan；执行轮按 plan 落组，
    # 续作入口再按真实活跃的意图认领还原成 execute（契约 §3/§6）。
    tool = AskUserTool(object(), instance_id="qio_test_instance")
    token = _bind(mode="interactive", delivery="execute", board_id="board_1")
    try:
        result = await tool.run(questions=_questions())
    finally:
        question_runtime.reset_question_turn(token)

    assert result.ok is True
    assert recorder.calls[0]["kwargs"]["delivery"] == "plan"


async def test_success_publishes_questions_changed(recorder):
    from agent.api.events import EventType

    bus = _Bus()
    tool = AskUserTool(object(), instance_id="qio_test_instance", bus=bus)
    token = _bind(
        mode="interactive", delivery="plan", board_id="board_1", submission_id="sub_1"
    )
    try:
        result = await tool.run(questions=_questions())
    finally:
        question_runtime.reset_question_turn(token)

    assert result.ok is True
    assert len(bus.events) == 1
    event = bus.events[0]
    assert event.type == EventType.QUESTIONS_CHANGED
    assert event.data == {
        "questionGroupId": "qgrp_test",
        "state": "waiting",
        "mode": "interactive",
        "delivery": "plan",
    }


async def test_questions_changed_goes_through_the_real_event_bus(recorder):
    """真实 EventBus：事件能构造并发布（没有订阅者也不报错）。"""
    from agent.api.bus import EventBus
    from agent.api.events import EventType

    bus = EventBus()
    tool = AskUserTool(object(), instance_id="qio_test_instance", bus=bus)
    token = _bind(mode="normal", delivery="chat")
    try:
        result = await tool.run(questions=_questions())
    finally:
        question_runtime.reset_question_turn(token)

    assert result.ok is True
    assert result.status == "awaiting_input"
    # 枚举里确实有这个成员（A 的事件定义），否则本用例会先失败
    assert EventType.QUESTIONS_CHANGED.value == "QUESTIONS_CHANGED"


async def test_failed_ask_publishes_no_event(monkeypatch):
    bus = _Bus()

    def _boom(conn, **kwargs):
        raise RuntimeError("db is down")

    monkeypatch.setattr(question_service, "create_group", _boom)
    tool = AskUserTool(object(), instance_id="qio_test_instance", bus=bus)
    token = _bind()
    try:
        result = await tool.run(questions=_questions())
    finally:
        question_runtime.reset_question_turn(token)

    assert result.ok is False
    assert bus.events == []


async def test_invalid_arguments_publish_no_event(tool):
    bus = _Bus()
    tool = AskUserTool(object(), instance_id="qio_test_instance", bus=bus)
    token = _bind()
    try:
        result = await tool.run(questions=[])
    finally:
        question_runtime.reset_question_turn(token)

    assert result.ok is False
    assert result.code == "question_invalid"
    assert bus.events == []


async def test_model_cannot_report_its_own_identity(tool, recorder):
    token = _bind()
    try:
        result = await tool.run(
            questions=_questions(), turn_id="turn_forged", board_id="board_forged"
        )
    finally:
        question_runtime.reset_question_turn(token)

    assert result.ok is False
    assert result.status == "failed"
    assert result.code == "question_invalid"
    assert recorder.calls == []


async def test_too_many_questions_is_rejected(tool, recorder):
    token = _bind()
    try:
        result = await tool.run(
            questions=[
                {"kind": "text", "prompt": f"第 {index} 题"} for index in range(6)
            ]
        )
    finally:
        question_runtime.reset_question_turn(token)

    assert result.ok is False
    assert result.code == "question_invalid"
    assert result.status == "failed"
    assert recorder.calls == []


async def test_choice_needs_two_options(tool, recorder):
    token = _bind()
    try:
        result = await tool.run(
            questions=[
                {
                    "kind": "choice",
                    "prompt": "选一个",
                    "options": [{"label": "只有一个"}],
                }
            ]
        )
    finally:
        question_runtime.reset_question_turn(token)

    assert result.ok is False
    assert result.status == "failed"
    assert result.code == "question_invalid"
    assert recorder.calls == []


async def test_blank_prompt_or_option_label_is_rejected_without_creating_group(tool, recorder):
    # 字段 min_length=1 仍允许纯空白；空题 / 空选项不能变成 awaiting_input、不能落组。
    cases = [
        [{"kind": "text", "prompt": " \t\n "}],
        [
            {
                "kind": "choice",
                "prompt": "选哪一项？",
                "options": [{"label": "有效选项"}, {"label": "  "}],
            }
        ],
    ]
    token = _bind()
    try:
        for questions in cases:
            result = await tool.run(questions=questions)
            assert result.ok is False
            assert result.status == "failed"
            assert result.code == "question_invalid"
    finally:
        question_runtime.reset_question_turn(token)

    assert recorder.calls == []


async def test_text_question_must_not_carry_options(tool, recorder):
    token = _bind()
    try:
        result = await tool.run(
            questions=[
                {
                    "kind": "text",
                    "prompt": "填空",
                    "options": [{"label": "多余"}, {"label": "多余"}],
                }
            ]
        )
    finally:
        question_runtime.reset_question_turn(token)

    assert result.ok is False
    assert result.code == "question_invalid"
    assert recorder.calls == []


async def test_without_runtime_binding_no_group_is_created(tool, recorder):
    result = await tool.run(questions=_questions())

    assert result.ok is False
    assert result.status == "failed"
    assert result.code == "question_unavailable"
    assert "没有可信的提问上下文" in (result.error or "")
    assert recorder.calls == []


async def test_service_failure_is_reported_without_pause(tool, monkeypatch):
    def _boom(conn, **kwargs):
        raise RuntimeError("db is down")

    monkeypatch.setattr(question_service, "create_group", _boom)
    token = _bind()
    try:
        result = await tool.run(questions=_questions())
    finally:
        question_runtime.reset_question_turn(token)

    assert result.ok is False
    assert result.status == "failed"
    assert result.code == "question_unavailable"
    assert "db is down" in (result.error or "")
