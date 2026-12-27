# -*- coding: utf-8 -*-
"""Phase 3C：逐连接 SSE 增量正文编码（契约 §4）。

只做纯 Python / asyncio 的总线驱动（不起 HTTP、不联网、不跑模型）：

* EventBus 仍保存 / 合并**权威累计快照**；只有显式 `assistant_stream="v2"` 的连接才在
  `subscriber.get()` 之后、`sse_format` 之前，按「这条连接实际发过什么」编码 append；
* append 只在同一身份、严格前缀增长、仍在 streaming、非 interim、seq 更大时出现：
  省略 content，带 append 后缀 / base_seq / seq；其余一律 full snapshot；
* 旧客户端（不带参数 / 其它值）载荷逐字节不变；总线历史与生产者事件绝不被改写；
* 订阅者合并掉中间快照后，append 相对**实际发出的**那一帧（不是被合并掉的那帧）；
* 新连接 / 重连第一条是快照；RESYNC / 溢出重置逐连接状态；编码状态有界。
"""

from __future__ import annotations

import asyncio
import json

import pytest

from agent.api.bus import (
    ASSISTANT_ENCODER_ACTIVE_LIMIT,
    ASSISTANT_STREAM_V2,
    EventBus,
    _AssistantStreamEncoder,
)
from agent.api.events import AgentEvent, EventType, make_event


# -- helpers ----------------------------------------------------------------


def _parse(chunk: str) -> dict:
    """把一帧 SSE 文本解析成 {id, type, ts, data}（并带 _sse_id / _sse_type 观测）。"""
    event_id = event_type = data_line = ""
    for line in chunk.splitlines():
        if line.startswith("id: "):
            event_id = line[len("id: "):]
        elif line.startswith("event: "):
            event_type = line[len("event: "):]
        elif line.startswith("data: "):
            data_line = line[len("data: "):]
    assert event_id and event_type and data_line, f"SSE frame incomplete: {chunk!r}"
    payload = json.loads(data_line)
    assert payload["id"] == event_id
    assert payload["type"] == event_type
    payload["_sse_id"] = event_id
    payload["_sse_type"] = event_type
    return payload


def _assistant(
    content: str,
    *,
    seq: int,
    streaming: bool = True,
    interim: bool = False,
    turn_id: str = "turn_1",
    delta_id: str = "dl_t1_1",
    answer_id: str = "ans_t1",
    topic_id: str | None = "topic_1",
    delivery_epoch: int = 1,
    role_evidence: str | None = "declared_answer",
    role: str | None = None,
    protocol_version: int | None = 2,
) -> AgentEvent:
    """构造生产者视角的 ASSISTANT 载荷（v2 生产者永远发权威累计快照）。"""
    data: dict = {
        "content": content,
        "interim": interim,
        "streaming": streaming,
        "delta_id": delta_id,
        "seq": seq,
        "stage_id": "st_1" if interim else None,
        "call_ids": [],
        "role_evidence": role_evidence,
        "turn_id": turn_id,
    }
    if role is not None:
        data["role"] = role
    if protocol_version is not None:
        data.update(
            {
                "protocol_version": protocol_version,
                "segment_id": None if interim else delta_id,
                "segment_seq": 0 if interim else 1,
                "answer_id": answer_id,
                "topic_id": topic_id,
                "delivery_epoch": delivery_epoch,
                "mode": "snapshot",
                "append": "",
            }
        )
    return make_event(EventType.ASSISTANT, data)


async def _subscribe(bus: EventBus, **kwargs):
    """打开一条 SSE 流并把它推进到「已注册订阅者、正等下一帧」。"""
    stream = bus.stream(**kwargs)
    pending = asyncio.create_task(anext(stream))
    await asyncio.sleep(0)
    return stream, pending


async def _next(stream, timeout: float = 1.0) -> str:
    return await asyncio.wait_for(anext(stream), timeout)


