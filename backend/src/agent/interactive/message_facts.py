"""消息事实的实时同步（QIO 0.38：引用实时更新 + 媒体读取回执）。

为什么是**一个**事件而不是两个：卡片引用与媒体读取回执都是「某条已经存在的消息上
多了一条**真实发生**的事实」，它们在历史页里的形状（message.cardRefs /
message.media_facts）才是唯一权威。前端因此只有一条合并路径
（`stores/session.ts::applyMessageFacts`）：两处各发一个事件，只会让去重、
补读、重连重放各写一遍，而这三件事恰恰是最容易分叉的地方。

契约（本模块是唯一实现，任何新的事实来源都必须走这里）：

* 事件类型固定 `MESSAGE_FACTS_CHANGED`，并归类为总线关键事件；
* 载荷 `{message_id, topic_id, turn_id, reason, card_refs?, media_facts?}`：
  - `message_id` / `turn_id` 用于在客户端定位那条消息 —— 乐观发送的消息只有
    `turn_id` 相同（本地 id 与库 id 不同），所以两个都给；
  - `card_refs` 与 GET 历史页的 `message.cardRefs` **逐字段同形**：就是
    `card_references.message_ref_summaries` 的投影，客户端不需要第二套解析；
  - `media_facts` 与历史页的 `message.media_facts` 同形
    （`interactive/materials._media_entry` 的形状）；
* 只带事实，不带文件本体、存储路径或密钥；总线出口仍会过 redact；
* 没有宿主应用 / 没有 SSE 总线（裸连接单测）时静默返回 False，绝不影响主流程；
* 通知失败只告警：事件是旁路，事实是否写入由调用方自己的事务结果决定。
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Iterable, Mapping
from typing import Any

logger = logging.getLogger(__name__)


def _rows(value: Iterable[Any] | None) -> list[dict[str, Any]]:
    """只保留字典行；形状不对的整条丢掉，绝不把半条事实投出去。"""

    if not value:
        return []
    out: list[dict[str, Any]] = []
    for item in value:
        if isinstance(item, Mapping):
            out.append(dict(item))
    return out


async def publish_message_facts_changed(
    conn: sqlite3.Connection,
    *,
    message_id: str,
    topic_id: str = "",
    turn_id: str = "",
    card_refs: Iterable[Any] | None = None,
    media_facts: Iterable[Any] | None = None,
) -> bool:
    """发布 `EventType.MESSAGE_FACTS_CHANGED`；返回是否真的投递到总线。

    只发**这次真的变了**的那一类事实（card_refs / media_facts 各自可选）；
    两类都没有就等于没有新闻，直接返回 False，不制造空事件。
    """

    mid = str(message_id or "").strip()
    if not mid:
        return False
    refs = _rows(card_refs)
    facts = _rows(media_facts)
    if not refs and not facts:
        return False
    payload: dict[str, Any] = {
        "message_id": mid,
        "topic_id": str(topic_id or ""),
        "turn_id": str(turn_id or ""),
        "reason": "changed",
    }
    if refs:
        payload["card_refs"] = refs
    if facts:
        payload["media_facts"] = facts
    try:
        from agent.api.events import EventType, make_event
        from agent.interactive import submission as submission_module

        owner = submission_module.background_owner_for(conn)
        bus = getattr(owner, "bus", None) if owner is not None else None
        if bus is None or not hasattr(bus, "publish"):
            return False
        await bus.publish(make_event(EventType.MESSAGE_FACTS_CHANGED, payload))
        return True
    except Exception:  # noqa: BLE001 - 通知是旁路，失败不影响主流程
        logger.warning("publish_message_facts_changed failed", exc_info=True)
        return False
