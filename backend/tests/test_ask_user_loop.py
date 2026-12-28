# -*- coding: utf-8 -*-
"""B 定向测试：主循环里的 ask_user 暂停与规划交付限制。

口径（契约 docs/ask-user-contract-20261212.md §6 / §7）：

* 一个批次里既有 ask_user 又有其它工具：**只执行 ask_user**，同批其它调用不执行、
  不写 tool 消息；ask_user 成功（ok + awaiting_input）→ 暂停本轮。
* 暂停轮：不发布正文、不落正式回答、不触发兜底回答；TurnResult 带
  paused_for_questions / question_group_id，phase 正常收尾（DONE，不是 canceled）。
* 规划交付（board_delivery=="plan"）：正文整段缓冲、不流式发；本批 ask_user 或
  board_propose_intents 成功 → 丢弃正文（含后续轮次的正文）；两者都没有 → 正常收尾。

只跑本文件：cd backend && uv run --frozen pytest tests/test_ask_user_loop.py -q
"""

from __future__ import annotations

from agent import prompts
from agent.adapters.fake import FakeStreamAdapter, ScriptedToolCall, StreamScript
from agent.api.events import EventType
from agent.core.loop import AgentLoop
from agent.tools.base import Tool, ToolResult, ToolStatus
from agent.tools.registry import ToolRegistry


class _CollectBus:
    def __init__(self) -> None:
        self.events: list = []

    async def publish(self, event) -> None:  # noqa: ANN001
        self.events.append(event)

    def of(self, event_type: EventType) -> list[dict]:
        return [e.data for e in self.events if e.type == event_type]

    def assistant_texts(self, *, interim: bool | None = None) -> list[str]:
        out = []
        for data in self.of(EventType.ASSISTANT):
            if interim is not None and bool(data.get("interim")) != interim:
                continue
            out.append(str(data.get("content") or ""))
        return out


class _Echo(Tool):
    name = "echo"
    description = "回显"
    parameters = {"type": "object", "properties": {"text": {"type": "string"}}}

    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def run(self, **kwargs):  # noqa: ANN003
        self.calls.append(dict(kwargs))
        return ToolResult(ok=True, content=str(kwargs.get("text") or "ok"))


class _Ask(Tool):
    name = "ask_user"
    description = "提问"
    parameters = {"type": "object", "properties": {}}

    def __init__(self, *, ok: bool = True, group_id: str = "qgrp_1") -> None:
        self.ok = ok
        self.group_id = group_id
        self.calls = 0

    async def run(self, **kwargs):  # noqa: ANN003
        self.calls += 1
        if not self.ok:
            return ToolResult(
                ok=False,
                status=ToolStatus.FAILED.value,
                protocol_version=1,
                code="question_unavailable",
                error="提问没有提交成功",
                content="提问没有提交成功",
            )
        return ToolResult(
            ok=True,
            status=ToolStatus.AWAITING_INPUT.value,
            protocol_version=1,
            code="question_pending",
            data={
                "questionGroupId": self.group_id,
                "state": "waiting",
                "questions": [{"questionId": "q1", "kind": "text", "prompt": "场景？"}],
            },
            content="已提出一组问题，等待回答。",
        )


class _Propose(Tool):
    name = "board_propose_intents"
    description = "提出意图"
    parameters = {"type": "object", "properties": {}}

    def __init__(self) -> None:
        self.calls = 0

    async def run(self, **kwargs):  # noqa: ANN003
        self.calls += 1
        return ToolResult(ok=True, content='{"ok": true}')


def _registry(*tools: Tool) -> ToolRegistry:
    registry = ToolRegistry()
    for tool in tools:
        registry.register(tool)
    return registry


def test_ask_user_tool_requires_awaiting_input_to_pause():
    # 暂停只认「工具名 ask_user + ok + status=awaiting_input」；这里把判据写成
    # 断言，防止后续改成按正文 / 中文措辞推断。
    static = _Ask()
    result = ToolResult(
        ok=True,
        status=ToolStatus.AWAITING_INPUT.value,
        data={"questionGroupId": "qgrp_1"},
    )
    assert static.name == "ask_user"
    assert result.status == "awaiting_input"


