# -*- coding: utf-8 -*-
"""QIO 0.38 实测问题 #15：模型收到了图片与视频抽样帧，附件却显示「未读取」。

缺口（基线 6c8da6ca）：媒体材料解析（`materials.resolve_media`）已经产出诚实回执，
但它只进本轮提示词；历史页从来没有 `message.media_facts` 的写入方，前端
`components/mediaFacts.ts` 因此只能显示「这一轮没有媒体读取事实」。

本文件锁死三件事（共享契约 docs/qio-038-live-audit-contract.md §1.3）：

1. 事实以**实际放进请求的媒体**为依据：抽样帧必须映射回**原视频附件 id**
   （不是抽样帧临时文件），准备完成但没送出的条目保留 read=false + 真实原因；
2. 事实写进**该轮用户消息**的历史（messages.raw），刷新后与送出当轮一致：
   消息 raw 里其它程序事实（intent_execution 等）一个字不动；
3. 历史投影与 `MESSAGE_FACTS_CHANGED` 事件载荷**逐字段同形**（同一份 facts），
   且历史写成功才发事件。
"""

from __future__ import annotations

import asyncio
import json

from agent.interactive import message_media_facts, submission


class FakeBus:
    def __init__(self) -> None:
        self.events: list[object] = []

    async def publish(self, event) -> None:
        self.events.append(event)


class FakeOwner:
    def __init__(self, bus: FakeBus) -> None:
        self.bus = bus


def _insert_user_message(conn, message_id: str = "msg_media_1", *, raw: dict | None = None) -> str:
    conn.execute(
        "INSERT INTO messages (id, fragment_id, role, content, content_type, raw,"
        " created_at, storage_tier, turn_id) VALUES (?, NULL, 'user', '看看附件', 'text', ?,"
        " '2026-12-13T06:44:00+00:00', 'hot', 'turn_media_1')",
        (message_id, json.dumps(raw or {}, ensure_ascii=False)),
    )
    return message_id


def _video_entry(*, read: bool = True, frames: int = 6, reason: str = "") -> dict:
    """`materials` 给视频的一条真实回执（抽样帧交付 / 没交出去两种形态）。"""
    entry = {
        "cardId": "att_video",
        "kind": "file",
        "label": "sample.mp4",
        "source": "video_sampled" if read else "video_unsupported",
        "version": "v1",
        "read": read,
        "bytes": 23777,
        "reason": reason,
        "attachmentId": "att_video",
        "notes": [],
        "engine": {"provider": "ffmpeg", "model": "ffmpeg.exe"},
        "range": {"start": 0.0, "end": 5.0},
        "frames": [{"at": float(i)} for i in range(frames)],
        "transcript": None,
    }
    if not read:
        entry["frames"] = [{"at": float(i)} for i in range(frames)]
    return entry


def _image_entry() -> dict:
    return {
        "cardId": "att_image",
        "kind": "file",
        "label": "sample.png",
        "source": "image_delivered",
        "version": "v1",
        "read": True,
        "bytes": 529,
        "reason": "",
        "attachmentId": "att_image",
        "notes": [],
        "engine": {},
        "range": {"start": None, "end": None},
        "frames": [],
        "transcript": None,
    }


# ---------------------------------------------------------------------------
# 1. entry → fact：原附件 id / 抽样帧 / 准备完成但未送出
# ---------------------------------------------------------------------------


def test_sampled_frames_map_back_to_the_original_video_attachment():
    facts = message_media_facts.facts_from_entries([_image_entry(), _video_entry()])
    assert [fact["id"] for fact in facts] == ["att_image", "att_video"]
    video = facts[1]
    assert video["source"] == "video_sampled"
    assert video["read"] is True
    # 6 帧全部记在这条**原视频附件**上，帧里只有时间点（没有临时文件路径）
    assert len(video["frames"]) == 6
    assert video["frames"][0] == {"at": 0.0}
    assert all(set(frame) == {"at"} for frame in video["frames"])
    assert video["range"] == {"start": 0.0, "end": 5.0}
    assert video["engine"] == {"provider": "ffmpeg", "model": "ffmpeg.exe"}
    assert video["bytes"] == 23777
    # 时间戳是事实发生的时间，不是从附件名 / 内容猜的
    assert video["at"]


def test_prepared_but_not_delivered_keeps_reason_and_is_not_reported_as_read():
    reason = "本机转换程序抽到了 6 帧，但当前模型链路没有图片能力：本次没有把任何画面交给模型"
    facts = message_media_facts.facts_from_entries([_video_entry(read=False, reason=reason)])
    assert len(facts) == 1
    fact = facts[0]
    assert fact["read"] is False
    assert fact["source"] == "video_unsupported"
    assert fact["reason"] == reason
    # 准备阶段真的抽到的帧还在（「准备了什么」与「送达了什么」分开说）
    assert len(fact["frames"]) == 6