async def _publish_and_read(bus: EventBus, stream, event: AgentEvent) -> dict:
    await bus.publish(event)
    return _parse(await _next(stream))


# -- normal append ----------------------------------------------------------


async def test_v2_opt_in_encodes_strict_prefix_growth_as_append():
    bus = EventBus()
    stream, first = await _subscribe(bus, assistant_stream=ASSISTANT_STREAM_V2)
    try:
        e1 = _assistant("你好", seq=1)
        await bus.publish(e1)
        f1 = _parse(await asyncio.wait_for(first, 1.0))
        assert f1["data"]["mode"] == "snapshot"
        assert f1["data"]["content"] == "你好"
        assert f1["data"]["append"] == ""
        assert f1["id"] == e1.id and f1["ts"] == e1.ts

        e2 = _assistant("你好，世界", seq=2)
        f2 = await _publish_and_read(bus, stream, e2)
        d2 = f2["data"]
        assert d2["mode"] == "append"
        assert d2["append"] == "，世界", "append 必须只是相对已发前缀的新后缀"
        assert d2["base_seq"] == 1 and d2["seq"] == 2
        assert d2["streaming"] is True
        assert "content" not in d2, "append 帧不应再带整段 content（才真正省字节）"
        # 信封与身份字段原样保留
        assert f2["id"] == e2.id and f2["ts"] == e2.ts
        assert f2["_sse_id"] == e2.id and f2["_sse_type"] == "ASSISTANT"
        assert d2["protocol_version"] == 2
        assert d2["delta_id"] == "dl_t1_1" and d2["answer_id"] == "ans_t1"
        assert d2["topic_id"] == "topic_1" and d2["delivery_epoch"] == 1
        assert d2["interim"] is False and d2["turn_id"] == "turn_1"

        e3 = _assistant("你好，世界！", seq=3)
        f3 = await _publish_and_read(bus, stream, e3)
        assert f3["data"]["mode"] == "append"
        assert f3["data"]["append"] == "！"
        assert f3["data"]["base_seq"] == 2 and f3["data"]["seq"] == 3
        assert "content" not in f3["data"]

        # 总线历史 / 生产者事件仍是权威累计快照，没有被连接编码改写
        for original in (e1, e2, e3):
            assert original.data["mode"] == "snapshot"
            assert original.data["append"] == ""
        assert bus._history[-1].data["content"] == "你好，世界！"
        assert bus._history[-1].data["mode"] == "snapshot"
        assert bus._history[-1].data["append"] == ""
        assert bus._history[-1].id == e3.id
    finally:
        await stream.aclose()


async def test_merged_queue_events_encode_append_relative_to_actually_sent():
    """订阅者把 seq2、seq3 合并成 seq3 后，append 的后缀相对 seq1（真正发出过的那帧）。"""
    bus = EventBus()
    stream, first = await _subscribe(bus, assistant_stream="v2")
    try:
        await bus.publish(_assistant("第一段", seq=1))
        f1 = _parse(await asyncio.wait_for(first, 1.0))
        assert f1["data"]["content"] == "第一段" and f1["data"]["mode"] == "snapshot"

        # 两条权威快照先后入队、期间不消费 → _Subscriber 按 (type, turn_id, delta_id) 合并
        await bus.publish(_assistant("第一段，第二段", seq=2))
        e3 = _assistant("第一段，第二段，第三段", seq=3)
        await bus.publish(e3)

        f2 = _parse(await _next(stream))
        d2 = f2["data"]
        assert d2["mode"] == "append"
        assert d2["append"] == "，第二段，第三段", "后缀必须相对实际已发的 seq1，而不是被合并掉的 seq2"
        assert d2["base_seq"] == 1
        assert d2["seq"] == 3
        assert "content" not in d2
        assert f2["id"] == e3.id
        # 被合并掉的 seq2 不会再单独成帧：再发一条 live 增量，它必须是紧接 f2 之后的下一帧
        e4 = _assistant("第一段，第二段，第三段，第四段", seq=4)
        f4 = await _publish_and_read(bus, stream, e4)
        assert f4["data"]["mode"] == "append" and f4["data"]["append"] == "，第四段"
        assert f4["data"]["base_seq"] == 3 and f4["data"]["seq"] == 4
        # 总线历史（重放用）仍是每一条各自权威快照（包含被合并掉的那条快照的原文）
        assert [e.data["content"] for e in list(bus._history)] == [
            "第一段",
            "第一段，第二段",
            "第一段，第二段，第三段",
            "第一段，第二段，第三段，第四段",
        ]
        assert all(e.data["mode"] == "snapshot" for e in bus._history)
    finally:
        await stream.aclose()


