# -*- coding: utf-8 -*-
"""真实 SSE 订阅者面对「关键事件溢出」时只收到 RESYNC，失真区间的事件不再送达。

复现 P1-1 的服务端路径（不经过 HTTP 服务器，直接驱动真实 EventBus）：

* 真实 EventBus + 真实 stream() 生成器（产出 SSE 文本），先启动 anext 并确认订阅
  已注册，再开始发布；
* 先发布一条 QUESTIONS_CHANGED（waiting / answered），随后连续发布与容量相同数量
  的关键事件 TURN_END，两次发布之间不主动消费。缓冲里全是关键事件时，
  _Subscriber.offer 会清空失真区间并标记 resync，stream() 下一次取事件时发出控制
  事件 RESYNC（reason=subscriber_backlog_overflow）；
* 断言：客户端实际收到的就是这条 RESYNC；失真区间里原来的问题通知与 TURN_END 不会
  在 RESYNC 之后继续送达（否则客户端刚按快照对齐又会被旧事件改回去）；
* 同样核对 replay_cursor_expired：游标超出重放缓冲时只发 RESYNC、不补发残缺历史；
  这条控制事件本身写进 history，可以充当下一次连接的合法 Last-Event-ID（再连不会
  再触发一次 RESYNC）。有效游标则继续补发、不发 RESYNC。

这些控制事件是「服务端已经丢失问题通知」的唯一证据：前端不能只靠
QUESTIONS_CHANGED 判断待答状态是否需要核对。用例同时把脱敏后的控制事件
（只有 id / ts / reason / message，没有业务载荷）落到 fixture，供前端集成测试复用；
设置环境变量 QIO_RESYNC_FIXTURE_PATH 时才写文件，平时只做形状断言。
"""

from __future__ import annotations

import asyncio
import json
import os
import re
from pathlib import Path

import pytest

from agent.api.bus import DEFAULT_QUEUE_LIMIT, EventBus
from agent.api.events import EventType, make_event

#: 控制事件允许的字段（脱敏：没有任何业务载荷）
_CONTROL_DATA_KEYS = {"reason", "message"}
#: 溢出路径的固定文案（前端据 reason 判断语义，message 只用于人读）
_OVERFLOW_REASON = "subscriber_backlog_overflow"
_OVERFLOW_MESSAGE = "事件流可能不完整，请重新同步状态"
_EXPIRED_REASON = "replay_cursor_expired"
_EXPIRED_MESSAGE = "断线期间的事件已超出服务端缓冲，请重新同步状态"

_ID_PATTERN = re.compile(r"^id: (evt_[0-9a-f]{12})$", re.MULTILINE)


def _parse_sse(chunk: str) -> dict:
    """把一帧 SSE 文本解析成 {id, type, data}（失败时给出原始帧便于定位）。"""
    lines = chunk.splitlines()
    event_id = ""
    event_type = ""
    data_line = ""
    for line in lines:
        if line.startswith("id: "):
            event_id = line[len("id: ") :]
        elif line.startswith("event: "):
            event_type = line[len("event: ") :]
        elif line.startswith("data: "):
            data_line = line[len("data: ") :]
    assert event_id and event_type and data_line, f"SSE 帧不完整：{chunk!r}"
    payload = json.loads(data_line)
    assert payload["type"] == event_type, f"event 行与 data.type 不一致：{chunk!r}"
    assert payload["id"] == event_id, f"id 行与 data.id 不一致：{chunk!r}"
    return payload


async def _next_bounded(stream, timeout: float = 0.2) -> str:
    """有界等待下一帧；超时/生成器结束都由调用方断言（本函数只等）。"""
    return await asyncio.wait_for(anext(stream), timeout)


async def _drain_bounded(stream, timeout: float = 0.2) -> list[str]:
    """RESYNC 之后不允许再有帧：收集到超时为止（返回空列表才是正确）。"""
    chunks: list[str] = []
    while True:
        try:
            chunks.append(await asyncio.wait_for(anext(stream), timeout))
        except (asyncio.TimeoutError, StopAsyncIteration):
            return chunks


