# -*- coding: utf-8 -*-
"""B：退出时的记忆完整性、派生任务取消与恢复。

只使用临时 SQLite 与 fake adapter：不调真实模型、不读用户数据。
覆盖：
* 批量认领中途取消：当前 + 后续尚未执行的已认领任务全部按「所有权 + 代次」释放，
  已完成的前序任务不回滚、不重复、不增加失败次数；
* 取消发生在模型请求中：CancelledError 原样传播、不算失败；release 自身失败不吞取消；
* 旧代次迟到结果不写摘要 / 索引 / 知识 / 实体卡 / 来源边，也不重复登记下游；
* 真实临时 SQLite 退出后重新打开：释放的任务经 claim_due/恢复路径继续执行，
  已完成任务不重复，摘要 / 知识 / 实体 / 来源关联完整保留，跨实例隔离；
* RecoveryInbox 对死实例 running 任务可重排，活的与 pending/已完成的不动；
* derived_work 与 understanding 的 shutdown_policy='cancel' 及取消后恢复路径。
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import sqlite3
from pathlib import Path

import pytest

from agent.adapters.base import ChatMessage, Completion
from agent.api.bus import EventBus
from agent.config import Settings
from agent.credentials.store import MemoryKeyring
from agent.services import derived_tasks as dt
from agent.services.app import AppContext
from agent.storage.db import connect
from agent.storage.migrate import apply_migrations


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------


class _Registry:
    """最小存活判定替身：只回答「这个实例现在算不算活着」。"""

    def __init__(self, **alive: bool | None) -> None:
        self._alive = alive

    def owner_alive(self, instance_id: str) -> bool | None:
        return self._alive.get(instance_id)


@pytest.fixture(autouse=True)
def _reset_derived_binding():
    try:
        yield
    finally:
        dt.reset_clock()
        dt.bind_instance(None, None)


def _open_app(tmp_path: Path, name: str = "exit_b") -> AppContext:
    conn = connect(tmp_path / f"{name}.db")
    apply_migrations(conn)
    ctx = AppContext(Settings(data_dir=tmp_path / name), conn, EventBus())
    ctx.credentials._kr = MemoryKeyring()
    return ctx


def _reopen_app(tmp_path: Path, name: str = "exit_b") -> AppContext:
    """真实重新打开同一个 SQLite 文件（模拟退出后启动）。"""
    conn = connect(tmp_path / f"{name}.db")
    ctx = AppContext(Settings(data_dir=tmp_path / name), conn, EventBus())
    ctx.credentials._kr = MemoryKeyring()
    return ctx


def _seal(ctx: AppContext, topic_name: str, text: str):
    topic = ctx.topics.nodes.create_topic(topic_name).id
    ctx.memory.append_message(topic_id=topic, role="user", content=text)
    ctx.memory.append_message(topic_id=topic, role="assistant", content="记下了")
    sealed = ctx.memory_lifecycle.seal_fragment(topic, reason="capacity")
    assert sealed is not None
    return sealed


def _summary_payload(title: str, summary: str, entities: list[str] | None = None) -> str:
    return json.dumps(
        {
            "title": title,
            "summary": summary,
            "entities": list(entities or []),
            "keywords": [],
        },
        ensure_ascii=False,
    )


class _Adapter:
    """按提示词分派的 fake provider：摘要 / 实体卡 / 知识抽取各给一份脚本化输出。"""

    mode = "native"
    model = "fake-exit-b"

    def __init__(self, *, summary=None, entities=None, knowledge=None, on_call=None) -> None:
        self.summary = (
            _summary_payload("标题", "摘要正文") if summary is None else summary
        )
        self.entities = {"entities": []} if entities is None else entities
        self.knowledge = {"candidates": []} if knowledge is None else knowledge
        self.on_call = on_call
        self.calls = {"summary": 0, "entities": 0, "knowledge": 0}
        self.order: list[str] = []

    async def complete(self, messages, tools, **kwargs) -> Completion:
        from agent.prompts import PROMPTS

        first = messages[0]
        prompt = first["content"] if isinstance(first, dict) else first.content
        if PROMPTS["CLOSED_SUMMARY_SYSTEM"] in prompt:
            key, payload = "summary", self.summary
        elif PROMPTS["KNOWLEDGE_EXTRACTION_SYSTEM"][:20] in prompt:
            key, payload = "knowledge", self.knowledge
        elif PROMPTS["ENTITY_EXTRACTION_SYSTEM"][:20] in prompt:
            key, payload = "entities", self.entities
        else:
            raise AssertionError(f"未知提示词：{prompt[:40]!r}")
        self.calls[key] += 1
        self.order.append(key)
        if self.on_call is not None:
            await self.on_call(key, self.calls[key])
        content = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
        return Completion(message=ChatMessage(role="assistant", content=content))


def _summary_rows(conn: sqlite3.Connection) -> list[dict]:
    return [
        dict(row)
        for row in conn.execute(
            "SELECT * FROM derived_tasks WHERE kind = ? ORDER BY rowid", (dt.KIND_SUMMARY,)
        ).fetchall()
    ]


def _all_tasks(conn: sqlite3.Connection) -> dict[str, dict]:
    return {
        str(row["kind"]): dict(row)
        for row in conn.execute("SELECT * FROM derived_tasks ORDER BY rowid").fetchall()
    }


def _summary_text(conn: sqlite3.Connection, fragment_id: str) -> str:
    row = conn.execute(
        "SELECT summary FROM fragments WHERE id = ?", (fragment_id,)
    ).fetchone()
    return str(row["summary"] or "") if row is not None else ""


# ---------------------------------------------------------------------------
# 1) 批量认领中途取消：当前 + 后续已认领任务全部释放
# ---------------------------------------------------------------------------


async def test_cancel_mid_batch_releases_current_and_remaining_claims(tmp_path: Path):
    ctx = _open_app(tmp_path)
    fragments = [_seal(ctx, f"主题{i}", f"材料{i}") for i in range(3)]
    entered_second = asyncio.Event()
    never = asyncio.Event()

    async def on_call(kind: str, n: int) -> None:
        if kind == "summary" and n == 2:
            entered_second.set()
            await never.wait()

    adapter = _Adapter(on_call=on_call)
    drain = asyncio.create_task(ctx.memory_lifecycle.drain_derived_tasks(adapter, limit=3))
    await asyncio.wait_for(entered_second.wait(), timeout=5)
    assert dt.running_count(ctx.conn) == 2, "三条已认领：第一条已完成，后两条仍在 running"

    drain.cancel()
    with pytest.raises(asyncio.CancelledError):
        await drain

    summaries = _summary_rows(ctx.conn)
    assert [t["state"] for t in summaries] == [
        dt.STATE_COMPLETED,
        dt.STATE_PENDING,
        dt.STATE_PENDING,
    ], "取消只释放当前一条会让后续已认领任务永久卡在 running"
    assert [t["attempts"] for t in summaries] == [0, 0, 0], "取消不是失败，不增加 attempts"
    assert [t["claim_generation"] for t in summaries] == [1, 1, 1]
    assert dt.running_count(ctx.conn) == 0
    assert dt.owned_task_ids(ctx.conn, ctx.instance_id) == []
    assert adapter.calls == {"summary": 2, "entities": 0, "knowledge": 0}
    assert _summary_text(ctx.conn, fragments[0].id) == "摘要正文"
    assert _summary_text(ctx.conn, fragments[1].id) == ""
    assert _summary_text(ctx.conn, fragments[2].id) == ""

    # 下一轮把释放的任务做完：前序已完成的不重复、任务不丢、最终全部完成
    recovery = _Adapter()
    done = await ctx.memory_lifecycle.drain_derived_tasks(recovery, limit=5)
    assert recovery.calls["summary"] == 2, "已完成的摘要不重复调用模型"
    assert done >= 3
    assert [t["state"] for t in _summary_rows(ctx.conn)] == [
        dt.STATE_COMPLETED,
        dt.STATE_COMPLETED,
        dt.STATE_COMPLETED,
    ]
    assert [t["attempts"] for t in _summary_rows(ctx.conn)] == [0, 0, 0]
    assert dt.running_count(ctx.conn) == 0
    assert {
        _summary_text(ctx.conn, f.id) for f in fragments
    } == {"摘要正文"}


async def test_cancel_release_failure_does_not_swallow_cancel(tmp_path: Path, monkeypatch):
    ctx = _open_app(tmp_path)
    fragments = [_seal(ctx, f"主题{i}", f"材料{i}") for i in range(3)]
    entered_second = asyncio.Event()
    never = asyncio.Event()

    async def on_call(kind: str, n: int) -> None:
        if kind == "summary" and n == 2:
            entered_second.set()
            await never.wait()

    adapter = _Adapter(on_call=on_call)
    real_release = dt.release
    attempts: list[str] = []

    def flaky_release(conn, task_id, **kwargs):
        attempts.append(str(task_id))
        if len(attempts) == 1:
            raise sqlite3.OperationalError("模拟释放失败")
        return real_release(conn, task_id, **kwargs)

    monkeypatch.setattr(dt, "release", flaky_release)
    drain = asyncio.create_task(ctx.memory_lifecycle.drain_derived_tasks(adapter, limit=3))
    await asyncio.wait_for(entered_second.wait(), timeout=5)
    drain.cancel()
    with pytest.raises(asyncio.CancelledError):
        await drain

    summaries = _summary_rows(ctx.conn)
    assert len(attempts) == 2, "当前与后续已认领任务都要尝试释放"
    assert [t["state"] for t in summaries] == [
        dt.STATE_COMPLETED,
        dt.STATE_RUNNING,
        dt.STATE_PENDING,
    ]
    assert [t["attempts"] for t in summaries] == [0, 0, 0]

    # 模拟进程退出后重启：旧实例确认已退出，release 失败留下的 running 经恢复路径回到队列
    old_instance = ctx.instance_id
    ctx.conn.close()
    reopened = _reopen_app(tmp_path)
    dt.bind_instance("inst_restart", _Registry(**{old_instance: False}))
    done = await reopened.memory_lifecycle.drain_derived_tasks(_Adapter(), limit=5)
    assert done >= 3
    summaries = _summary_rows(reopened.conn)
    assert [t["state"] for t in summaries] == [
        dt.STATE_COMPLETED,
        dt.STATE_COMPLETED,
        dt.STATE_COMPLETED,
    ]
    assert [t["attempts"] for t in summaries] == [0, 0, 0]
    assert all(t["claim_generation"] == 2 for t in summaries[1:])
    assert {_summary_text(reopened.conn, f.id) for f in fragments} == {"摘要正文"}


# ---------------------------------------------------------------------------
# 2) 旧代次迟到：不写记忆、不重复登记下游、不谎报完成
# ---------------------------------------------------------------------------


_ENTITY_PAYLOAD = {
    "entities": [
        {
            "name": "我家的大鹅",
            "aliases": [],
            "kind": "动物",
            "summary": "用户养的鹅",
            "attributes": [{"key": "状态", "value": "生病"}],
            "relations": [],
        }
    ]
}

_KNOWLEDGE_PAYLOAD = {
    "candidates": [
        {"content": "事实一", "category": "general_fact", "attach": "topic"},
        {"content": "事实二", "category": "general_fact", "attach": "topic"},
    ]
}


def _count(conn: sqlite3.Connection, table: str) -> int:
    return int(conn.execute(f"SELECT COUNT(*) c FROM {table}").fetchone()["c"])


def _fragment_meta(conn: sqlite3.Connection, fragment_id: str) -> dict:
    row = conn.execute(
        "SELECT meta FROM fragments WHERE id = ?", (fragment_id,)
    ).fetchone()
    return json.loads(row["meta"] or "{}") if row is not None else {}


def _knowledge_for(conn: sqlite3.Connection, fragment_id: str) -> list[str]:
    found: list[str] = []
    for row in conn.execute("SELECT content, provenance FROM knowledge").fetchall():
        try:
            provenance = json.loads(row["provenance"] or "{}")
        except (TypeError, ValueError):
            provenance = {}
        if isinstance(provenance, dict) and provenance.get("fragment_id") == fragment_id:
            found.append(str(row["content"]))
    return sorted(found)


def _mention_edges(conn: sqlite3.Connection, topic_id: str) -> list[str]:
    rows = conn.execute(
        "SELECT n.name AS name FROM edges e JOIN nodes n ON n.id = e.dst "
        "WHERE e.src = ? AND e.type = 'mention' ORDER BY n.name",
        (topic_id,),
    ).fetchall()
    return [str(row["name"]) for row in rows]


def _entity_payload(*names: str) -> dict:
    return {
        "entities": [
            {
                "name": name,
                "aliases": [],
                "kind": "对象",
                "summary": "自动提炼",
                "attributes": [],
                "relations": [],
            }
            for name in names
        ]
    }


def _knowledge_payload(*contents: str) -> dict:
    return {
        "candidates": [
            {"content": text, "category": "general_fact", "attach": "topic"}
            for text in contents
        ]
    }


async def test_stale_generation_late_results_cannot_write_or_duplicate(tmp_path: Path):
    ctx = _open_app(tmp_path)
    frag = _seal(ctx, "主题", "材料")
    version = int(frag.content_version)
    # 让实体成为已存在节点，才能确定性观察新代的 mention 来源边。
    ctx.topics.nodes.create_entity("我家的大鹅")

    dt.bind_instance("inst_old", _Registry(inst_old=True))
    old_summary = dt.claim_due(ctx.conn, kinds=(dt.KIND_SUMMARY,))[0]
    assert old_summary.claim_generation == 1
    # 取消/关闭释放：旧代结果尚未回来，任务回到 pending，随后被新代认领。
    assert dt.release(ctx.conn, old_summary.id, expected_generation=1) is True
    dt.bind_instance("inst_new", _Registry(inst_old=False))
    new_summary = dt.claim_due(ctx.conn, kinds=(dt.KIND_SUMMARY,))[0]
    assert new_summary.claim_generation == 2

    # 旧代迟到失败：不得登记实体任务、不得写摘要 / 索引 / 知识 / 卡片、不改 attempts。
    stale_fail = _Adapter(summary="这不是 JSON 对象")
    assert await ctx.memory_lifecycle.run_summary_task(old_summary, stale_fail) is False
    assert dt.task_for(ctx.conn, dt.KIND_ENTITIES, frag.id, version) is None
    assert dt.task_for(ctx.conn, dt.KIND_KNOWLEDGE, frag.id, version) is None
    assert dt.task_for(ctx.conn, dt.KIND_SUMMARY, frag.id, version).state == dt.STATE_RUNNING
    assert dt.task_for(ctx.conn, dt.KIND_SUMMARY, frag.id, version).attempts == 0
    assert _summary_text(ctx.conn, frag.id) == ""
    assert _count(ctx.conn, "memory_index") == 0
    assert _count(ctx.conn, "knowledge") == 0
    assert _count(ctx.conn, "entity_cards") == 0
    assert _mention_edges(ctx.conn, frag.topic_id) == []

    good = _Adapter(
        summary=_summary_payload("新标题", "新摘要", ["我家的大鹅"]),
        entities=_ENTITY_PAYLOAD,
        knowledge=_KNOWLEDGE_PAYLOAD,
    )
    assert await ctx.memory_lifecycle.run_summary_task(new_summary, good) is True
    assert _summary_text(ctx.conn, frag.id) == "新摘要"
    assert dt.task_for(ctx.conn, dt.KIND_SUMMARY, frag.id, version).state == dt.STATE_COMPLETED

    # 知识 / 实体任务：旧代认领后再释放，新代认领；旧代迟到不得写知识或卡片。
    dt.bind_instance("inst_old", _Registry(inst_old=True))
    old_claims = {
        t.kind: t
        for t in dt.claim_due(
            ctx.conn, limit=5, kinds=(dt.KIND_KNOWLEDGE, dt.KIND_ENTITIES)
        )
    }
    assert set(old_claims) == {dt.KIND_KNOWLEDGE, dt.KIND_ENTITIES}
    for task in old_claims.values():
        assert task.claim_generation == 1
        assert dt.release(ctx.conn, task.id, expected_generation=1) is True
    dt.bind_instance("inst_new", _Registry(inst_old=False))
    new_claims = {
        t.kind: t
        for t in dt.claim_due(
            ctx.conn, limit=5, kinds=(dt.KIND_KNOWLEDGE, dt.KIND_ENTITIES)
        )
    }
    assert {k: t.claim_generation for k, t in new_claims.items()} == {
        dt.KIND_KNOWLEDGE: 2,
        dt.KIND_ENTITIES: 2,
    }

    assert await ctx.memory_lifecycle.run_knowledge_task(
        old_claims[dt.KIND_KNOWLEDGE], good
    ) is False
    assert await ctx.memory_lifecycle.run_entities_task(
        old_claims[dt.KIND_ENTITIES], good
    ) is False
    assert _count(ctx.conn, "knowledge") == 0, "旧代不得写知识"
    assert _count(ctx.conn, "entity_cards") == 0, "旧代不得写实体卡"
    assert "entities_extracted_version" not in _fragment_meta(ctx.conn, frag.id)
    for kind in (dt.KIND_KNOWLEDGE, dt.KIND_ENTITIES):
        row = dt.task_for(ctx.conn, kind, frag.id, version)
        assert row is not None
        assert row.state == dt.STATE_RUNNING and row.claim_generation == 2
        assert row.attempts == 0, "旧代迟到不改新代任务状态"

    # 新代完成：知识、实体卡、来源边、幂等标记各写入一次。
    assert await ctx.memory_lifecycle.run_knowledge_task(
        new_claims[dt.KIND_KNOWLEDGE], good
    ) is True
    assert await ctx.memory_lifecycle.run_entities_task(
        new_claims[dt.KIND_ENTITIES], good
    ) is True
    assert _knowledge_for(ctx.conn, frag.id) == ["事实一", "事实二"]
    cards = [
        str(r["name"])
        for r in ctx.conn.execute("SELECT name FROM entity_cards").fetchall()
    ]
    assert cards == ["我家的大鹅"]
    assert _mention_edges(ctx.conn, frag.topic_id) == ["我家的大鹅"]
    assert int(_fragment_meta(ctx.conn, frag.id)["entities_extracted_version"]) == version
    assert {
        row["kind"]: row["state"]
        for row in ctx.conn.execute("SELECT kind, state FROM derived_tasks").fetchall()
    } == {"summary": "completed", "knowledge": "completed", "entities": "completed"}

    # 新代已完成之后旧代才回来：不得覆盖摘要、不得重复写知识/卡片、不得新建任务。
    before = {
        "summary": _summary_text(ctx.conn, frag.id),
        "index": _count(ctx.conn, "memory_index"),
        "knowledge": _count(ctx.conn, "knowledge"),
        "cards": _count(ctx.conn, "entity_cards"),
        "tasks": _count(ctx.conn, "derived_tasks"),
        "edges": _count(ctx.conn, "edges"),
    }
    assert await ctx.memory_lifecycle.run_summary_task(old_summary, good) is False
    assert await ctx.memory_lifecycle.run_entities_task(
        old_claims[dt.KIND_ENTITIES], good
    ) is False
    assert await ctx.memory_lifecycle.run_knowledge_task(
        old_claims[dt.KIND_KNOWLEDGE], good
    ) is False
    assert {
        "summary": _summary_text(ctx.conn, frag.id),
        "index": _count(ctx.conn, "memory_index"),
        "knowledge": _count(ctx.conn, "knowledge"),
        "cards": _count(ctx.conn, "entity_cards"),
        "tasks": _count(ctx.conn, "derived_tasks"),
        "edges": _count(ctx.conn, "edges"),
    } == before

    # 再 drain 一轮：没有可认领任务，不重复调用模型、不重复写库。
    calls_before = dict(good.calls)
    assert await ctx.memory_lifecycle.drain_derived_tasks(good, limit=5) == 0
    assert good.calls == calls_before
    assert _count(ctx.conn, "knowledge") == before["knowledge"]
    assert _count(ctx.conn, "entity_cards") == before["cards"]


# ---------------------------------------------------------------------------
# 3) 真实临时 SQLite 退出后重新打开：释放的任务恢复、已完成不重复、数据完整
# ---------------------------------------------------------------------------


async def test_reopen_sqlite_after_exit_resumes_and_preserves_memory(tmp_path: Path):
    ctx = _open_app(tmp_path)
    app1_id = ctx.instance_id

    # 已完成片段：退出前整条链已完成，数据作为「不可重复、不可丢失」的基线。
    done_frag = _seal(ctx, "已完成主题", "已完成材料")
    ctx.topics.nodes.create_entity("已完成实体")
    done_adapter = _Adapter(
        summary=_summary_payload("已完成标题", "已完成摘要", ["已完成实体"]),
        entities=_entity_payload("已完成实体"),
        knowledge=_knowledge_payload("已完成事实一", "已完成事实二"),
    )
    assert await ctx.memory_lifecycle.drain_derived_tasks(done_adapter, limit=5) >= 3

    # 另一活实例正在跑的任务：退出 / 重启都不得被抢、不得被改状态。
    live_frag = _seal(ctx, "活实例主题", "另一实例材料")
    live_claim = dt.claim_due(
        ctx.conn,
        kinds=(dt.KIND_SUMMARY,),
        instance_id="inst_live",
        registry=_Registry(inst_live=True),
    )
    assert [t.fragment_id for t in live_claim] == [live_frag.id]
    now = dt._iso(dt._now())
    ctx.conn.execute(
        "INSERT OR REPLACE INTO instances "
        "(instance_id, pid, host, started_at, last_heartbeat, exited_at) "
        "VALUES (?, ?, ?, ?, ?, NULL)",
        ("inst_live", os.getpid(), socket.gethostname(), now, now),
    )

    # 待恢复片段：退出时正卡在模型请求里，取消后按代次释放回队列。
    pending_frag = _seal(ctx, "待恢复主题", "待恢复材料")
    ctx.topics.nodes.create_entity("待恢复实体")
    entered = asyncio.Event()
    never = asyncio.Event()

    async def on_call(kind: str, n: int) -> None:
        if kind == "summary" and n == 1:
            entered.set()
            await never.wait()

    gate = _Adapter(on_call=on_call)
    drain = asyncio.create_task(ctx.memory_lifecycle.drain_derived_tasks(gate, limit=5))
    await asyncio.wait_for(entered.wait(), timeout=5)
    drain.cancel()
    with pytest.raises(asyncio.CancelledError):
        await drain
    pending_row = dt.task_for(
        ctx.conn, dt.KIND_SUMMARY, pending_frag.id, int(pending_frag.content_version)
    )
    assert pending_row is not None
    assert pending_row.state == dt.STATE_PENDING and pending_row.attempts == 0
    assert dt.running_count(ctx.conn) == 1, "只剩另一活实例的 running 任务"

    done_before = {
        "summary": _summary_text(ctx.conn, done_frag.id),
        "index": _count(ctx.conn, "memory_index"),
        "knowledge": _knowledge_for(ctx.conn, done_frag.id),
        "cards": _count(ctx.conn, "entity_cards"),
        "edges": _mention_edges(ctx.conn, done_frag.topic_id),
    }
    assert done_before["summary"] == "已完成摘要"
    assert done_before["knowledge"] == ["已完成事实一", "已完成事实二"]
    assert done_before["edges"] == ["已完成实体"]
    assert done_before["cards"] == 1

    # 干净退出（真实关闭连接），再打开同一临时 SQLite 文件。
    ctx.instances.mark_clean_exit()
    ctx.conn.close()
    reopened = _reopen_app(tmp_path)
    assert reopened.instance_id != app1_id

    recovery = _Adapter(
        summary=_summary_payload("待恢复标题", "待恢复摘要", ["待恢复实体"]),
        entities=_entity_payload("待恢复实体"),
        knowledge=_knowledge_payload("待恢复事实一", "待恢复事实二"),
    )
    done = await reopened.memory_lifecycle.drain_derived_tasks(recovery, limit=5)
    assert done >= 3
    assert recovery.calls["summary"] == 1, "只补做被释放的摘要；已完成片段不重复调用"

    # 释放的任务续跑完成，摘要 / 知识 / 实体 / 来源关联完整。
    assert _summary_text(reopened.conn, pending_frag.id) == "待恢复摘要"
    assert _knowledge_for(reopened.conn, pending_frag.id) == [
        "待恢复事实一",
        "待恢复事实二",
    ]
    assert _mention_edges(reopened.conn, pending_frag.topic_id) == ["待恢复实体"]
    pending_node = reopened.conn.execute(
        "SELECT id FROM nodes WHERE name = ?", ("待恢复实体",)
    ).fetchone()
    assert pending_node is not None
    index_row = reopened.conn.execute(
        "SELECT entity_ids FROM memory_index WHERE fragment_id = ?", (pending_frag.id,)
    ).fetchone()
    assert index_row is not None
    assert str(pending_node["id"]) in [
        str(item) for item in json.loads(index_row["entity_ids"] or "[]")
    ], "摘要索引保留实体来源关联"
    assert _count(reopened.conn, "entity_cards") == 2
    pending_tasks = {
        row["kind"]: row["state"]
        for row in reopened.conn.execute(
            "SELECT kind, state FROM derived_tasks WHERE fragment_id = ?",
            (pending_frag.id,),
        ).fetchall()
    }
    assert pending_tasks == {
        "summary": "completed",
        "knowledge": "completed",
        "entities": "completed",
    }
    assert [
        r["attempts"]
        for r in reopened.conn.execute(
            "SELECT attempts FROM derived_tasks WHERE fragment_id = ?",
            (pending_frag.id,),
        ).fetchall()
    ] == [0, 0, 0], "取消不是失败"

    # 已完成片段的数据在重启后原样保留。
    assert _summary_text(reopened.conn, done_frag.id) == done_before["summary"]
    assert _knowledge_for(reopened.conn, done_frag.id) == done_before["knowledge"]
    assert _mention_edges(reopened.conn, done_frag.topic_id) == done_before["edges"]
    assert _count(reopened.conn, "memory_index") == done_before["index"] + 1
    assert _count(reopened.conn, "entity_cards") == 2

    # 跨实例隔离：另一活实例的 running 任务没有被回收、没有被抢、没有被改写。
    live_row = dt.task_for(
        reopened.conn, dt.KIND_SUMMARY, live_frag.id, int(live_frag.content_version)
    )
    assert live_row is not None
    assert live_row.state == dt.STATE_RUNNING
    assert live_row.owner_instance_id == "inst_live"
    assert live_row.claim_generation == 1
    assert dt.owned_task_ids(reopened.conn, "inst_live") == [live_row.id]
    assert _summary_text(reopened.conn, live_frag.id) == ""
    assert recovery.calls["summary"] == 1, "另一实例的任务不得被本实例执行"

    # 再次重启：已完成任务不重复执行、不重复写库。
    reopened.instances.mark_clean_exit()
    reopened.conn.close()
    again = _reopen_app(tmp_path)
    again_adapter = _Adapter(
        summary=_summary_payload("不该出现", "不该出现", []),
        entities=_entity_payload("不该出现"),
        knowledge=_knowledge_payload("不该出现"),
    )
    assert await again.memory_lifecycle.drain_derived_tasks(again_adapter, limit=5) == 0
    assert again_adapter.calls == {"summary": 0, "entities": 0, "knowledge": 0}
    assert _count(again.conn, "knowledge") == 4
    assert _count(again.conn, "entity_cards") == 2
    assert _count(again.conn, "memory_index") == 2
    assert _summary_text(again.conn, pending_frag.id) == "待恢复摘要"
    assert _summary_text(again.conn, done_frag.id) == "已完成摘要"
    # 活实例任务仍在 running，不因重启被改成 paused/pending。
    live_after = dt.task_for(
        again.conn, dt.KIND_SUMMARY, live_frag.id, int(live_frag.content_version)
    )
    assert live_after is not None and live_after.state == dt.STATE_RUNNING
    assert live_after.owner_instance_id == "inst_live"


# ---------------------------------------------------------------------------
# 4) RecoveryInbox：死实例 running 可重排；活实例 / pending / 已完成不动
# ---------------------------------------------------------------------------


async def test_recovery_inbox_requeues_dead_owner_task_only(tmp_path: Path):
    from agent.services import recovery

    ctx = _open_app(tmp_path)
    dead_frag = _seal(ctx, "死实例主题", "死实例材料")
    dead_claim = dt.claim_due(
        ctx.conn, kinds=(dt.KIND_SUMMARY,), instance_id="inst_dead"
    )
    assert [t.fragment_id for t in dead_claim] == [dead_frag.id]

    live_frag = _seal(ctx, "活实例主题", "活实例材料")
    live_claim = dt.claim_due(
        ctx.conn,
        kinds=(dt.KIND_SUMMARY,),
        instance_id="inst_live",
        registry=_Registry(inst_dead=None, inst_live=True),
    )
    assert [t.fragment_id for t in live_claim] == [live_frag.id]

    inbox = recovery.RecoveryInbox(
        ctx.conn,
        _Registry(inst_dead=False, inst_live=True),
        instance_id="me",
    )
    listing = inbox.list_records(kinds=(recovery.KIND_DERIVED_TASK,))
    records = {record.record_id: record for record in listing.records}
    assert dead_claim[0].id in records
    assert live_claim[0].id not in records, "活实例 running 任务不进恢复清单"
    dead_record = records[dead_claim[0].id]
    assert dead_record.state_class == recovery.STATE_DERIVED_STALE
    requeue_action = next(
        action for action in dead_record.actions if action.id == recovery.ACTION_REQUEUE
    )
    assert requeue_action.enabled is True

    result = inbox.requeue_derived(
        dead_claim[0].id, expected_state=dt.STATE_RUNNING, expected_generation=1
    )
    assert result["ok"] is True
    dead_row = dt.task_for(
        ctx.conn, dt.KIND_SUMMARY, dead_frag.id, int(dead_frag.content_version)
    )
    assert dead_row is not None
    assert dead_row.state == dt.STATE_PENDING
    assert dead_row.claim_generation == 2, "重排推进代次，迟到结果被丢弃"
    assert dead_row.attempts == 0, "重排不重置/不增加失败次数"
    live_row = dt.task_for(
        ctx.conn, dt.KIND_SUMMARY, live_frag.id, int(live_frag.content_version)
    )
    assert live_row is not None
    assert live_row.state == dt.STATE_RUNNING and live_row.owner_instance_id == "inst_live"

    # 重排后的任务可由新实例继续执行；活实例任务仍不被抢。
    dt.bind_instance("inst_new", _Registry(inst_dead=False, inst_live=True))
    continued = dt.claim_due(
        ctx.conn,
        kinds=(dt.KIND_SUMMARY,),
        registry=_Registry(inst_dead=False, inst_live=True),
    )
    assert [t.fragment_id for t in continued] == [dead_frag.id]
    assert continued[0].claim_generation == 3
    adapter = _Adapter()
    assert await ctx.memory_lifecycle.run_summary_task(continued[0], adapter) is True
    assert _summary_text(ctx.conn, dead_frag.id) == "摘要正文"
    live_after = dt.task_for(
        ctx.conn, dt.KIND_SUMMARY, live_frag.id, int(live_frag.content_version)
    )
    assert live_after is not None and live_after.state == dt.STATE_RUNNING
    assert live_after.owner_instance_id == "inst_live"
    assert _summary_text(ctx.conn, live_frag.id) == ""


# ---------------------------------------------------------------------------
# 5) derived_work：登记为 cancel 策略；关闭开始即取消并批量释放认领
# ---------------------------------------------------------------------------


async def test_derived_work_registers_cancel_policy_and_shutdown_releases_claims(tmp_path: Path):
    ctx = _open_app(tmp_path)
    fragments = [_seal(ctx, f"主题{i}", f"材料{i}") for i in range(2)]
    entered = asyncio.Event()
    never = asyncio.Event()

    async def on_call(kind: str, n: int) -> None:
        if kind == "summary" and n == 1:
            entered.set()
            await never.wait()

    adapter = _Adapter(on_call=on_call)
    ctx.turn_orchestrator._schedule_derived_work(adapter, None, fragment_id=fragments[0].id)
    name = f"derived_work:{fragments[0].id}"
    handle = ctx.background.handle(name)
    assert handle is not None
    assert handle.shutdown_policy == "cancel", "derived_work 依赖批量释放，可安全立即取消"
    await asyncio.wait_for(entered.wait(), timeout=5)
    assert dt.running_count(ctx.conn) == 2

    report = await ctx.background.shutdown(
        timeout=2.0, cancel_timeout=1.0, final_timeout=1.0
    )
    assert report.clean, report.as_dict()
    assert "wait" not in report.phases, "cancel 策略不消耗 drain 等待窗口"
    assert "cancel" in report.phases
    rows = _summary_rows(ctx.conn)
    assert [t["state"] for t in rows] == [dt.STATE_PENDING, dt.STATE_PENDING]
    assert [t["attempts"] for t in rows] == [0, 0]
    assert [t["claim_generation"] for t in rows] == [1, 1]
    assert dt.running_count(ctx.conn) == 0
    assert all(_summary_text(ctx.conn, f.id) == "" for f in fragments)

    # 关闭后照样能直接 drain 做完（持久队列里的任务没有被丢掉）
    done = await ctx.memory_lifecycle.drain_derived_tasks(_Adapter(), limit=5)
    assert done >= 2
    assert [t["state"] for t in _summary_rows(ctx.conn)] == [
        dt.STATE_COMPLETED,
        dt.STATE_COMPLETED,
    ]


# ---------------------------------------------------------------------------
# 6) understanding：cancel 策略 -> interrupted/可重试 -> 重试不污染新代次
# ---------------------------------------------------------------------------


def _insert_understanding(
    conn: sqlite3.Connection,
    uid: str,
    snapshot: dict | None = None,
) -> dict:
    from agent.interactive import board_store, models

    board_id = models.DEFAULT_BOARD_ID
    board_store.ensure_board(conn, board_id=board_id)
    if snapshot is None:
        snapshot = {
            "cards": [{"id": "c1", "kind": "text", "content": "材料正文"}],
            "groups": [],
            "links": [],
            "selection": ["c1"],
        }
    stamp = models.now_iso()
    conn.execute(
        "INSERT INTO board_understanding (id, board_id, submission_id, request_id,"
        " status, stage, progress, snapshot, context, materials, output, validation,"
        " memory, error, attempt, adapter, created_at, updated_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            uid,
            board_id,
            "sub-exit-b",
            f"req:{uid}",
            "accepted",
            "",
            models.dumps({}),
            models.dumps(snapshot),
            models.dumps({}),
            models.dumps([]),
            models.dumps({}),
            models.dumps({}),
            models.dumps([]),
            None,
            1,
            "",
            stamp,
            stamp,
        ),
    )
    return snapshot


def _understanding_row(conn: sqlite3.Connection, uid: str) -> dict:
    row = conn.execute("SELECT * FROM board_understanding WHERE id = ?", (uid,)).fetchone()
    assert row is not None
    return dict(row)


async def test_understanding_cancel_policy_marks_interrupted_and_retry_runs_once(
    tmp_path: Path, monkeypatch
):
    import sys
    import types

    import httpx
    from fastapi import FastAPI

    import agent.interactive as interactive_pkg
    from agent.api import interactive_store
    from agent.interactive import models, submission

    ctx = _open_app(tmp_path)
    uid = "und-exit-b"
    snapshot = _insert_understanding(ctx.conn, uid)
    started = asyncio.Event()
    completed = asyncio.Event()
    calls: list[str] = []

    async def run(conn, understanding_id, *, adapter_provider=None):  # noqa: ANN001
        calls.append(understanding_id)
        if len(calls) == 1:
            started.set()
            await asyncio.sleep(3600)  # 模型请求中：等关闭取消
            conn.execute(
                "UPDATE board_understanding SET status = 'understood' WHERE id = ?",
                (understanding_id,),
            )
            return {"id": understanding_id, "status": "understood"}
        conn.execute(
            "UPDATE board_understanding SET status = 'understood', updated_at = ? WHERE id = ?",
            (models.now_iso(), understanding_id),
        )
        completed.set()
        return {"id": understanding_id, "status": "understood"}

    module = types.ModuleType("agent.interactive.understanding")
    module.run_understanding = run
    monkeypatch.setitem(sys.modules, "agent.interactive.understanding", module)
    monkeypatch.setattr(interactive_pkg, "understanding", module, raising=False)

    submission.bind_background_owner(ctx.conn, ctx)
    dispatch = submission.schedule_understanding(ctx.conn, understanding_id=uid)
    assert dispatch["started"] is True, dispatch
    handle = ctx.background.handle(submission.UNDERSTANDING_TASK_PREFIX + uid)
    assert handle is not None
    assert handle.shutdown_policy == "cancel"
    assert handle.has_unit_probe is True, "理解记录是否终结的探针仍然保留"
    await asyncio.wait_for(started.wait(), timeout=5)

    report = await ctx.background.shutdown(
        timeout=2.0, cancel_timeout=1.0, final_timeout=1.0
    )
    assert report.clean, report.as_dict()
    assert "wait" not in report.phases, "cancel 策略不消耗 drain 等待窗口"
    assert "cancel" in report.phases

    # 取消落成明确终态：failed + 可读中断原因；快照保留、attempt 不动，可重试。
    row = _understanding_row(ctx.conn, uid)
    assert row["status"] == "failed"
    assert submission.INTERRUPTED_UNDERSTANDING_ERROR in (row["error"] or "")
    assert int(row["attempt"]) == 1
    assert json.loads(row["snapshot"]) == snapshot
    assert row["finished_at"] is not None
    assert calls == [uid]

    # 退出后重新打开同一临时 SQLite：从原快照重试（走真实 retry 路由）。
    ctx.instances.mark_clean_exit()
    ctx.conn.close()
    reopened = _reopen_app(tmp_path)
    app = FastAPI()
    app.state.ctx = reopened
    app.include_router(interactive_store.router)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        response = await http.post(f"/api/interactive/understanding/{uid}/retry")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True and body["background"]["started"] is True
    await asyncio.wait_for(completed.wait(), timeout=5)

    after = _understanding_row(reopened.conn, uid)
    assert after["status"] == "understood"
    assert int(after["attempt"]) == 2
    assert json.loads(after["snapshot"]) == snapshot, "重试只从保存的快照恢复"
    assert after["request_id"] == f"req:{uid}", "重试不创建第二条理解记录"
    assert calls == [uid, uid], "被取消的一次 + 重试的一次：各调用一次，不重复"
    assert _count(reopened.conn, "board_understanding") == 1


# ---------------------------------------------------------------------------
# 7) 互动执行：退出取消落成 paused/可继续；不重放已完成步骤、不动审批
# ---------------------------------------------------------------------------


async def test_execution_cancel_on_shutdown_is_recovered_and_does_not_replay(
    tmp_path: Path,
):
    from agent.adapters.base import ChatMessage, Completion
    from agent.interactive import board_store, execution, intents, models

    ctx = _open_app(tmp_path)
    board_id = "board_exit_b"
    state = models.empty_state(board_id)
    state["cards"] = [
        models.new_card("text", "只勾选这一条注释", checked=True, x=20.0, y=20.0)
    ]
    board_store.save_board(ctx.conn, board_id, state, reason="test-seed")
    payload = {
        "intentKey": "k_exit_cancel",
        "title": "整理材料",
        "summary": "",
        "goal": "产出两张结果卡片",
        "expected": "板面上出现两张结果卡片",
        "operations": [
            {"op": "add_reply_card", "content": "已完成的结果", "x": 40.0, "y": 200.0},
            {"op": "add_reply_card", "x": 40.0, "y": 320.0},
        ],
    }
    created = intents.create_intents_from_understanding(
        ctx.conn,
        board_id=board_id,
        understanding_id="u_exit_b",
        payloads=[payload],
    )
    assert created, "payload 应当被落成意图"
    intent = created[0]
    approved = intents.approve_intent(ctx.conn, intent["id"], instance_id=ctx.instance_id)
    assert approved["ok"] is True, approved
    execution_id = approved["execution"]["id"]
    approval_before = [
        dict(row)
        for row in ctx.conn.execute("SELECT * FROM pending_approvals ORDER BY rowid").fetchall()
    ]

    class _BlockingProvider:
        def __init__(self) -> None:
            self.entered = asyncio.Event()
            self.requests = 0

        async def complete(self, messages, tools, **kwargs) -> Completion:
            self.requests += 1
            self.entered.set()
            await asyncio.Event().wait()

        def __call__(self):
            return self

    provider = _BlockingProvider()
    dispatch = await execution.start_execution(
        ctx.conn,
        execution_id,
        adapter_provider=provider,
        instance_id=ctx.instance_id,
        owner=ctx,
    )
    assert dispatch["ok"] is True and dispatch["scheduled"] is True, dispatch
    await asyncio.wait_for(provider.entered.wait(), timeout=5)

    def _live_cards() -> dict[str, dict]:
        loaded = board_store.load_board(ctx.conn, board_id)["state"]
        return {
            str(card["id"]): card
            for card in loaded["cards"]
            if not card.get("deleted")
        }

    running_row = execution.get_execution(ctx.conn, execution_id)
    assert running_row["status"] == "running"
    running_steps = json.loads(running_row["steps"])
    assert [s["status"] for s in running_steps] == ["done", "running"]
    first_card_id = running_steps[0]["cardId"]
    assert first_card_id in _live_cards()
    assert len([
        c for c in _live_cards().values() if isinstance(c.get("meta"), dict) and c["meta"].get("reply")
    ]) == 1

    # 关闭：drain 窗口用尽后取消正在等模型的执行。
    report = await ctx.background.shutdown(
        timeout=0.05, cancel_timeout=1.0, final_timeout=1.0
    )
    assert report.clean, report.as_dict()
    assert report.cancelled >= 1

    # execution 仍是保守的 drain 策略：关闭取消不凭空改写业务状态、不回滚已落地步骤；
    # 由既有的启动恢复路径（recover_running_intents）把它降级成需要确认的 paused。
    cancelled_row = execution.get_execution(ctx.conn, execution_id)
    assert cancelled_row["status"] == "running", "取消不伪装成失败/用户取消"
    intent_row = intents._get_row(ctx.conn, intent["id"])
    assert intent_row is not None and intent_row["status"] == "running"
    cancelled_steps = json.loads(cancelled_row["steps"])
    assert cancelled_steps[0]["status"] == "done", "已完成步骤不回滚"
    assert cancelled_steps[1]["status"] == "running"
    assert first_card_id in _live_cards(), "已落地成果保留"
    assert provider.requests == 1
    assert [
        dict(row)
        for row in ctx.conn.execute("SELECT * FROM pending_approvals ORDER BY rowid").fetchall()
    ] == approval_before, "有效审批不被退出取消破坏"

    # 退出后重新打开同一临时 SQLite；启动恢复把遗留 running 降级为 paused（保留进度），
    # 用户确认继续：只补被中断的第二步。
    ctx.instances.mark_clean_exit()
    ctx.conn.close()
    reopened = _reopen_app(tmp_path)
    recovered = intents.recover_running_intents(
        reopened.conn, board_id, instance_id=reopened.instance_id
    )
    assert recovered["paused"] == [intent["id"]], recovered
    recovered_row = execution.get_execution(reopened.conn, execution_id)
    assert recovered_row["status"] == "paused"
    assert "重启" in (recovered_row["error"] or "")
    assert recovered_row["owner_instance_id"] is None
    assert json.loads(recovered_row["steps"])[0]["status"] == "done"
    reopened_state = board_store.load_board(reopened.conn, board_id)["state"]
    assert first_card_id in {
        str(card["id"]) for card in reopened_state["cards"] if not card.get("deleted")
    }, "重开后已落地成果仍在板面"
    resumed = execution.resume_intent(
        reopened.conn, intent["id"], instance_id=reopened.instance_id
    )
    assert resumed["ok"] is True, resumed
    assert resumed["execution"]["attempt"] == 2

    class _TextProvider:
        def __init__(self) -> None:
            self.requests = 0

        async def complete(self, messages, tools, **kwargs) -> Completion:
            self.requests += 1
            return Completion(
                message=ChatMessage(role="assistant", content="恢复后生成的第二条正文")
            )

        def __call__(self):
            return self

    provider2 = _TextProvider()
    result = await execution.run_execution(
        reopened.conn,
        execution_id,
        adapter_provider=provider2,
        instance_id=reopened.instance_id,
    )
    assert result["ok"] is True, result
    assert provider2.requests == 1, "只重跑被中断的第二步；已完成的第一步不重放"
    done_row = execution.get_execution(reopened.conn, execution_id)
    done_steps = json.loads(done_row["steps"])
    assert [s["status"] for s in done_steps] == ["done", "done"]
    assert done_steps[0]["cardId"] == first_card_id
    loaded = board_store.load_board(reopened.conn, board_id)["state"]
    reply_cards = [
        card
        for card in loaded["cards"]
        if not card.get("deleted")
        and isinstance(card.get("meta"), dict)
        and card["meta"].get("reply")
    ]
    assert len(reply_cards) == 2, "已完成步骤不重复，被中断步骤补一次"
    assert first_card_id in {card["id"] for card in reply_cards}
    assert any(card.get("content") == "恢复后生成的第二条正文" for card in reply_cards)
    assert [
        dict(row)
        for row in reopened.conn.execute("SELECT * FROM pending_approvals ORDER BY rowid").fetchall()
    ] == approval_before, "恢复与继续不改写有效审批"


# ---------------------------------------------------------------------------
# 8) 启动恢复路径：崩溃遗留的 running 由 AppContext 启动恢复交回队列
# ---------------------------------------------------------------------------


async def test_startup_recovery_requeues_crashed_instance_running_task(tmp_path: Path):
    ctx = _open_app(tmp_path)
    old_instance = ctx.instance_id
    frag = _seal(ctx, "崩溃主题", "崩溃材料")
    claimed = dt.claim_due(ctx.conn, kinds=(dt.KIND_SUMMARY,))[0]
    assert claimed.claim_generation == 1
    assert dt.owned_task_ids(ctx.conn, old_instance) == [claimed.id]
    # 模拟进程被直接杀掉：没有 release，库里旧实例被确认已退出。
    ctx.conn.execute(
        "UPDATE instances SET exited_at = ? WHERE instance_id = ?",
        (dt._iso(dt._now()), old_instance),
    )
    ctx.conn.close()

    reopened = _reopen_app(tmp_path)
    assert reopened.instance_id != old_instance
    report = reopened.instance_recovery_report
    assert report["handled"].get(old_instance, 0) >= 1, report
    row = dt.task_for(
        reopened.conn, dt.KIND_SUMMARY, frag.id, int(frag.content_version)
    )
    assert row is not None
    assert row.state == dt.STATE_PENDING, "崩溃遗留的 running 由启动恢复放回队列"
    assert row.owner_instance_id is None
    assert row.claim_generation == 1, "恢复不改代次；重新认领时再递增"
    assert row.attempts == 0
    assert "已退出" in (row.last_error or "")
    assert dt.owned_task_ids(reopened.conn, old_instance) == []

    done = await reopened.memory_lifecycle.drain_derived_tasks(_Adapter(), limit=5)
    assert done >= 1
    row = dt.task_for(
        reopened.conn, dt.KIND_SUMMARY, frag.id, int(frag.content_version)
    )
    assert row is not None
    assert row.state == dt.STATE_COMPLETED
    assert row.claim_generation == 2
    assert row.attempts == 0
    assert _summary_text(reopened.conn, frag.id) == "摘要正文"


async def test_cancel_release_never_touches_another_instance_claim(tmp_path: Path):
    ctx = _open_app(tmp_path)
    fragments = [_seal(ctx, f"主题{i}", f"材料{i}") for i in range(2)]
    entered = asyncio.Event()
    never = asyncio.Event()

    async def on_call(kind: str, n: int) -> None:
        if kind == "summary" and n == 1:
            entered.set()
            await never.wait()

    drain = asyncio.create_task(
        ctx.memory_lifecycle.drain_derived_tasks(_Adapter(on_call=on_call), limit=2)
    )
    await asyncio.wait_for(entered.wait(), timeout=5)
    rows = _summary_rows(ctx.conn)
    assert [t["state"] for t in rows] == [dt.STATE_RUNNING, dt.STATE_RUNNING]

    # 把第二条（尚未来得及执行）改成另一个实例拥有的认领。
    other_id = rows[1]["id"]
    ctx.conn.execute(
        "UPDATE derived_tasks SET owner_instance_id = ? WHERE id = ?",
        ("inst_other", other_id),
    )
    ctx.conn.execute(
        "UPDATE record_owners SET instance_id = ? WHERE record_type = 'derived_task' AND record_id = ?",
        ("inst_other", other_id),
    )
    drain.cancel()
    with pytest.raises(asyncio.CancelledError):
        await drain

    rows = _summary_rows(ctx.conn)
    assert [t["state"] for t in rows] == [dt.STATE_PENDING, dt.STATE_RUNNING]
    assert rows[1]["owner_instance_id"] == "inst_other", "别的实例拥有的任务不得被本实例释放"
    assert rows[1]["claim_generation"] == 1
    assert dt.owned_task_ids(ctx.conn, "inst_other") == [other_id]
    assert dt.owned_task_ids(ctx.conn, ctx.instance_id) == []
    assert _summary_text(ctx.conn, fragments[0].id) == ""

# ---------------------------------------------------------------------------
# 9) 真实 understanding 模块：旧 attempt 迟到结果不写回、不建意图
# ---------------------------------------------------------------------------


async def test_understanding_late_old_attempt_does_not_mutate_new_state(
    tmp_path: Path,
):
    from agent.adapters.fake import FakeStreamAdapter, StreamScript
    from agent.interactive import board_store, models, text_card
    from agent.interactive import submission as submission_module

    ctx = _open_app(tmp_path)
    board_store.ensure_board(ctx.conn, board_id=models.DEFAULT_BOARD_ID)
    snapshot = {
        "cards": [
            models.new_card("file", "甲材料：单价 100 元", id="m_a", meta={"name": "甲.txt"}),
            text_card.new_text_card("乙材料：交付 3 天", id="m_b", checked=True),
            models.new_card("text", "请比较这两份材料的成本与交付", id="req", checked=True),
        ],
        "groups": [],
        "links": [],
        "selection": [],
        "note": "",
    }
    uid = "und-exit-real-late"
    _insert_understanding(ctx.conn, uid, snapshot=snapshot)
    entered = asyncio.Event()
    release = asyncio.Event()
    payload = {
        "kind": "intent",
        "summary": "比较两份材料",
        "intents": [
            {
                "intentKey": "compare-materials",
                "title": "整理材料的差异",
                "goal": "让用户看到两份材料的关键差异",
                "summary": "对比两份材料的正文并给出差异",
                "basis": [
                    {"cardId": "m_a", "role": "material", "version": "v1"},
                    {"cardId": "m_b", "role": "material", "version": "v1"},
                ],
                "expected": "一张列出差异的结果卡片",
                "operations": [
                    {"op": "add_reply_card", "content": "成本差异：甲低于乙", "title": "差异"},
                    {"op": "group_cards", "cardIds": ["m_a", "m_b"], "ordered": True},
                ],
                "impact": {"cardIds": ["m_a", "m_b"], "scope": "只新增 QIO 结果卡片并成组"},
                "dependsOn": [],
                "conflictsWith": [],
                "conflictKey": "",
            }
        ],
    }
    adapter = FakeStreamAdapter(
        [StreamScript(text=json.dumps(payload, ensure_ascii=False))]
    )
    original = adapter.complete

    async def gated(messages, tools, **kwargs):  # noqa: ANN001, ANN002, ANN003, ANN202
        entered.set()
        await release.wait()
        return await original(messages, tools, **kwargs)

    adapter.complete = gated  # type: ignore[method-assign]

    async def provider():  # noqa: ANN202
        return adapter

    dispatch = submission_module.schedule_understanding(
        ctx.conn, understanding_id=uid, adapter_provider=provider
    )
    assert dispatch["started"] is True, dispatch
    await asyncio.wait_for(entered.wait(), timeout=5)

    # 新一次尝试接手（等同重试 / 重启后的新代）：旧 attempt 的结果必须作废。
    ctx.conn.execute(
        "UPDATE board_understanding SET attempt = attempt + 1, status = 'failed',"
        " error = ?, updated_at = ? WHERE id = ?",
        ("新一次尝试已接手", models.now_iso(), uid),
    )
    release.set()
    handle = ctx.background.handle(
        submission_module.UNDERSTANDING_TASK_PREFIX + uid
    )
    assert handle is not None
    await asyncio.wait_for(handle.task, timeout=10)

    row = _understanding_row(ctx.conn, uid)
    assert row["status"] == "failed", "旧 attempt 不得改当前记录状态"
    assert int(row["attempt"]) == 2
    assert row["error"] == "新一次尝试已接手", "旧 attempt 不得改当前原因"
    assert _count(ctx.conn, "board_intents") == 0, "旧 attempt 不得创建意图"
    assert json.loads(row["snapshot"]) == snapshot