# -- legacy clients unchanged ----------------------------------------------


@pytest.mark.parametrize(
    "kwargs",
    [
        {},
        {"assistant_stream": None},
        {"assistant_stream": "v1"},
        {"assistant_stream": "V2"},
        {"assistant_stream": ""},
    ],
    ids=["absent", "none", "v1", "uppercase", "empty"],
)
async def test_without_v2_opt_in_payloads_are_unchanged(kwargs):
    bus = EventBus()
    stream, first = await _subscribe(bus, **kwargs)
    try:
        e1 = _assistant("旧客户端第一段", seq=1)
        await bus.publish(e1)
        f1 = _parse(await asyncio.wait_for(first, 1.0))
        e2 = _assistant("旧客户端第一段，第二段", seq=2)
        f2 = await _publish_and_read(bus, stream, e2)
        # 每帧都是完整累计快照，与发布时的载荷逐字段相同（不做任何转换）
        assert f1["data"] == e1.data
        assert f2["data"] == e2.data
        assert f1["id"] == e1.id and f2["id"] == e2.id
        assert f2["data"]["mode"] == "snapshot" and f2["data"]["content"] == "旧客户端第一段，第二段"
    finally:
        await stream.aclose()


async def test_legacy_producer_events_pass_through_a_v2_stream_unchanged():
    """没有 protocol_version 的旧生产端事件：即便连接 opt-in，也原样透传。"""
    bus = EventBus()
    stream, first = await _subscribe(bus, assistant_stream="v2")
    try:
        e1 = _assistant("旧事件一", seq=1, protocol_version=None)
        await bus.publish(e1)
        f1 = _parse(await asyncio.wait_for(first, 1.0))
        e2 = _assistant("旧事件一二", seq=2, protocol_version=None)
        f2 = await _publish_and_read(bus, stream, e2)
        assert f1["data"] == e1.data
        assert f2["data"] == e2.data
    finally:
        await stream.aclose()


# -- first / reconnect snapshot --------------------------------------------


async def test_new_connection_first_event_is_a_snapshot_not_append():
    bus = EventBus()
    e1 = _assistant("早先已经发出去的正文", seq=1)
    await bus.publish(e1)  # 没有任何订阅者
    stream, first = await _subscribe(bus, assistant_stream="v2")
    try:
        # 新连接没有游标：不重放历史（挂在 same generator 上的 pending anext 不应立刻拿到任何东西）。
        # 不能在这里再对同一个异步生成器调用 anext（会 already running）；等 pending 任务本身即可。
        await asyncio.sleep(0.01)
        assert not first.done(), "新连接不应重放历史事件"
        e2 = _assistant("早先已经发出去的正文，再加一段", seq=2)
        await bus.publish(e2)
        f2 = _parse(await asyncio.wait_for(first, 1.0))
        assert f2["id"] == e2.id
        assert f2["data"]["mode"] == "snapshot"
        assert f2["data"]["content"] == "早先已经发出去的正文，再加一段"
        assert f2["data"]["append"] == ""
        assert "base_seq" not in f2["data"]
    finally:
        await stream.aclose()


