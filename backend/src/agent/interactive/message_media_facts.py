# -*- coding: utf-8 -*-
"""媒体读取事实：**这一轮真正交给模型的内容**，按原附件 / 原消息记录。

为什么需要这个模块（QIO 0.38 实测问题 #15）：

* 媒体材料解析（`interactive/materials.resolve_media`）已经产出诚实的事实
  （交付了哪些字节 / 抽样了哪几帧 / 为什么没交付），但它此前只进**本轮提示词**；
* 界面上的附件回执读的是历史页 `message.media_facts`（前端 `components/mediaFacts.ts`），
  而那个字段从来没有写入方 —— 于是模型实际收到了原图和 6 张抽样帧，附件却一直显示
  「这一轮没有媒体读取事实」。

本模块是**唯一写入方 / 读取方**（共享契约 docs/qio-038-live-audit-contract.md §1.3）：

* 写入：把 `resolve_media` 产出的 `entries` 归一成 `media_facts` 行，存进
  **该轮用户消息**的 `messages.raw["media_facts"]`（与 `intent_execution` /
  `question_resume` 同一个「消息元数据」位置：同一条消息自己的程序事实）；
* 读取：历史页按消息 id 批量取出同一份投影（`decorate_messages`），
  与实时事件逐字段相同；
* 实时：写库成功之后调用共享发布器 `interactive/message_facts.publish_message_facts_changed`
  发 `MESSAGE_FACTS_CHANGED`（同一份 facts；不另造事件、不另写映射）。

形状（与前端 `components/mediaFacts.ts::MediaFactInput` 对齐，只保留真话）：

```jsonc
{ "id": "原附件 id", "label": "原文件名",
  "source": "image_delivered|image_unsupported|audio_delivered|audio_transcribed|
             audio_unsupported|video_delivered|video_sampled|video_unsupported",
  "read": true, "reason": "失败原因（可选）", "frames": [{"at": 0}], "bytes": 12345,
  "range": {"start": 0, "end": 12}, "engine": {"provider": "ffmpeg", "model": "ffmpeg.exe"},
  "transcript": "转写文字（可选）", "at": "2026-12-13T06:44:02+00:00" }
```

两条硬约束：

1. **抽样帧映射回原视频附件**：entries 里的 `attachmentId` 是候选附件（原视频）的 id，
   抽样帧只是临时文件 —— 这里只认 `attachmentId`，绝不用临时帧路径 / 临时 id 顶替，
   否则前端按附件 id 关联时会挂到不存在的附件上（= 界面继续显示「没有事实」）；
2. **没有 `source` 的行不成事实**（与发布器同一口径）：宁可少一条，也不编造一条
   「已交付」。
"""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Iterable, Mapping
from typing import Any

from agent.interactive import message_facts, models

logger = logging.getLogger(__name__)

#: messages.raw 里的元数据键（唯一来源；读侧也按它取值）。
RAW_KEY = "media_facts"

def _text(value: Any) -> str:
    return str(value or "").strip()


def _frames_of(value: Any) -> list[dict[str, float]]:
    """抽样帧时间点：只保留有限数字（给前端 `frames[].at`）。"""
    rows = value if isinstance(value, list) else []
    out: list[dict[str, float]] = []
    for item in rows:
        raw = item.get("at") if isinstance(item, Mapping) else item
        try:
            at = float(raw)
        except (TypeError, ValueError):
            continue
        if at != at or at in (float("inf"), float("-inf")):  # NaN / 无穷不是时间点
            continue
        out.append({"at": at})
    return out


def _range_of(value: Any) -> dict[str, float] | None:
    if not isinstance(value, Mapping):
        return None
    start = value.get("start")
    end = value.get("end")
    out: dict[str, float] = {}
    for key, raw in (("start", start), ("end", end)):
        if raw is None:
            continue
        try:
            number = float(raw)
        except (TypeError, ValueError):
            continue
        if number != number or number in (float("inf"), float("-inf")):
            continue
        out[key] = number
    return out or None


def _engine_of(value: Any) -> dict[str, str] | None:
    if not isinstance(value, Mapping):
        return None
    provider = _text(value.get("provider"))
    engine_model = _text(value.get("model"))
    if not provider and not engine_model:
        return None
    return {"provider": provider, "model": engine_model}


def _fact_from_entry(entry: Any) -> dict[str, Any] | None:
    """一条材料 entry → 一条媒体事实；形状不对 / 没有 source 就返回 None。"""
    if not isinstance(entry, Mapping):
        return None
    source = _text(entry.get("source"))
    if not source:
        return None
    # 原附件 id：视频抽样帧同样映射回**原视频附件**（entries 只带候选附件的 id）。
    fact: dict[str, Any] = {
        "id": _text(entry.get("attachmentId")),
        "label": _text(entry.get("label")),
        "source": source,
        "read": bool(entry.get("read")),
    }
    # 「准备完成」与「实际送出」分开表达：read=false 的行带的是**准备阶段**的真实原因 /
    # 已抽到的帧时间点（materials 的 notes 已在 reason 里），绝不把「准备了」写成「送达了」。
    reason = _text(entry.get("reason"))
    if reason:
        fact["reason"] = reason
    try:
        size = int(entry.get("bytes") or 0)
    except (TypeError, ValueError):
        size = 0
    if size > 0:
        fact["bytes"] = size
    frames = _frames_of(entry.get("frames"))
    if frames:
        fact["frames"] = frames
    frame_range = _range_of(entry.get("range"))
    if frame_range:
        fact["range"] = frame_range
    engine = _engine_of(entry.get("engine"))
    if engine:
        fact["engine"] = engine
    transcript = _text(entry.get("transcript"))
    if transcript:
        fact["transcript"] = transcript
    fact["at"] = models.now_iso()
    return fact