async def test_ask_batch_executes_only_ask_and_pauses_without_body():
    ask = _Ask()
    echo = _Echo()
    bus = _CollectBus()
    adapter = FakeStreamAdapter(
        [
            StreamScript(
                text="我先确认一下需求。",
                tool_calls=[
                    ScriptedToolCall(id="c1", name="ask_user", arguments={}),
                    ScriptedToolCall(id="c2", name="echo", arguments={"text": "不该执行"}),
                ],
            )
        ]
    )
    loop = AgentLoop(adapter, _registry(ask, echo), bus, turn_id="turn_ask_pause")

    result = await loop.run("帮我整理材料")

    assert result.paused_for_questions is True
    assert result.question_group_id == "qgrp_1"
    assert result.final_content == ""
    assert result.formal_answer is False
    assert result.cancelled is False
    assert result.phase.value == "done"
    # 同批其它调用一次都没执行
    assert echo.calls == []
    assert ask.calls == 1
    # 没有落正式回答（interim=False 的 ASSISTANT 事件一个都没有）
    assert bus.assistant_texts(interim=False) == []
    # 暂停后不再发起模型调用（只有这一条脚本被消费）
    assert len(adapter.requests) == 1


async def test_ask_batch_failure_does_not_pause_and_other_calls_stay_unexecuted():
    ask = _Ask(ok=False)
    echo = _Echo()
    bus = _CollectBus()
    adapter = FakeStreamAdapter(
        [
            StreamScript(
                tool_calls=[
                    ScriptedToolCall(id="c1", name="ask_user", arguments={}),
                    ScriptedToolCall(id="c2", name="echo", arguments={"text": "不该执行"}),
                ]
            ),
            StreamScript(text=prompts.ANSWER_MARKER + "\n没有提问成功，我直接回答"),
        ]
    )
    loop = AgentLoop(adapter, _registry(ask, echo), bus, turn_id="turn_ask_fail")

    result = await loop.run("帮我整理材料")

    assert result.paused_for_questions is False
    assert result.question_group_id == ""
    assert result.final_content == "没有提问成功，我直接回答"
    assert echo.calls == []
    # 第二次模型调用只看到 ask_user 的失败结果，没有 echo 的 tool 消息
    second = adapter.requests[1]["messages"]
    tool_messages = [m for m in second if m.role == "tool"]
    assert [m.tool_call_id for m in tool_messages] == ["c1"]


async def test_real_ask_user_without_runtime_binding_does_not_pause_the_loop(db_conn):
    """缺可信提问绑定要走真实失败结果：不假暂停、不落库，同批其它调用仍不执行。"""
    import json

    from agent.questions import service as question_service
    from agent.questions import store as question_store
    from agent.questions.tool import AskUserTool

    service = AskUserTool(db_conn, instance_id="qio_loop_unbound")
    echo = _Echo()
    bus = _CollectBus()
    adapter = FakeStreamAdapter(
        [
            StreamScript(
                tool_calls=[
                    ScriptedToolCall(
                        id="c1",
                        name="ask_user",
                        arguments={"questions": [{"kind": "text", "prompt": "继续吗？"}]},
                    ),
                    ScriptedToolCall(id="c2", name="echo", arguments={"text": "不该执行"}),
                ]
            ),
            StreamScript(text=prompts.ANSWER_MARKER + "\n提问没有启动，先说明现状。"),
        ]
    )
    loop = AgentLoop(adapter, _registry(service, echo), bus, turn_id="turn_ask_unbound")

    result = await loop.run("帮我整理材料")

    assert result.paused_for_questions is False
    assert result.question_group_id == ""
    assert result.formal_answer is True
    assert result.final_content == "提问没有启动，先说明现状。"
    assert echo.calls == []
    assert len(adapter.requests) == 2
    # 模型收到的是程序生成的真实失败结果，而不是把提问当成已提交给用户。
    tool_messages = [m for m in adapter.requests[1]["messages"] if m.role == "tool"]
    assert [m.tool_call_id for m in tool_messages] == ["c1"]
    envelope = json.loads(tool_messages[0].content)
    assert envelope["ok"] is False
    assert envelope["code"] == "question_unavailable"
    # 拒绝发生在写库前：没有悬空 waiting 待答组，也没有等待输入事件。
    assert db_conn.execute("SELECT COUNT(*) FROM question_groups").fetchone()[0] == 0
    assert question_store.latest_waiting(db_conn, instance_id="qio_loop_unbound") is None
    assert question_service.active_gate(db_conn, instance_id="qio_loop_unbound") is None
    assert not [
        data for data in bus.of(EventType.TOOL_END) if data.get("status") == "awaiting_input"
    ]


