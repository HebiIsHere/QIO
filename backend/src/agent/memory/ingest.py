"""Memory writer: append-only transcript ingestion.

Discipline: the main model is the only writer of summaries; this module
only records what happened (append-only) and triggers chunk closing when
the fragment thresholds are hit. The summarizer callback is injected so
callers control the (async) model call.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Callable

from agent.memory.fragment import Fragment, FragmentManager, new_id


class BindingMismatch(ValueError):
    """写入的归属与轮次绑定的归属不一致。

    出现它说明调用方想写的 Fragment 不是这一轮绑定的那一个 —— 这种时候
    绝不能「就近写进当前开放片段」：那正是把已完成轮次的消息搬走的做法。
    """


class MemoryWriter:
    def __init__(
        self,
        conn: sqlite3.Connection,
        fragments: FragmentManager,
        bindings: object | None = None,
    ) -> None:
        self.conn = conn
        self.fragments = fragments
        # 轮次绑定服务（agent.services.binding.TurnBindingService）。
        # 用对象注入而不是直接 import：memory/ 不反过来依赖 services/。
        self.bindings = bindings

    def _resolve_fragment(
        self,
        *,
        topic_id: str,
        fragment_id: str | None,
        turn_id: str | None,
        cross_topic_fragment: bool = False,
    ) -> Fragment:
        """确定这条消息该写进哪个 Fragment。

        优先级：轮次绑定 > 调用方显式传入 > 该话题当前开放片段。
        （没有轮次绑定的写入是系统通知一类，沿用旧行为。）
        """
        binding = None
        if turn_id and self.bindings is not None:
            binding = self.bindings.binding_for(turn_id)
        # Phase 3C: an archived answer of the SAME turn, delivered before an approved
        # topic switch established a linked continuation.  Its topic/fragment were
        # recorded for that logical answer; the live turn binding now points at the
        # target topic, so the binding topic check is explicitly bypassed here while
        # the explicit fragment must still belong to topic_id (no cloning / moving).
        if binding is not None and cross_topic_fragment and binding.topic_id != topic_id:
            binding = None
        if binding is not None:
            if binding.topic_id != topic_id:
                raise BindingMismatch(
                    f"turn {turn_id} 绑定在话题 {binding.topic_id}，不能写入 {topic_id}"
                )
            if fragment_id is not None and binding.fragment_id not in (None, fragment_id):
                raise BindingMismatch(
                    f"turn {turn_id} 绑定片段 {binding.fragment_id}，与传入的 {fragment_id} 不一致"
                )
            fragment_id = binding.fragment_id if binding.fragment_id else fragment_id

        if fragment_id is None:
            return self.fragments.get_or_create_open(topic_id)

        fragment = self.fragments.get(fragment_id)
        if fragment is None:
            raise BindingMismatch(f"片段不存在：{fragment_id}")
        if fragment.topic_id != topic_id:
            raise BindingMismatch(f"片段 {fragment_id} 不属于话题 {topic_id}")
        if fragment.closed_at is not None:
            raise BindingMismatch(
                f"片段 {fragment_id} 已封存，不能继续追加内容（这一轮绑定的是它）"
            )
        return fragment

    def append_message(
        self,
        *,
        topic_id: str,
        role: str,
        content: str,
        content_type: str = "text",
        model: str | None = None,
        raw: dict | None = None,
        fragment_id: str | None = None,
        turn_id: str | None = None,
        answer_key: str | None = None,
        cross_topic_fragment: bool = False,
    ) -> tuple[str, Fragment | None]:
        """Append one message; returns (message_id, closed_fragment).

        closed_fragment is non-None when this append crossed the chunk
        threshold and the fragment was closed. Closing itself does not
        summarize — the caller invokes the summarizer via
        close_open_fragment().

        answer_key（R17-D，可选）：统一逻辑答案身份（messages.answer_key 部分唯一索引）。
        普通正式回答与恢复回答共用同一身份；旧的系统通知 / 用户消息 / 工具消息不传
        （保持 NULL，不参与唯一约束）。
        """
        fragment = self._resolve_fragment(
            topic_id=topic_id,
            fragment_id=fragment_id,
            turn_id=turn_id,
            cross_topic_fragment=cross_topic_fragment,
        )
        message_id = new_id("msg")
        now = self._now()
        self.conn.execute(
            "INSERT INTO messages (id, fragment_id, role, content, content_type, "
            "model, raw, created_at, storage_tier, turn_id, answer_key) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'hot', ?, ?)",
            (
                message_id,
                fragment.id,
                role,
                content,
                content_type,
                model,
                json.dumps(raw or {}, ensure_ascii=False),
                now,
                turn_id,
                answer_key,
            ),
        )
        if fragment.start_message_id is None:
            self.conn.execute(
                "UPDATE fragments SET start_message_id = ? WHERE id = ?",
                (message_id, fragment.id),
            )
        self.conn.execute(
            "UPDATE fragments SET end_message_id = ? WHERE id = ?",
            (message_id, fragment.id),
        )
        closed: Fragment | None = None
        if self.fragments.should_close(fragment):
            closed = self.fragments.get(fragment.id)
        return message_id, closed

    def move_message(self, message_id: str, *, to_fragment_id: str) -> str | None:
        """把一条已写入的消息搬到另一个片段（本轮工具导航改向时用）。

        返回它原来所在的片段 id。两个片段的 `start/end_message_id` 都按实际
        消息重算：只改 `messages.fragment_id` 会让目标片段的 `[start, end]`
        漏掉这条被搬进来的消息（旧实现就漏了这一步）。
        """
        row = self.conn.execute(
            "SELECT fragment_id FROM messages WHERE id = ?", (message_id,)
        ).fetchone()
        if row is None:
            raise BindingMismatch(f"消息不存在：{message_id}")
        target = self.fragments.get(to_fragment_id)
        if target is None:
            raise BindingMismatch(f"片段不存在：{to_fragment_id}")
        if target.closed_at is not None:
            raise BindingMismatch(f"片段 {to_fragment_id} 已封存，不能接收消息")
        source_id = row["fragment_id"]
        if source_id == to_fragment_id:
            return source_id
        self.conn.execute(
            "UPDATE messages SET fragment_id = ? WHERE id = ?",
            (to_fragment_id, message_id),
        )
        self._recompute_bounds(source_id)
        self._recompute_bounds(to_fragment_id)
        return source_id

    def _recompute_bounds(self, fragment_id: str | None) -> None:
        """按实际消息重算片段边界（空片段两个字段都清空）。"""
        if not fragment_id:
            return
        rows = self.conn.execute(
            "SELECT id FROM messages WHERE fragment_id = ? ORDER BY created_at, id",
            (fragment_id,),
        ).fetchall()
        self.conn.execute(
            "UPDATE fragments SET start_message_id = ?, end_message_id = ? WHERE id = ?",
            (
                rows[0]["id"] if rows else None,
                rows[-1]["id"] if rows else None,
                fragment_id,
            ),
        )

    def close_open_fragment(
        self,
        topic_id: str,
        summarizer: Callable[[Fragment, list[sqlite3.Row]], str | None],
        *,
        summary_model: str | None = None,
    ) -> Fragment | None:
        """Close the open fragment for a topic using the injected summarizer.

        summarizer returns the summary text, or None on failure (degraded:
        the fragment is closed with an empty summary; the index falls back
        to direct citation of the raw text).
        """
        fragment = self.fragments.get_or_create_open(topic_id)
        if fragment.start_message_id is None:
            return None  # nothing to summarize
        messages = self.fragments.messages(fragment.id)
        summary = summarizer(fragment, messages)
        if summary:
            self.fragments.close(fragment.id, summary, summary_model=summary_model)
        else:
            self.fragments.close(fragment.id, "", summary_model=None, summary_version=0)
        return self.fragments.get(fragment.id)

    def _now(self) -> str:
        from datetime import datetime, timezone

        return datetime.now(timezone.utc).isoformat()