async def test_reconnect_first_event_is_snapshot_then_append_resumes_from_it():
    bus = EventBus()
    e1 = _assistant("甲", seq=1)
    e2 = _assistant("甲乙", seq=2)
    e3 = _assistant("甲乙丙", seq=3)
    for event in (e1, e2, e3):
        await bus.publish(event)

    # 重连带 Last-Event-ID=e1.id：订阅者的既有合并语义会把重放的 e2、e3（同 turn/delta）
    # 合并成**一条权威累计快照 e3(seq=3, "甲乙丙")**；每条连接编码状态为空 → 这第一条是快照。
    stream = bus.stream(last_event_id=e1.id, assistant_stream="v2")
    try:
        replayed = _parse(await _next(stream))
        assert replayed["id"] == e3.id and replayed["data"]["mode"] == "snapshot"
        assert replayed["data"]["content"] == "甲乙丙"
        assert replayed["data"]["seq"] == 3
        # 之后的实时帧相对刚实际发出的 e3 拼接（base_seq = 3，而不是更早的 e2.seq）
        e4 = _assistant("甲乙丙丁", seq=4)
        f4 = await _publish_and_read(bus, stream, e4)
        assert f4["id"] == e4.id and f4["data"]["seq"] == 4
        assert f4["data"]["mode"] == "append" and f4["data"]["append"] == "丁"
        assert f4["data"]["base_seq"] == 3
        # 被合并掉的 e2 没有单独成帧：f4 已消费完，不会有更多旧帧。不在这里再 anext
        # 同一个生成器并超时取消（会让可选的后续 aclose 遇到已关闭状态）。
    finally:
        await stream.aclose()

    # 断线重连（游标 e3）：重放只有 e4 一条 → 新连接第一条必须是完整快照（不相对连接空状态 append）
    again, pending5 = await _subscribe(bus, last_event_id=e3.id, assistant_stream="v2")
    try:
        f_replay = _parse(await asyncio.wait_for(pending5, 1.0))
        assert f_replay["id"] == e4.id, f_replay
        assert f_replay["type"] == "ASSISTANT"
        assert f_replay["data"]["mode"] == "snapshot"
        assert f_replay["data"]["content"] == "甲乙丙丁"
        assert "base_seq" not in f_replay["data"]
        # 之后同连接上的实时增量相对刚收到的快照 e4 拼接（base_seq=4）
        e5 = _assistant("甲乙丙丁戊", seq=5)
        f5 = await _publish_and_read(bus, again, e5)
        assert f5["id"] == e5.id, f5
        assert f5["data"]["mode"] == "append"
        assert f5["data"]["append"] == "戊"
        assert f5["data"]["base_seq"] == 4
    finally:
        await again.aclose()


# -- final snapshot / calibration ------------------------------------------


async def test_final_calibration_is_always_full_snapshot():
    bus = EventBus()
    stream, first = await _subscribe(bus, assistant_stream="v2")
    try:
        await bus.publish(_assistant("草稿", seq=1))
        f1 = _parse(await asyncio.wait_for(first, 1.0))
        assert f1["data"]["mode"] == "snapshot"

        # streaming=True 且严格前缀增长 → append
        f2 = await _publish_and_read(bus, stream, _assistant("草稿继续", seq=2))
        assert f2["data"]["mode"] == "append" and f2["data"]["append"] == "继续"

        # final 校准：content 仍是严格前缀增长（多了一个新字符），但 streaming=False → 必须快照
        final = _assistant("草稿继续！校准后完整正文", seq=3, streaming=False)
        f3 = await _publish_and_read(bus, stream, final)
        d3 = f3["data"]
        assert d3["mode"] == "snapshot", "final / 收尾校准永远不能伪装成 append"
        assert d3["content"] == "草稿继续！校准后完整正文"
        assert d3["append"] == ""
        assert d3["streaming"] is False
        assert "base_seq" not in d3
        assert f3["id"] == final.id and f3["ts"] == final.ts

        # final 之后该身份状态已丢弃：再来的 streaming 增长也只能是快照
        f4 = await _publish_and_read(
            bus, stream, _assistant("草稿继续！校准后完整正文，更多", seq=4, streaming=True)
        )
        assert f4["data"]["mode"] == "snapshot"
        assert f4["data"]["content"] == "草稿继续！校准后完整正文，更多"
    finally:
        await stream.aclose()


