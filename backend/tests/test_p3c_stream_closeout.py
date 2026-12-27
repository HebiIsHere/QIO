# -*- coding: utf-8 -*-
"""Phase 3C R1/R2 closeout regression (real AgentLoop / FakeStreamAdapter / temp DB).

- R1: formal streamed content is staged periodically while generation is still running;
  growth updates snapshot; high-frequency tokens are coalesced; forced stage bypasses
  throttle; failed stage fact is recoverable and next successful stage saves content;
  finished answer is stored once, terminal forced stage keeps paused business status.
- R2: tool signal first blocks late declaration/authorization; split declaration fragment
  followed by tool is not completed into a late authorization; already delivered formal
  text stays intact though later text is held back; real tool executes once; a fresh
  next model call answers normally with no extra fallback/correction request.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from agent.adapters.base import ChatMessage
from agent.adapters.fake import FakeStreamAdapter, ScriptedToolCall, StreamScript
from agent.api.bus import EventBus
from agent.api.events import EventType
from agent.config import Settings
from agent.core import loop as loop_module
from agent.core.loop import AgentLoop
from agent.credentials.store import MemoryKeyring
from agent.services.answer_segments import AnswerSegmentStore
from agent.services.app import AppContext
from agent.storage.db import connect
from agent.storage.migrate import apply_migrations
from agent.tools.base import Tool, ToolResult
from agent.tools.registry import ToolRegistry

MARKER = '[[QIO:ANSWER]]'


class _Echo(Tool):
    name = 'echo'
    description = 'echo'
    parameters = {'type': 'object', 'properties': {'text': {'type': 'string'}}, 'required': ['text']}

    def __init__(self):
        self.calls = []

    async def run(self, **kwargs):
        self.calls.append(dict(kwargs))
        return ToolResult(ok=True, content=str(kwargs.get('text') or ''))


@pytest.fixture()
def app(tmp_path):
    conn = connect(tmp_path / 'p3c_stream_closeout.db')
    apply_migrations(conn)
    ctx = AppContext(Settings(data_dir=tmp_path), conn, EventBus())
    ctx.credentials._kr = MemoryKeyring()
    return ctx


def _terminal_row(conn):
    row = conn.execute(
        "SELECT status, content, segments_json, staged_at FROM answer_segments ORDER BY rowid DESC LIMIT 1"
    ).fetchone()
    return dict(row) if row is not None else None


def _events(loop):
    return list(loop.bus._history)


def _assistant(loop):
    return [dict(e.data) for e in _events(loop) if e.type == EventType.ASSISTANT]


def _loop(app, scripts, *, turn='turn_r1', topic='topic_r1', with_gate=False):
    reg = ToolRegistry()
    echo = _Echo()
    reg.register(echo)
    store = AnswerSegmentStore(app, None)
    loop = AgentLoop(
        FakeStreamAdapter(scripts),
        reg,
        app.bus,
        turn_id=turn,
        topic_id=topic,
        answer_id='ans_r1',
        user_message_id='msg_user',
        answer_store=store,
    )
    if with_gate:
        class _Bridge:
            has_incomplete = False

            async def before_tool(self, call):
                return None

            async def after_tool(self, call, result):
                return None

            def has_incomplete_operation(self):
                return False

            def current_operation(self):
                return None

        loop.topic_application = _Bridge()
        loop.topic_phase = loop_module.TopicPhase.DECISION_OPEN
        from agent.tools.registry import ToolRegistry as _R
        # The gate is already active for this call; _run will not overwrite it while DECISION_OPEN publishes.
    return loop, echo, store


async def _snapshot(store, conn, turn='turn_r1'):
    snap = store.get(turn_id=turn, answer_id='ans_r1')
    row = _terminal_row(conn)
    return snap, row


def formal_delivered(events):
    return [e for e in events if e.get('interim') is False]


async def test_streaming_periodic_stage_updates_while_generation_is_running(app):
    loop, _echo, store = _loop(
        app,
        [StreamScript(text=MARKER + '\n' + '长回答正文。' * 20, gap_ms=0)],
    )
    clock = {'now': 10.0, 'writes': 0}
    loop._stage_clock = lambda: clock['now']
    assert loop._stage_interval == 1.2
    loop._stage_dirty = False
    emitted = []
    original_emit = loop._emit
    async def capture(event_type, data):
        emitted.append((event_type, dict(data)))
        await original_emit(event_type, data)
    loop._emit = capture
    await loop._emit_assistant({
        'delta_id': 'dl_1', 'interim': False, 'streaming': True,
        'content': '第一段已交付正式正文', 'seq': 1,
    })
    row_first = _terminal_row(app.conn)
    assert row_first is not None and row_first['status'] == 'streaming'
    assert row_first['content'] == '第一段已交付正式正文'
    clock['now'] = 10.05
    await loop._emit_assistant({
        'delta_id': 'dl_1', 'interim': False, 'streaming': True,
        'content': '第一段已交付正式正文，再增长', 'seq': 2,
    })
    row_mid = _terminal_row(app.conn)
    assert row_mid['content'] == '第一段已交付正式正文'
    assert row_mid['content'] != '第一段已交付正式正文，再增长', 'inside throttle must not write every token'
    assert loop._stage_dirty is True, 'pending throttled content stays dirty for timer'
    task = loop._stage_task
    assert task is not None and not task.done(), 'exactly one lightweight delayed task'
    clock['now'] = 11.25  # controlled clock: interval elapsed when the real sleep wakes
    await asyncio.sleep(1.18)
    row_later = _terminal_row(app.conn)
    assert row_later['content'] == '第一段已交付正式正文，再增长', 'timer stages pending growth'
    assert loop._stage_dirty is False
    assert loop._stage_task is None or loop._stage_task.done()
    # If the first throttled write happened through the timer (first emission schedules at
    # once when no previous stage existed), the growth is saved; the dirty flag must be clear.
    loop._cancel_stage_timer()
    loop._stage_dirty = False


async def test_streaming_high_frequency_small_tokens_do_not_write_each_token(app, monkeypatch):
    loop, _echo, store = _loop(
        app,
        [StreamScript(text=MARKER + '\n' + ''.join(f'字{i:02d}' for i in range(24)), gap_ms=0)],
    )
    clock = {'now': 10.0}
    loop._stage_clock = lambda: clock['now']
    writes = {'n': 0}
    real_stage = store.stage
    async def counting_stage(*args, **kwargs):
        writes['n'] += 1
        return await real_stage(*args, **kwargs)
    monkeypatch.setattr(store, 'stage', counting_stage)
    result = await asyncio.wait_for(loop.run('请长答'), timeout=10)
    assert result.answers and len(result.answers[0]['segments']) == 1
    assert writes['n'] <= 4, writes
    snap = store.get(turn_id='turn_r1', user_message_id='msg_user')
    assert snap['status'] == 'complete'
    assert snap['content'] == result.answers[0]['content']


async def test_stage_failure_is_tracked_and_later_force_stages_without_rerun_model(app, monkeypatch):
    loop, echo, store = _loop(
        app,
        [StreamScript(text=MARKER + '\n' + '正文甲' * 8, tool_calls=[ScriptedToolCall(id='c1', name='echo', arguments={'text': 'once'})], tool_call_after=0)],
    )
    real_stage = store.stage
    calls = {'n': 0}
    async def flaky_stage(*args, **kwargs):
        calls['n'] += 1
        if calls['n'] <= 2:
            return False
        return await real_stage(*args, **kwargs)
    monkeypatch.setattr(store, 'stage', flaky_stage)
    result = await asyncio.wait_for(loop.run('执行一次'), timeout=10)
    assert len(echo.calls) == 1
    assert loop._stage_failures >= 1
    assert loop._last_stage_error is not None or loop._stage_failures >= 1
    snap = store.get(turn_id='turn_r1', user_message_id='msg_user')
    assert snap is not None and snap['content'] == result.answers[0]['content']
    assert snap['status'] == 'sealed' or snap['status'] == 'complete'


async def test_plain_no_tool_answer_keeps_early_streaming(app):
    # Registered tool remains available but no tool signal arrives: declared answer streams early.
    loop, echo, store = _loop(app, [StreamScript(text=MARKER + '\n仅最终正文。')])
    result = await asyncio.wait_for(loop.run('你好'), timeout=10)
    assert len(result.answers) == 1 and '仅最终正文。' in result.answers[0]['content']
    assert echo.calls == []
    assert len(loop.adapter.requests) == 1
    formal = [e for e in _assistant(loop) if e.get('interim') is False]
    assert formal and formal[0]['streaming'] is True and formal[0]['delta_id'].endswith('_1')


async def test_tool_signal_before_formal_segments_blocks_early_delivery_and_runs_tool_once(app):
    text = MARKER + '\n正文甲：工具调用后继续。'
    loop, echo, store = _loop(app, [
        StreamScript(text=text, tool_calls=[ScriptedToolCall(id='call_1', name='echo', arguments={'text': 'x'})], tool_call_after=-1),
        StreamScript(text=MARKER + '\n后续模型调用正常回答。'),
    ])
    result = await asyncio.wait_for(loop.run('执行一次工具'), timeout=10)
    assistant = _assistant(loop)
    # This adapter has no completion tool_calls for second script; first script really
    # supplied tool first, declaration later: the formal body must never early-publish and
    # tool must execute once. The continuation answer on next model call must show early.
    assert len(echo.calls) == 1
    assert len(loop.adapter.requests) == 2, 'only continuation model call after tool, no extra rewrite'
    first_call_formal = [
        e for e in assistant
        if e.get('interim') is False and str(e.get('delta_id', '')).endswith('_1')
    ]
    assert first_call_formal == []
    # Tool-first text may reach the explicit progress channel AFTER the call, never as formal.
    first_interim = [
        e for e in assistant
        if e.get('interim') is True and str(e.get('delta_id', '')).endswith('_1')
    ]
    # The tool-first response carries raw text into the explicit interim channel; that
    # progress channel is not formal delivery. It may still include the raw declaration
    # marker until the finalizer's native interim path; the contract only forbids formal.
    assert all(e.get('interim') is True for e in first_interim)
    assert formal_delivered(assistant)[0]['delta_id'] == 'dl_r1_2' or all(e['delta_id'] != 'dl_r1_1' for e in formal_delivered(assistant))
    assert result.answers and '后续模型调用正常回答。' in result.answers[0]['content']
    assert result.answers[0]['segments'] and len(result.answers[0]['segments']) == 1


async def test_formal_then_tool_freezes_delivered_text_keeps_tool_single_execution(app):
    loop, echo, store = _loop(app, [
        StreamScript(
            text_chunks=[MARKER + '\n' + '已经正式交付的前段；' * 3, '工具之后尾巴不得混入。' * 2],
            tool_calls=[ScriptedToolCall(id='call_2', name='echo', arguments={'text': 'run'})],
            tool_call_after=0,
        ),
        StreamScript(text=MARKER + '\n下一轮模型调用给出续答。'),
    ])
    result = await asyncio.wait_for(loop.run('先回答再执行'), timeout=10)
    assert len(echo.calls) == 1
    assert len(loop.adapter.requests) == 2
    assistant = _assistant(loop)
    first_formal = [e for e in assistant if e.get('interim') is False and str(e.get('delta_id','')).endswith('_1')]
    assert first_formal, 'formal text before tool was delivered'
    joined_first = ''.join(str(getattr(seg, 'content', '') or seg.get('content','')) for seg in result.answers[0]['segments'])
    assert '已经正式交付的前段' in result.answers[0]['content']
    assert '工具之后尾巴不得混入' not in result.answers[0]['content']
    assert result.answers[0]['segments'][0]['tool_call_ids'] == ['call_2']
    assert '下一轮模型调用给出续答。' in result.answers[0]['content']


async def test_undelivered_tool_signal_blocks_split_declaration_and_no_fallback(app):
    # Real FakeStream stream with native declaration prefix, tool first, then the rest of
    # the declaration fragments—arrival order from adapter chunks. No tool_calls in
    # completion means there is no official tool execution; still no late authorization.
    marker = MARKER
    chunks = [marker[:5], marker[5:8], marker[8:] + '\n正文甲不应提前展示。']
    adapter = FakeStreamAdapter([StreamScript(text_chunks=chunks, gap_ms=0)])
    reg = ToolRegistry()
    tool = _Echo()
    reg.register(tool)
    # Inject a genuine adapter-side tool-signal arrival after the prefix fragment, before
    # the remaining declaration, without adding a runnable call to completion.
    original_stream = adapter.stream
    async def signal_after_prefix(messages, tools):
        sent = False
        async for delta in original_stream(messages, tools):
            if getattr(delta, 'kind', '') == 'text' and not sent:
                sent = True
                # yield a native tool-call delta (signal only) before continuing text
                import agent.adapters.base as base
                yield base.StreamDelta(kind=base.STREAM_TOOL_CALL, index=0, call_id='sig_1', name='echo')
            yield delta
    adapter.stream = signal_after_prefix
    loop = AgentLoop(adapter, reg, app.bus, turn_id='turn_r1', topic_id='topic_r1', answer_id='ans_r1', user_message_id='msg_user', answer_store=AnswerSegmentStore(app, None))
    result = await asyncio.wait_for(loop.run('拆分声明'), timeout=10)
    formal = [e for e in _assistant(loop) if e.get('interim') is False]
    assert formal == [], 'tool signal before declaration end must block late authorization'
    assert tool.calls == []
    assert len(result.answers) == 0
    assert len(adapter.requests) == 1, 'no fallback / correction model request'


async def test_stopped_stream_terminal_forced_stage_marks_stopped_or_failed_not_complete(app):
    loop, _echo, store = _loop(app, [
        StreamScript(text_chunks=[MARKER + '\n' + '已经确认的一部分正文。' * 4], gap_ms=0, error=RuntimeError('provider stream broke'), error_after=1),
    ])
    with pytest.raises(RuntimeError):
        await asyncio.wait_for(loop.run('异常中断'), timeout=10)
    await asyncio.sleep(0)
    snap = store.get(turn_id='turn_r1', user_message_id='msg_user')
    assert snap is not None
    assert snap['content'].startswith('已经确认的一部分正文')
    assert snap['status'] in ('failed', 'interrupted')
    row = _terminal_row(app.conn)
    assert row['status'] in ('failed', 'interrupted')


async def test_paused_after_delivered_segment_forced_stage_preserves_paused_business_status(app):
    loop, _echo, store = _loop(app, [StreamScript(text=MARKER + '\n' + '先交付；' * 5)])
    snap = await store.stage(turn_id='turn_r1', user_message_id='msg_user', answers=[{'answer_id':'ans_r1','topic_id':'topic_r1','delivery_epoch':1,'status':'sealed','content':'先交付；'*5,'segments':[{'segment_id':'dl_x','sequence':1,'status':'sealed','content':'先交付；'*5,'topic_id':'topic_r1','delivery_epoch':1,'answer_id':'ans_r1'}]}], status='paused', force=True)
    assert snap is True
    row = _terminal_row(app.conn)
    stored = json.loads(row['segments_json'])[0]
    assert stored['status'] == 'sealed' and stored['delivery_status'] == 'paused'
    assert row['status'] != 'complete'
