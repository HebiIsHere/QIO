# -*- coding: utf-8 -*-
"""Phase 3C Lead integration tests: per-segment delivery + real topic bridge.

Covers the independent-review P0: a declared answer is delivered early while the
turn stays DECISION_OPEN; a later model call requests switch_topic → bridge
approval → approved case-B continuation (old answer stays in old topic, new
logical answer in target topic). Also covers refused switch (same answer/topic)
and the no-extra-model-call fallback guard plus exception-after-delivery.
"""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import pytest

from agent.adapters.fake import FakeStreamAdapter, ScriptedToolCall, StreamScript
from agent.adapters.base import ChatMessage
from agent.api.bus import EventBus
from agent.api.events import EventType
from agent.config import Settings
from agent.core.loop import AgentLoop
from agent.core.turn import TurnContext
from agent.credentials.store import MemoryKeyring
from agent.services.app import AppContext
from agent.services.topic_application import TopicApplicationBridge
from agent.storage.db import connect
from agent.storage.migrate import apply_migrations
from agent.tools.base import Tool, ToolResult

MARKER = "[[QIO:ANSWER]]"


class _Echo(Tool):
    name = "echo"
    description = "echo"
    parameters = {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}

    def __init__(self) -> None:
        self.calls = 0

    async def run(self, **kwargs):
        self.calls += 1
        return ToolResult(ok=True, content=str(kwargs.get("text") or ""))


class _SwitchTool(Tool):
    """测试替身：真实切换工具在 AppContext 注册表里（此处仅模拟成功写入目标 Anchor）。"""

    name = "switch_topic"
    description = "switch topic (test double)"
    parameters = {"type": "object", "properties": {"topic_id": {"type": "string"}, "reason": {"type": "string"}}, "required": ["topic_id"]}

    def __init__(self, app, target_topic: str) -> None:
        self.app = app
        self.target_topic = target_topic
        self.calls: list[dict] = []

    async def run(self, **kwargs):
        from agent.services import navigation_version
        self.calls.append(dict(kwargs))
        target = str(kwargs.get("topic_id") or "")
        if target != self.target_topic:
            return ToolResult(ok=False, error="unknown target")
        self.app.navigation.enter_topic(target)
        return ToolResult(
            ok=True,
            content=f"已切换到话题 {target}",
            facts={
                "topic_id": target,
                "fragment_id": self.app.fragments.get_or_create_open(target).id,
                "nav_version": navigation_version.current(self.app.conn),
                "changed": True,
                "replay": False,
            },
        )


def _app(tmp_path: Path):
    conn = connect(tmp_path / 'p3c.db')
    apply_migrations(conn)
    ctx = AppContext(Settings(data_dir=tmp_path), conn, EventBus())
    ctx.credentials._kr = MemoryKeyring()
    return ctx


from pathlib import Path  # noqa: E402


def _prepare(app: AppContext, topic: str):
    fragment = app.fragments.get_or_create_open(topic).id
    app.navigation.enter_topic(topic)
    turn_id = 'turn_p3c'
    ctx = TurnContext(turn_id=turn_id, message='hi')
    user_id, _ = app.memory.append_message(topic_id=topic, role='user', content='hi', content_type='text', model='fake', turn_id=turn_id)
    app.bindings.record_binding(turn_id, topic, fragment_id=fragment)
    ctx.user_message_id = user_id
    ctx.bound_topic = topic
    ctx.bound_fragment_id = fragment
    return ctx


class _Approvals:
    def __init__(self, decision: str):
        self.decision = decision
        self.requests: list[tuple[str, dict]] = []

    async def request(self, kind, payload):
        from agent.tools.approval import ApprovalResult
        self.requests.append((kind, dict(payload)))
        return ApprovalResult(approval_id='ap_test', decision=self.decision)