async def test_non_prefix_redaction_or_calibration_change_forces_snapshot():
    bus = EventBus()
    stream, first = await _subscribe(bus, assistant_stream="v2")
    try:
        await bus.publish(_assistant("答案是 12", seq=1))
        f1 = _parse(await asyncio.wait_for(first, 1.0))
        assert f1["data"]["mode"] == "snapshot"

        # 校准 / 改写：streaming 仍为 true，但新全文不是已发前缀的延伸 → 快照
        calibrated = _assistant("答案是 13", seq=2)
        f2 = await _publish_and_read(bus, stream, calibrated)
        assert f2["data"]["mode"] == "snapshot"
        assert f2["data"]["content"] == "答案是 13"
        assert f2["data"]["append"] == ""

        # 只剩脱敏后的文本（原先前缀是明文，现在被打码）→ 不匹配 → 快照
        redacted = _assistant("答案是 ****", seq=3)
        f3 = await _publish_and_read(bus, stream, redacted)
        assert f3["data"]["mode"] == "snapshot" and f3["data"]["content"] == "答案是 ****"

        # 与上次发出完全相同（不是**严格**前缀增长）→ 快照
        same = await _publish_and_read(bus, stream, _assistant("答案是 ****", seq=4))
        assert same["data"]["mode"] == "snapshot" and same["data"]["content"] == "答案是 ****"

        # 变短（撤回）→ 快照
        shorter = await _publish_and_read(bus, stream, _assistant("答案是", seq=5))
        assert shorter["data"]["mode"] == "snapshot" and shorter["data"]["content"] == "答案是"

        # 快照之后，基准变成这帧实际发出的内容；后续的严格前缀增长恢复正常 append
        grown = await _publish_and_read(bus, stream, _assistant("答案是**", seq=6))
        assert grown["data"]["mode"] == "append"
        assert grown["data"]["append"] == "**" and grown["data"]["base_seq"] == 5
    finally:
        await stream.aclose()


# -- identity / role / interim changes --------------------------------------


@pytest.mark.parametrize(
    ("label", "change"),
    [
        ("answer_id", {"answer_id": "ans_t1_e2", "delivery_epoch": 2, "topic_id": "topic_2"}),
        ("topic_id", {"topic_id": "topic_2"}),
        ("delivery_epoch", {"delivery_epoch": 2}),
        ("role_evidence", {"role_evidence": "undeclared_answer"}),
        ("role", {"role": "interim"}),
        ("interim", {"interim": True}),
        ("turn_id", {"turn_id": "turn_2", "answer_id": "ans_t2"}),
    ],
)
async def test_identity_or_role_change_forces_snapshot(label, change):
    bus = EventBus()
    stream, first = await _subscribe(bus, assistant_stream="v2")
    try:
        e1 = _assistant("原来的正文", seq=1)
        await bus.publish(e1)
        f1 = _parse(await asyncio.wait_for(first, 1.0))
        assert f1["data"]["mode"] == "snapshot"
        e2 = _assistant("原来的正文，新身份下再多一些", seq=2, **change)
        f2 = await _publish_and_read(bus, stream, e2)
        assert f2["data"]["mode"] == "snapshot", f"{label} 变了绝不能 append"
        assert f2["data"]["content"] == "原来的正文，新身份下再多一些"
        assert f2["data"]["append"] == ""
        assert f2["data"]["mode"] == "snapshot" and "base_seq" not in f2["data"]
    finally:
        await stream.aclose()