def facts_from_entries(entries: Iterable[Any] | None) -> list[dict[str, Any]]:
    """本轮材料 entries → 媒体事实行（保持原顺序，逐条独立，不合并同名附件）。"""
    out: list[dict[str, Any]] = []
    for entry in entries or []:
        fact = _fact_from_entry(entry)
        if fact is not None:
            out.append(fact)
    return out


def _normalize_rows(value: Any) -> list[dict[str, Any]]:
    """读侧的兜底归一：历史里可能有旧格式 / 半条行，形状不对就整条丢掉。"""
    rows = value if isinstance(value, list) else []
    out: list[dict[str, Any]] = []
    for item in rows:
        if not isinstance(item, Mapping):
            continue
        source = _text(item.get("source"))
        if not source:
            continue
        fact: dict[str, Any] = {
            "id": _text(item.get("id")),
            "label": _text(item.get("label")),
            "source": source,
            "read": bool(item.get("read")),
        }
        for key in ("reason", "transcript"):
            text = _text(item.get(key))
            if text:
                fact[key] = text
        try:
            size = int(item.get("bytes") or 0)
        except (TypeError, ValueError):
            size = 0
        if size > 0:
            fact["bytes"] = size
        frames = _frames_of(item.get("frames"))
        if frames:
            fact["frames"] = frames
        frame_range = _range_of(item.get("range"))
        if frame_range:
            fact["range"] = frame_range
        engine = _engine_of(item.get("engine"))
        if engine:
            fact["engine"] = engine
        stamp = _text(item.get("at"))
        if stamp:
            fact["at"] = stamp
        out.append(fact)
    return out


def _raw_facts_from_text(raw: Any) -> list[dict[str, Any]]:
    """messages.raw（JSON 文本或已解析 dict）→ 媒体事实行。"""
    data: Any = raw
    if isinstance(raw, (str, bytes)):
        try:
            data = json.loads(raw or "{}")
        except (TypeError, ValueError):
            return []
    if not isinstance(data, Mapping):
        return []
    return _normalize_rows(data.get(RAW_KEY))


def save_message_media_facts(
    conn: sqlite3.Connection, *, message_id: str, facts: Iterable[Any] | None
) -> list[dict[str, Any]]:
    """把媒体事实写进**这条消息**的 raw；返回真正落库的行（没写成就空列表）。

    只覆盖 `raw["media_facts"]` 这一个键：消息 raw 里其它程序事实
    （intent_execution / question_resume …）一个字都不动。
    """
    mid = _text(message_id)
    rows = _normalize_rows(list(facts or []))
    if not mid or not rows:
        return []
    row = conn.execute("SELECT raw FROM messages WHERE id = ?", (mid,)).fetchone()
    if row is None:
        return []
    try:
        raw = json.loads(row["raw"] or "{}")
    except (TypeError, ValueError):
        raw = {}
    if not isinstance(raw, dict):
        raw = {}
    raw[RAW_KEY] = rows
    from agent.storage.db import transaction

    with transaction(conn):
        conn.execute(
            "UPDATE messages SET raw = ? WHERE id = ?",
            (json.dumps(raw, ensure_ascii=False), mid),
        )
    return rows


def load_message_media_facts(
    conn: sqlite3.Connection, message_ids: Iterable[Any] | None
) -> dict[str, list[dict[str, Any]]]:
    """一批消息 id → {message_id: 媒体事实}；没有事实的消息不出现在结果里。

    一次批量查询（历史页绝不 N+1）：只取 id / raw 两列。
    """
    ids: list[str] = []
    seen: set[str] = set()
    for item in message_ids or []:
        mid = _text(item)
        if mid and mid not in seen:
            seen.add(mid)
            ids.append(mid)
    if not ids:
        return {}
    placeholders = ",".join("?" for _ in ids)
    rows = conn.execute(
        f"SELECT id, raw FROM messages WHERE id IN ({placeholders})", ids
    ).fetchall()
    out: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        facts = _raw_facts_from_text(row["raw"])
        if facts:
            out[str(row["id"])] = facts
    return out


def decorate_messages(
    conn: sqlite3.Connection, messages: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """历史页装饰：给有媒体事实的消息加 `media_facts`（形状与事件逐字段相同）。"""
    if not messages:
        return messages
    by_message = load_message_media_facts(
        conn, [str(item.get("id") or "") for item in messages]
    )
    if not by_message:
        return messages
    out: list[dict[str, Any]] = []
    for message in messages:
        facts = by_message.get(str(message.get("id") or ""))
        if not facts:
            out.append(message)
            continue
        updated = dict(message)
        updated["media_facts"] = facts
        out.append(updated)
    return out


async def record_for_turn(
    conn: sqlite3.Connection,
    *,
    message_id: str,
    turn_id: str = "",
    topic_id: str = "",
    entries: Iterable[Any] | None,
) -> list[dict[str, Any]]:
    """本轮媒体事实的唯一入口：**先写进历史，再发实时事件**（同一份 facts）。

    顺序是刻意的：历史写成功才发事件 —— 否则界面会先出现一条刷新后立刻消失的事实，
    那比不显示更糟。发布失败只告警（事件是旁路，历史已经是权威）。
    """
    facts = facts_from_entries(entries)
    if not facts:
        return []
    saved = save_message_media_facts(conn, message_id=message_id, facts=facts)
    if not saved:
        logger.warning("media facts not persisted (message missing?): %s", _text(message_id))
        return []
    await message_facts.publish_message_facts_changed(
        conn,
        message_id=_text(message_id),
        topic_id=_text(topic_id),
        turn_id=_text(turn_id),
        media_facts=saved,
    )
    return saved