def _loop(app, ctx, adapter, approvals, *, rebuild=None):
    captured = {'systems': [], 'rebind': []}

    async def _rebuild(topic_id):
        captured['systems'].append(topic_id)
        return f'SYS_FOR:{topic_id}'

    from agent.tools.registry import ToolRegistry
    reg = ToolRegistry()
    tool = _Echo()
    reg.register(tool)
    holder: dict = {}
    switch = _SwitchTool(app, getattr(ctx, '_p3c_target_topic', ''))
    reg.register(switch)

    async def _rebind(topic_id: str) -> str:
        # 镜像 TurnOrchestrator._rebind_delivered_topic_continuation 的 loop 接线：
        # 已交付正文后批准换题：不搬用户消息，切换新逻辑回答身份（epoch+1）。
        loop_obj = holder.get('loop')
        captured['rebind'].append(topic_id)
        if loop_obj is not None and callable(getattr(loop_obj, 'begin_topic_continuation', None)):
            new_answer_id = loop_obj.begin_topic_continuation(topic_id)
            new_epoch = int(getattr(loop_obj, 'delivery_epoch', 1) or 1)
            ctx.topic_application_continuation = {
                'from_topic': ctx.bound_topic,
                'source_answer_id': 'ans_p3c',
                'parent_answer_id': 'ans_p3c',
                'answer_id': new_answer_id,
                'delivery_epoch': new_epoch,
                'target_topic': topic_id,
            }
        # 与生产 rebind_turn 一致：只改轮次绑定（旧用户消息 / 旧回答不搬）。
        target_fragment = app.fragments.get_or_create_open(topic_id).id
        app.bindings.rebind_topic_from_tool_nav('turn_p3c', topic_id)
        app.bindings.record_binding('turn_p3c', topic_id, fragment_id=target_fragment)
        ctx.bound_topic = topic_id
        ctx.bound_fragment_id = target_fragment
        return topic_id

    bridge = TopicApplicationBridge(app, ctx, rebind_turn=_rebind, rebuild_system=_rebuild, set_phase=lambda ph: setattr(ctx, 'topic_phase', ph))
    loop = AgentLoop(adapter, reg, app.bus, approvals=approvals, topic_application=bridge, turn_id='turn_p3c', topic_id=ctx.bound_topic, answer_id='ans_p3c')
    holder['loop'] = loop
    ctx.loop = loop
    return loop, tool, switch, bridge, captured, holder


async def _run(loop, message='hi'):
    return await asyncio.wait_for(loop.run(message, initial_messages=[ChatMessage(role='system', content='SYS_FOR:old'), ChatMessage(role='user', content=message)]), 15)


def _assistant(bus: EventBus):
    return [dict(e.data) for e in bus._history if e.type == EventType.ASSISTANT]


