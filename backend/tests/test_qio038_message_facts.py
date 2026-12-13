# -*- coding: utf-8 -*-
"""QIO 0.38：消息事实实时同步事件（引用实时更新 / 媒体读取回执）。

缺口（基线 6c8da6ca）：卡片引用与媒体读取事实只有**读历史页**时才随
`message.cardRefs` / `message.media_facts` 回来；本轮刚发生的事实没有事件，
界面要刷新才出现。

共享合同（本文件锁死后端一侧）：
- 事件名固定 `EventType.MESSAGE_FACTS_CHANGED`，归类为总线**关键事件**；
- payload `{message_id, topic_id, turn_id, reason, card_refs?, media_facts?}`，
  只带这次真的变了的那一类事实（不制造空事件）；
- 没有宿主应用 / 没有总线时静默返回 False；总线抛错也不影响主流程。
"""

from __future__ import annotations

import asyncio
import sqlite3

from agent.api import bus as bus_module
from agent.api import events as events_module
from agent.interactive import message_facts, submission


class FakeBus:
    def __init__(self, *, fail: bool = False) -> None:
        self.events: list[object] = []
        self.fail = fail

    async def publish(self, event) -> None:
        if self.fail:
            raise RuntimeError("bus down")
        self.events.append(event)


class FakeOwner:
    def __init__(self, bus: FakeBus) -> None:
        self.bus = bus


def _conn() -> sqlite3.Connection:
    # 发布器只把 conn 当作「宿主应用」的钥匙，不查库。
    return sqlite3.connect(":memory:")


def _bind(conn: sqlite3.Connection, bus: FakeBus) -> FakeOwner:
    owner = FakeOwner(bus)
    submission.bind_background_owner(conn, owner)
    return owner


def test_event_type_exists_and_is_critical():
    assert (
        events_module.EventType.MESSAGE_FACTS_CHANGED.value == "MESSAGE_FACTS_CHANGED"
    )
    assert events_module.EventType.MESSAGE_FACTS_CHANGED in bus_module.CRITICAL_EVENTS
    # 关键事件不得同时被当成可合并 / 可丢弃的累计状态
    assert events_module.EventType.MESSAGE_FACTS_CHANGED not in bus_module.MERGEABLE_EVENTS


def test_publish_card_refs_only():
    conn = _conn()
    bus = FakeBus()
    _bind(conn, bus)
    try:
        published = asyncio.run(
            message_facts.publish_message_facts_changed(
                conn,
                message_id="msg_1",
                topic_id="topic_1",
                turn_id="turn_1",
                card_refs=[
                    {"refId": "ref_1", "cardId": "card_1", "version": 2, "title": "材料一"}
                ],
            )
        )
    finally:
        submission.unbind_background_owner(conn)
    assert published is True
    assert len(bus.events) == 1
    event = bus.events[0]
    assert event.type is events_module.EventType.MESSAGE_FACTS_CHANGED
    assert event.data["message_id"] == "msg_1"
    assert event.data["topic_id"] == "topic_1"
    assert event.data["turn_id"] == "turn_1"
    assert event.data["card_refs"][0]["refId"] == "ref_1"
    # 这次没有媒体事实：载荷里就不出现这个键（不给前端一条空列表）
    assert "media_facts" not in event.data


def test_publish_media_facts_only_keeps_frames():
    conn = _conn()
    bus = FakeBus()
    _bind(conn, bus)
    try:
        published = asyncio.run(
            message_facts.publish_message_facts_changed(
                conn,
                message_id="msg_2",
                turn_id="turn_2",
                media_facts=[
                    {
                        "id": "att_video",
                        "source": "video_sampled",
                        "read": True,
                        "frames": [{"at": 0}, {"at": 2}],
                    }
                ],
            )
        )
    finally:
        submission.unbind_background_owner(conn)
    assert published is True
    data = bus.events[0].data
    assert "card_refs" not in data
    fact = data["media_facts"][0]
    assert fact["id"] == "att_video"
    assert fact["source"] == "video_sampled"
    assert [frame["at"] for frame in fact["frames"]] == [0, 2]


def test_no_facts_means_no_event():
    conn = _conn()
    bus = FakeBus()
    _bind(conn, bus)
    try:
        assert (
            asyncio.run(
                message_facts.publish_message_facts_changed(conn, message_id="msg_3")
            )
            is False
        )
        # 形状不对的行被整条丢掉：只剩空列表 = 没有事实 = 不发事件
        assert (
            asyncio.run(
                message_facts.publish_message_facts_changed(
                    conn, message_id="msg_3", card_refs=["not-a-dict"]  # type: ignore[list-item]
                )
            )
            is False
        )
        # 没有 message_id 也无从定位消息
        assert (
            asyncio.run(
                message_facts.publish_message_facts_changed(
                    conn, message_id="", card_refs=[{"refId": "ref_x"}]
                )
            )
            is False
        )
    finally:
        submission.unbind_background_owner(conn)
    assert bus.events == []


def test_without_owner_is_silent():
    conn = _conn()
    try:
        assert (
            asyncio.run(
                message_facts.publish_message_facts_changed(
                    conn, message_id="msg_4", card_refs=[{"refId": "ref_1"}]
                )
            )
            is False
        )
    finally:
        submission.unbind_background_owner(conn)


def test_bus_failure_does_not_propagate():
    conn = _conn()
    bus = FakeBus(fail=True)
    _bind(conn, bus)
    try:
        assert (
            asyncio.run(
                message_facts.publish_message_facts_changed(
                    conn, message_id="msg_5", card_refs=[{"refId": "ref_1"}]
                )
            )
            is False
        )
    finally:
        submission.unbind_background_owner(conn)