async def _overflow_control(limit: int, state: str) -> dict:
    """跑一遍真实的「问题通知先入队 → 关键事件挤爆缓冲」路径并返回捕获结果。

    不消费缓冲；finally 里取消读取任务并关闭 stream，避免留下挂起的订阅者。
    """
    bus = EventBus(queue_limit=limit)
    stream = bus.stream()
    reader = asyncio.create_task(anext(stream))
    question = make_event(
        EventType.QUESTIONS_CHANGED,
        {
            "questionGroupId": "new" if state == "waiting" else "old",
            "state": state,
            "mode": "interactive",
            "delivery": "plan",
        },
    )
    published: list[str] = []
    try:
        # 让生成器跑到第一次 await，确认订阅者真的注册上了再发布
        await asyncio.sleep(0)
        assert len(bus._subscribers) == 1, "订阅者未注册到 EventBus"
        await bus.publish(question)
        published.append(question.id)
        # 与容量相同数量的关键事件：填满后下一条必然触发「失真区间清空 + resync」
        for index in range(limit):
            turn_end = make_event(
                EventType.TURN_END,
                {"turn_id": f"synthetic-{index}", "status": "completed"},
            )
            await bus.publish(turn_end)
            published.append(turn_end.id)
        chunk = await asyncio.wait_for(reader, 5)
        trailing = await _drain_bounded(stream)
    finally:
        reader.cancel()
        try:
            await reader
        except (asyncio.CancelledError, StopAsyncIteration):
            pass
        await stream.aclose()
    subscriber = next(iter(bus._subscribers), None)
    return {
        "limit": limit,
        "state": state,
        "question_id": question.id,
        "published": published,
        "sse": chunk,
        "control": _parse_sse(chunk),
        "trailing": trailing,
        "subscriber_buffer_len_after": 0 if subscriber is None else len(subscriber),
        "subscriber_count_after": len(bus._subscribers),
    }


@pytest.mark.parametrize("limit", [1, DEFAULT_QUEUE_LIMIT], ids=["limit1", "default256"])
@pytest.mark.parametrize("state", ["waiting", "answered"])
async def test_backlog_overflow_emits_resync_instead_of_lost_questions_changed(limit: int, state: str):
    """队列容量 1 与默认 256：问题通知先入队，被关键事件洪峰挤掉后只发 RESYNC。"""
    captured = await _overflow_control(limit, state)
    control = captured["control"]

    assert control["type"] == "RESYNC"
    assert control["data"]["reason"] == _OVERFLOW_REASON
    assert control["data"]["message"] == _OVERFLOW_MESSAGE
    # 脱敏：控制事件只有 reason/message，没有待答组等业务载荷
    assert set(control["data"]) == _CONTROL_DATA_KEYS
    assert control["id"] != captured["question_id"]
    # 失真区间被整段丢弃：RESYNC 之后一帧都不会再来（原问题通知与 TURN_END 都不再送达）
    assert captured["trailing"] == []
    assert captured["subscriber_buffer_len_after"] == 0
    assert captured["subscriber_count_after"] == 0
    # 发布过的关键事件里，没有任何一条以「原 id」的形式出现在 RESYNC 之后
    assert all(
        event_id not in captured["trailing"] for event_id in captured["published"]
    )
    assert _ID_PATTERN.match(f"id: {control['id']}"), control["id"]