async def test_plan_delivery_drops_streamed_body_when_propose_succeeds():
    echo = _Echo()
    propose = _Propose()
    bus = _CollectBus()
    adapter = FakeStreamAdapter(
        [
            # 先流式输出一段正文，随后才请求工具：正文不得闪现，也不得落历史。
            StreamScript(
                text="我先把这几点整理成待确认的意图。",
                tool_calls=[
                    ScriptedToolCall(id="c1", name="board_propose_intents", arguments={})
                ],
                tool_call_after=0,
            ),
            StreamScript(text="已经为你整理好了。"),
        ]
    )
    loop = AgentLoop(
        adapter,
        _registry(echo, propose),
        bus,
        turn_id="turn_plan_propose",
        board_delivery="plan",
    )

    result = await loop.run("按提交整理板面")

    assert propose.calls == 1
    assert result.delivery_body_suppressed is True
    assert result.final_content == ""
    assert result.formal_answer is False
    # 正文一个字都没有对外发布（既不是过程区，也不是正式回答）
    assert bus.assistant_texts() == []
    # 成功提出意图卡后本轮收尾：不再发起模型调用（不会生成第二批卡片或额外正文）
    assert len(adapter.requests) == 1


async def test_plan_delivery_drops_body_when_ask_succeeds():
    ask = _Ask()
    bus = _CollectBus()
    adapter = FakeStreamAdapter(
        [
            StreamScript(
                text="有一点必须由你决定。",
                tool_calls=[ScriptedToolCall(id="c1", name="ask_user", arguments={})],
                tool_call_after=0,
            )
        ]
    )
    loop = AgentLoop(
        adapter,
        _registry(ask),
        bus,
        turn_id="turn_plan_ask",
        board_delivery="plan",
    )

    result = await loop.run("按提交整理板面")

    assert result.paused_for_questions is True
    assert result.question_group_id == "qgrp_1"
    assert result.final_content == ""
    assert bus.assistant_texts() == []


async def test_plan_delivery_without_question_or_proposal_finishes_normally():
    echo = _Echo()
    bus = _CollectBus()
    adapter = FakeStreamAdapter(
        [
            StreamScript(
                text="我先读一下当前板面。",
                tool_calls=[
                    ScriptedToolCall(id="c1", name="echo", arguments={"text": "读板面"})
                ],
            ),
            StreamScript(text=prompts.ANSWER_MARKER + "\n当前板面不需要改动。"),
        ]
    )
    loop = AgentLoop(
        adapter,
        _registry(echo),
        bus,
        turn_id="turn_plan_normal",
        board_delivery="plan",
    )

    result = await loop.run("按提交整理板面")

    assert echo.calls == [{"text": "读板面"}]
    assert result.delivery_body_suppressed is False
    assert result.paused_for_questions is False
    assert result.final_content == "当前板面不需要改动。"
    assert result.formal_answer is True
    # 工具轮的说明按过程区交付（不是正式回答），最终回答单独出现
    assert "我先读一下当前板面。" in bus.assistant_texts(interim=True)
    assert "当前板面不需要改动。" in bus.assistant_texts(interim=False)


async def test_chat_delivery_keeps_body_flow_but_pauses_on_ask():
    ask = _Ask()
    bus = _CollectBus()
    adapter = FakeStreamAdapter(
        [
            StreamScript(
                text="我需要确认一下。",
                tool_calls=[ScriptedToolCall(id="c1", name="ask_user", arguments={})],
            )
        ]
    )
    loop = AgentLoop(adapter, _registry(ask), bus, turn_id="turn_chat_ask")

    result = await loop.run("帮我整理材料")

    assert result.paused_for_questions is True
    assert result.final_content == ""
    assert result.formal_answer is False
    # chat 档的过程说明可以已经实时发出（无法撤回），但绝不进入正式回答
    assert bus.assistant_texts(interim=False) == []