def test_rows_without_source_are_not_facts():
    facts = message_media_facts.facts_from_entries(
        [
            {"label": "只有名字的旧记录", "read": True},
            "not-a-dict",  # type: ignore[list-item]
            {"source": "image_delivered", "attachmentId": "att_ok", "read": True},
        ]
    )
    assert [fact["id"] for fact in facts] == ["att_ok"]
    assert len(facts) == 1


# ---------------------------------------------------------------------------
# 2. 写历史 / 读历史：同一份事实，其它程序事实不动
# ---------------------------------------------------------------------------


def test_saved_facts_survive_in_message_history(db_conn):
    # 用户消息可能已经有别的程序事实（互动续作）：只覆盖 media_facts 一个键
    _insert_user_message(
        db_conn,
        raw={"intent_execution": {"record_key": "ie:sub:1", "attempt": 1}},
    )
    facts = message_media_facts.facts_from_entries([_image_entry(), _video_entry()])
    saved = message_media_facts.save_message_media_facts(
        db_conn, message_id="msg_media_1", facts=facts
    )
    assert [fact["id"] for fact in saved] == ["att_image", "att_video"]

    loaded = message_media_facts.load_message_media_facts(db_conn, ["msg_media_1", "msg_missing"])
    assert list(loaded) == ["msg_media_1"]
    assert loaded["msg_media_1"] == saved

    raw = json.loads(
        db_conn.execute("SELECT raw FROM messages WHERE id = ?", ("msg_media_1",)).fetchone()["raw"]
    )
    assert raw["intent_execution"] == {"record_key": "ie:sub:1", "attempt": 1}
    assert raw["media_facts"] == saved


def test_decorate_messages_adds_the_same_projection_without_touching_other_messages(db_conn):
    _insert_user_message(db_conn, "msg_with_facts")
    _insert_user_message(db_conn, "msg_without_facts")
    facts = message_media_facts.facts_from_entries([_video_entry()])
    message_media_facts.save_message_media_facts(db_conn, message_id="msg_with_facts", facts=facts)

    page = [{"id": "msg_with_facts", "role": "user"}, {"id": "msg_without_facts", "role": "user"}]
    decorated = message_media_facts.decorate_messages(db_conn, page)
    assert decorated[0]["media_facts"] == facts
    assert "media_facts" not in decorated[1]
    # 只读装饰：调用方给的原始行不被就地改动
    assert "media_facts" not in page[0]


# ---------------------------------------------------------------------------
# 3. 历史与事件同形；历史写成功才发事件
# ---------------------------------------------------------------------------


def test_history_and_realtime_event_share_one_shape(db_conn):
    _insert_user_message(db_conn)
    bus = FakeBus()
    submission.bind_background_owner(db_conn, FakeOwner(bus))
    try:
        facts = asyncio.run(
            message_media_facts.record_for_turn(
                db_conn,
                message_id="msg_media_1",
                turn_id="turn_media_1",
                topic_id="topic_media_1",
                entries=[_image_entry(), _video_entry()],
            )
        )
    finally:
        submission.unbind_background_owner(db_conn)

    assert len(bus.events) == 1
    event = bus.events[0]
    assert event.type.value == "MESSAGE_FACTS_CHANGED"
    assert event.data["message_id"] == "msg_media_1"
    assert event.data["turn_id"] == "turn_media_1"
    assert event.data["topic_id"] == "topic_media_1"
    assert event.data["media_facts"] == facts

    # 刷新（历史页投影）看到的就是事件里那一份，逐字段相同
    loaded = message_media_facts.load_message_media_facts(db_conn, ["msg_media_1"])
    assert loaded["msg_media_1"] == event.data["media_facts"]
    assert [fact["id"] for fact in loaded["msg_media_1"]] == ["att_image", "att_video"]


def test_missing_message_means_no_event(db_conn):
    bus = FakeBus()
    submission.bind_background_owner(db_conn, FakeOwner(bus))
    try:
        facts = asyncio.run(
            message_media_facts.record_for_turn(
                db_conn,
                message_id="msg_not_in_history",
                turn_id="turn_x",
                entries=[_image_entry()],
            )
        )
    finally:
        submission.unbind_background_owner(db_conn)
    assert facts == []
    assert bus.events == []


def test_no_entries_means_no_write_and_no_event(db_conn):
    _insert_user_message(db_conn)
    bus = FakeBus()
    submission.bind_background_owner(db_conn, FakeOwner(bus))
    try:
        facts = asyncio.run(
            message_media_facts.record_for_turn(
                db_conn, message_id="msg_media_1", turn_id="turn_media_1", entries=[]
            )
        )
    finally:
        submission.unbind_background_owner(db_conn)
    assert facts == []
    assert bus.events == []
    raw = json.loads(
        db_conn.execute("SELECT raw FROM messages WHERE id = ?", ("msg_media_1",)).fetchone()["raw"]
    )
    assert "media_facts" not in raw