@pytest.mark.parametrize('decision', ['approved', 'rejected'])
async def test_declared_answer_then_tool_then_topic_switch_uses_bridge(tmp_path, decision):
    app = _app(tmp_path)
    old = app.topics.nodes.create_topic('旧话题').id
    target = app.topics.nodes.create_topic('目标话题').id
    ctx = _prepare(app, old)
    from agent.adapters.fake import ScriptedToolCall as C
    # transition_tool/query_topic naming: switch_topic requires topic_id + reason
    # 复现真实入口：模型不知道用户直接要求换题（不传 intent / 传默认 suggestion）→ 申请桥审批。
    switch_args = {'topic_id': target, 'reason': '换话题继续'}
    adapter = FakeStreamAdapter([
        StreamScript(text=MARKER + '\n正文 A：先给出已确认的结论。', tool_calls=[C(id='c1', name='echo', arguments={'text': 'step'})]),
        StreamScript(tool_calls=[C(id='c2', name='switch_topic', arguments=switch_args)]),
        StreamScript(text=MARKER + '\n正文 B：目标话题中的关联续作。'),
    ])
    ctx._p3c_target_topic = target
    approvals = _Approvals(decision)
    app.approvals = approvals  # bridge 从 app.approvals 取审批通道（生产同源）
    loop, tool, switch, bridge, captured, holder = _loop(app, ctx, adapter, approvals)
    result = await _run(loop)
    assert tool.calls == 1
    assert len(adapter.requests) == 3
    # A was genuinely delivered before the switch request; phase never globally ANSWERABLE for the old answer.
    first_formal = [e for e in _assistant(app.bus) if e.get('interim') is False]
    assert first_formal and first_formal[0]['content'].startswith('正文 A')
    assert first_formal[0]['delivery_authorized'] is True
    assert first_formal[0]['topic_id'] == old and first_formal[0]['delivery_epoch'] == 1
    assert first_formal[0]['mode'] == 'snapshot' and first_formal[0]['protocol_version'] == 2
    phases = [e.data.get('phase') for e in app.bus._history if e.type == EventType.TOPIC_PHASE]
    if decision == 'approved':
        assert phases == ['decision_open', 'context_preparing', 'answerable'], phases
    else:
        assert phases == ['decision_open', 'answerable'], phases
    assert approvals.requests, 'topic switch must go through the approval bridge'
    assert any(k == 'topic_switch' for k, _ in approvals.requests), approvals.requests
    if decision == 'approved':
        assert len(result.answers) == 2
        assert result.answers[0]['topic_id'] == old
        assert result.answers[0]['segments'][0]['content'].startswith('正文 A')
        assert result.answers[1]['topic_id'] == target
        assert result.answers[1]['answer_id'] != result.answers[0]['answer_id']
        assert result.answers[1]['delivery_epoch'] == 2
        assert '正文 B' in result.answers[1]['content']
        assert captured['systems'] == [target]
        second = adapter.requests[2]
        # second model call is the switch request; third request is the rebuilt target context
        assert any(getattr(m, 'content', '') == f'SYS_FOR:{target}' for m in adapter.requests[-1]['messages'])
        assert adapter.requests[-1]['messages'][0].content == f'SYS_FOR:{target}'
        assert all('正文 A' not in str(getattr(m, 'content', '')) for m in adapter.requests[-1]['messages'])
        assert result.final_content.startswith('正文 B')
        # old user message stays in old topic; binding rebinds to target for the continuation
        binding = app.bindings.binding_for('turn_p3c')
        assert binding.topic_id == target
        row = app.conn.execute('SELECT fragment_id FROM messages WHERE id = ?', (ctx.user_message_id,)).fetchone()
        assert row['fragment_id'] == app.fragments.get_or_create_open(old).id
    else:
        assert len(result.answers) == 1
        assert result.answers[0]['topic_id'] == old
        assert len(result.answers[0]['segments']) == 2
        assert result.final_content.startswith('正文 A') and '正文 B' in result.final_content
        assert not captured['systems']


async def test_no_fallback_model_call_after_any_delivered_segment(tmp_path):
    app = _app(tmp_path)
    topic = app.topics.nodes.create_topic('兜底话题').id
    ctx = _prepare(app, topic)
    adapter = FakeStreamAdapter([
        StreamScript(text=MARKER + '\n已交付正文。'),
        StreamScript(tool_calls=[ScriptedToolCall(id='c1', name='echo', arguments={'text': 'x'})]),
    ])
    approvals = _Approvals('approved')
    loop, tool, switch, bridge, captured, holder = _loop(app, ctx, adapter, approvals)
    # second call after tools returns tool_calls again; fake script falls back to default empty text.
    result = await _run(loop)
    assert result.answers and '已交付正文。' in result.answers[0]['content']
    assert len(adapter.requests) <= 4


async def test_exception_after_delivered_segment_keeps_answers_failed(tmp_path):
    app = _app(tmp_path)
    topic = app.topics.nodes.create_topic('失败话题').id
    ctx = _prepare(app, topic)
    adapter = FakeStreamAdapter([
        # 第一块正文到达且已渲染后才抛出 provider 流异常：后续块更长，保证发布器
        # （PUBLISH_CHARS 阈值）在异常前完成真实发布；异常后已交付段仍须保留。
        StreamScript(text_chunks=[MARKER + '\n' + '已经交付的第一段。', '第二块后续正文' * 6], gap_ms=2, error=RuntimeError('provider stream broke'), error_after=2),
    ])
    approvals = _Approvals('approved')
    loop, tool, switch, bridge, captured, holder = _loop(app, ctx, adapter, approvals)
    with pytest.raises(RuntimeError):
        await _run(loop)
    # 原异常仍原样上抛（失败事实不改写）；已交付正文挂在异常 / loop 上供上层落库。
    facts = loop._failure_answers
    assert facts and '已经交付的第一段。' in facts[0]['content']
    assert facts[0]['segments'][0]['status'] == 'failed'
    assert loop._failure_final_content.startswith('已经交付的第一段。')