async def test_delta_id_change_is_a_new_segment_snapshot():
    bus = EventBus()
    stream, first = await _subscribe(bus, assistant_stream="v2")
    try:
        await bus.publish(_assistant("第一段正文", seq=1, delta_id="dl_t1_1"))
        f1 = _parse(await asyncio.wait_for(first, 1.0))
        assert f1["data"]["mode"] == "snapshot"
        second = _assistant("第一段正文，第二段", seq=2, delta_id="dl_t1_2")
        f2 = await _publish_and_read(bus, stream, second)
        assert f2["data"]["mode"] == "snapshot" and f2["data"]["content"] == "第一段正文，第二段"
        # 两个段各自的编码状态互不干扰：第二段自己的后续增长相对它 append
        f3 = await _publish_and_read(
            bus, stream, _assistant("第一段正文，第二段又长了些", seq=3, delta_id="dl_t1_2")
        )
        assert f3["data"]["mode"] == "append" and f3["data"]["append"] == "又长了些"
        assert f3["data"]["base_seq"] == 2
    finally:
        await stream.aclose()


async def test_interim_events_stay_full_snapshots_even_on_v2_stream():
    bus = EventBus()
    stream, first = await _subscribe(bus, assistant_stream="v2")
    try:
        e1 = _assistant("先读一下文件", seq=1, interim=True, delta_id="dl_int_1")
        await bus.publish(e1)
        f1 = _parse(await asyncio.wait_for(first, 1.0))
        e2 = _assistant("先读一下文件，再整理", seq=2, interim=True, delta_id="dl_int_1")
        f2 = await _publish_and_read(bus, stream, e2)
        for frame, event in ((f1, e1), (f2, e2)):
            assert frame["data"]["interim"] is True
            assert frame["data"]["mode"] == "snapshot"
            assert frame["data"]["append"] == ""
            assert frame["data"]["content"] == event.data["content"]
            assert "base_seq" not in frame["data"]
        # 过程说明 → 正式回答的提升 / 交替：interim 与 interim=False 身份不同 → 快照
        f3 = await _publish_and_read(bus, stream, _assistant("先读一下文件，再整理。这是回答", seq=3, interim=False, delta_id="dl_int_1"))
        assert f3["data"]["mode"] == "snapshot" and f3["data"]["interim"] is False
    finally:
        await stream.aclose()


# -- RESYNC / overflow resets ----------------------------------------------


async def test_subscriber_overflow_resync_resets_encoder_and_next_frame_is_snapshot():
    bus = EventBus(queue_limit=2)
    stream, first = await _subscribe(bus, assistant_stream="v2")
    try:
        await bus.publish(_assistant("一二", seq=1))
        f1 = _parse(await asyncio.wait_for(first, 1.0))
        assert f1["data"]["mode"] == "snapshot"

        # 缓冲全是关键事件时再塞满 → 丢弃失真区间并要求 RESYNC
        for n in range(3):
            await bus.publish(make_event(EventType.WARNING, {"n": n}))
        resync = _parse(await _next(stream))
        assert resync["type"] == "RESYNC"
        assert resync["data"]["reason"] == "subscriber_backlog_overflow"

        # RESYNC 之后编码状态已清空：下一条仍严格前缀增长的 streaming 快照只能是完整快照
        e2 = _assistant("一二三", seq=2)
        f2 = await _publish_and_read(bus, stream, e2)
        assert f2["data"]["mode"] == "snapshot"
        assert f2["data"]["content"] == "一二三"
        assert f2["data"]["append"] == ""
        assert "base_seq" not in f2["data"]

        # 重新以 f2 为基准，后续增量恢复 append
        e3 = _assistant("一二三四", seq=3)
        f3 = await _publish_and_read(bus, stream, e3)
        assert f3["data"]["mode"] == "append" and f3["data"]["append"] == "四"
        assert f3["data"]["base_seq"] == 2
    finally:
        await stream.aclose()