@pytest.mark.parametrize("state", ["waiting", "answered"])
async def test_replay_cursor_expired_emits_resync_and_control_is_a_valid_cursor(state: str):
    """游标超出重放缓冲：只发 RESYNC（不补发残缺历史）；控制事件本身是合法游标。"""
    bus = EventBus()
    first = make_event(EventType.WARNING, {"message": "游标之前的噪声"})
    question = make_event(
        EventType.QUESTIONS_CHANGED,
        {"questionGroupId": "new" if state == "waiting" else "old", "state": state},
    )
    await bus.publish(first)
    await bus.publish(question)

    stream = bus.stream(last_event_id="evt_000000000000")
    try:
        chunk = await asyncio.wait_for(anext(stream), 5)
        control = _parse_sse(chunk)
        assert control["type"] == "RESYNC"
        assert control["data"]["reason"] == _EXPIRED_REASON
        assert control["data"]["message"] == _EXPIRED_MESSAGE
        assert set(control["data"]) == _CONTROL_DATA_KEYS
        # 不补发任何历史（被丢的 question 不会以旧帧形式先到）
        trailing = await _drain_bounded(stream)
        assert trailing == []
    finally:
        await stream.aclose()

    # 控制事件必须写进 history：用它当 Last-Event-ID 再连，连续性已建立 → 不再 RESYNC
    reconnect = bus.stream(last_event_id=control["id"])
    try:
        with pytest.raises((asyncio.TimeoutError, StopAsyncIteration)):
            await _next_bounded(reconnect)
    finally:
        await reconnect.aclose()


async def test_valid_cursor_still_replays_without_resync():
    """对照组：游标还在 history 里 → 继续补发之后的事件，不发 RESYNC。"""
    bus = EventBus()
    first = make_event(EventType.WARNING, {"message": "一"})
    second = make_event(EventType.QUESTIONS_CHANGED, {"questionGroupId": "g", "state": "waiting"})
    await bus.publish(first)
    await bus.publish(second)

    stream = bus.stream(last_event_id=first.id)
    try:
        chunk = await asyncio.wait_for(anext(stream), 5)
    finally:
        await stream.aclose()
    replayed = _parse_sse(chunk)
    assert replayed["type"] == "QUESTIONS_CHANGED"
    assert replayed["id"] == second.id


async def _expired_cursor_control(state: str) -> dict:
    """真实 EventBus：游标不在重放缓冲里 → 第一帧就是 replay_cursor_expired 的 RESYNC。"""
    bus = EventBus()
    await bus.publish(make_event(EventType.WARNING, {"message": "游标之前的噪声"}))
    await bus.publish(
        make_event(
            EventType.QUESTIONS_CHANGED,
            {"questionGroupId": "new" if state == "waiting" else "old", "state": state},
        )
    )
    stream = bus.stream(last_event_id="evt_000000000000")
    try:
        chunk = await asyncio.wait_for(anext(stream), 5)
        trailing = await _drain_bounded(stream)
    finally:
        await stream.aclose()
    assert trailing == []
    return {"sse": chunk, "control": _parse_sse(chunk)}


async def test_capture_sanitized_control_events_for_frontend():
    """把真实总线产生的控制事件记成 fixture 供前端复用（脱敏后只有 id/ts/reason/message）。"""
    overflow = {}
    for state in ("waiting", "answered"):
        run = await _overflow_control(DEFAULT_QUEUE_LIMIT, state)
        control = run["control"]
        assert set(control["data"]) == _CONTROL_DATA_KEYS
        overflow[state] = control
    expired = (await _expired_cursor_control("waiting"))["control"]
    assert expired["data"]["reason"] == _EXPIRED_REASON
    assert set(expired["data"]) == _CONTROL_DATA_KEYS

    payload = {
        "source": "backend/tests/test_events_overflow_resync.py",
        "how": "真实 EventBus(queue_limit=256)：先发 QUESTIONS_CHANGED，再发 256 条 TURN_END，期间不消费；收到的第一帧就是 RESYNC。replay_cursor_expired 用未知 Last-Event-ID 建流复现。",
        "overflow": overflow,
        "replay_cursor_expired": expired,
    }
    target = os.environ.get("QIO_RESYNC_FIXTURE_PATH")
    if target:
        path = Path(target)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        assert path.is_file()
    # 无论是否落盘，形状都必须能被前端当成一条 SSE 事件直接注入
    for control in [*overflow.values(), expired]:
        assert control["type"] == "RESYNC"
        assert control["id"].startswith("evt_")
        assert isinstance(control["ts"], str) and control["ts"]