async def test_resync_control_event_resets_encoder_on_a_live_connection():
    bus = EventBus()
    stream, first = await _subscribe(bus, assistant_stream="v2")
    try:
        await bus.publish(_assistant("甲乙", seq=1))
        f1 = _parse(await asyncio.wait_for(first, 1.0))
        assert f1["data"]["mode"] == "snapshot"
        await bus.publish(make_event(EventType.RESYNC, {"reason": "test_reset"}))
        control = _parse(await _next(stream))
        assert control["type"] == "RESYNC"
        f2 = await _publish_and_read(bus, stream, _assistant("甲乙丙", seq=2))
        assert f2["data"]["mode"] == "snapshot" and f2["data"]["content"] == "甲乙丙"
    finally:
        await stream.aclose()


async def test_expired_replay_cursor_resync_begins_with_control_then_snapshot():
    bus = EventBus()
    for i in range(3):
        await bus.publish(make_event(EventType.WARNING, {"n": i}))
    stream = bus.stream(last_event_id="evt_from_a_previous_process", assistant_stream="v2")
    try:
        control = _parse(await _next(stream))
        assert control["type"] == "RESYNC"
        assert control["data"]["reason"] == "replay_cursor_expired"
        f1 = await _publish_and_read(bus, stream, _assistant("断线重连后的新正文", seq=1))
        assert f1["data"]["mode"] == "snapshot" and f1["data"]["content"] == "断线重连后的新正文"
    finally:
        await stream.aclose()


# -- replay + multi-subscriber isolation ------------------------------------


async def test_replay_to_reconnecting_v2_client_encodes_from_what_it_receives():
    bus = EventBus()
    e1 = _assistant("一", seq=1)
    e2 = _assistant("一二", seq=2)
    e3 = _assistant("一二三", seq=3)
    for event in (e1, e2, e3):
        await bus.publish(event)
    assert [e.id for e in bus._history] == [e1.id, e2.id, e3.id]

    # 重连带 e1：重放缓冲里的 e2、e3 被 _Subscriber 的既有合并语义合并成一条权威快照 e3。
    stream = bus.stream(last_event_id=e1.id, assistant_stream="v2")
    try:
        replayed = _parse(await _next(stream))
        assert replayed["id"] == e3.id and replayed["data"]["mode"] == "snapshot"
        assert replayed["data"]["content"] == "一二三"
        assert replayed["data"]["seq"] == 3
        # 之后实时增量相对实际发出的 e3 append（base_seq=3，不是被合并的 e2.seq）
        e4 = _assistant("一二三四", seq=4)
        f4 = await _publish_and_read(bus, stream, e4)
        assert f4["data"]["mode"] == "append" and f4["data"]["append"] == "四"
        assert f4["data"]["base_seq"] == 3
    finally:
        await stream.aclose()
    # 重放没有改写历史：从 e3 起连时重放的是 e4 这一条；新连接编码状态为空 → 第一条必须是
    # 完整快照 e4（而不是相对看不到的 e3 append）；之后实时 e5 才能相对它拼接。
    again, pending5 = await _subscribe(bus, last_event_id=e3.id, assistant_stream="v2")
    try:
        g_replay = _parse(await asyncio.wait_for(pending5, 1.0))
        assert g_replay["id"] == e4.id, g_replay
        assert g_replay["type"] == "ASSISTANT"
        assert g_replay["data"]["mode"] == "snapshot"
        assert g_replay["data"]["content"] == "一二三四"
        assert "base_seq" not in g_replay["data"]
        e5 = _assistant("一二三四五", seq=5)
        g5 = await _publish_and_read(bus, again, e5)
        assert g5["id"] == e5.id and g5["data"]["mode"] == "append"
        assert g5["data"]["append"] == "五" and g5["data"]["base_seq"] == 4
    finally:
        await again.aclose()


async def test_two_connections_have_independent_encoder_state():
    bus = EventBus()
    legacy, legacy_first = await _subscribe(bus)
    modern, modern_first = await _subscribe(bus, assistant_stream="v2")
    try:
        e1 = _assistant("共享正文", seq=1)
        await bus.publish(e1)
        l1 = _parse(await asyncio.wait_for(legacy_first, 1.0))
        m1 = _parse(await asyncio.wait_for(modern_first, 1.0))
        assert l1["data"] == e1.data
        assert m1["data"]["mode"] == "snapshot"

        e2 = _assistant("共享正文继续", seq=2)
        await bus.publish(e2)
        l2 = _parse(await _next(legacy))
        m2 = _parse(await _next(modern))
        assert l2["data"] == e2.data and l2["data"]["content"] == "共享正文继续"
        assert m2["data"]["mode"] == "append" and m2["data"]["append"] == "继续"
        assert m2["data"]["base_seq"] == 1
        # 编码 append 不会污染旧连接或总线历史
        assert bus._history[-1].data == e2.data
    finally:
        await legacy.aclose()
        await modern.aclose()


# -- bounded state ----------------------------------------------------------


def test_encoder_state_is_bounded_only_active_identities_and_drops_on_final_or_turn_end():
    encoder = _AssistantStreamEncoder(limit=2)
    events = [
        _assistant("一", seq=1, delta_id="dl_a"),
        _assistant("二", seq=1, delta_id="dl_b"),
        _assistant("三", seq=1, delta_id="dl_c"),
    ]
    for event in events:
        out = encoder.encode(event)
        assert out.data["mode"] == "snapshot"
        assert out.data["content"] == event.data["content"]
    # 只保留最近 limit 个活跃身份（有界），且没有改写入参事件
    assert len(encoder) == 2
    assert len(encoder) <= ASSISTANT_ENCODER_ACTIVE_LIMIT
    assert all(event.data["mode"] == "snapshot" for event in events)
    # 被淘汰的身份下一条会是快照（不相对遗忘的正文拼接）
    evicted = encoder.encode(_assistant("一，更多", seq=2, delta_id="dl_a"))
    assert evicted.data["mode"] == "snapshot" and evicted.data["content"] == "一，更多"
    # 仍被保留的最新身份可以 append
    kept = encoder.encode(_assistant("三，继续", seq=2, delta_id="dl_c"))
    assert kept.data["mode"] == "append" and kept.data["append"] == "，继续"
    # final 快照后释放该身份
    final = encoder.encode(_assistant("三，继续。结束", seq=3, delta_id="dl_c", streaming=False))
    assert final.data["mode"] == "snapshot" and final.data["content"] == "三，继续。结束"
    # dl_c 已随 final 释放；之前仍在活跃的 dl_b 还在（limit=2：给出 dl_a 后剩 dl_b、dl_c）
    assert len(encoder) == 1
    assert encoder.encode(_assistant("三，继续。结束。再加", seq=4, delta_id="dl_c")).data["mode"] == "snapshot"
    evicted_b = encoder.encode(_assistant("二，还在", seq=2, delta_id="dl_b"))
    assert evicted_b.data["mode"] == "snapshot" and evicted_b.data["content"] == "二，还在"
    # TURN_END 释放整轮全部活跃身份
    encoder.encode(_assistant("甲的流式正文", seq=1, delta_id="dl_t1_a", turn_id="turn_1"))
    encoder.encode(_assistant("乙的流式正文", seq=1, delta_id="dl_t2_a", turn_id="turn_2"))
    assert len(encoder) == 2
    ended = encoder.encode(make_event(EventType.TURN_END, {"turn_id": "turn_1"}))
    assert ended.type is EventType.TURN_END and ended.data == {"turn_id": "turn_1"}
    assert len(encoder) == 1
    encoder.reset()
    assert len(encoder) == 0
