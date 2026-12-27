# -*- coding: utf-8 -*-
"""Phase 3C · Agent B：分段回答暂存的持久化 / 兼容 / 幂等 / 失败恢复（契约 §2–§6）。

覆盖：
* AnswerSegmentStore.stage()：每个逻辑答案一行（answer_key 主键），紧凑段落元数据，
  同一快照重复写不发 DB 写；续作答案的 key 用 operation_id=answer_id（不撞主 key）；
  旧答案 / 旧消息没有暂存行时按单段兼容读取；
* save_normal_answer 成功时**同一事务**把暂存行置 answered 并清空正文；重复调用幂等；
* 保存失败：共享暂存（topic_answer_runs.staged_*）与 pending 恢复记录保存**合并后的
  完整正文**，续作失败记录使用续作 answer_key；恢复不重复调用模型 / 不重复工具；
* 暂存收口旁路失败绝不掩盖原始保存异常；暂存写失败对 loop 只是 False（记日志 +
  ctx.trace answer_store_failed），不是崩溃；
* orchestrator.persist()：一个含多段落的逻辑答案只落**一条** assistant 消息（合并
  正文 = join_answer_segments，旧单答案 / 旧历史不变）；主答案与续作答案各用各的
  answer_key 与话题归属，已交付正文 append-only。
"""
from __future__ import annotations

import json
import sqlite3
from types import SimpleNamespace

import pytest

from agent.adapters.base import ChatMessage, Completion
from agent.api.bus import EventBus
from agent.config import Settings
from agent.credentials.store import MemoryKeyring
from agent.core.answer_segments import join_answer_segments
from agent.core.turn import short_turn_id
from agent.services import topic_recovery
from agent.services.answer_segments import AnswerSegmentStore, read_answer_segments
from agent.services.app import AppContext
from agent.services.turn_orchestrator import TurnOrchestrator, _Plan
from agent.storage.db import connect, transaction
from agent.storage.migrate import apply_migrations
from agent.storage.schema import MIGRATIONS

TURN = "turn_p3c_b_persist"
PRIMARY = f"ans_{short_turn_id(TURN)}"


@pytest.fixture()
def app(tmp_path):
    conn = connect(tmp_path / "p3c_b_persist.db")
    apply_migrations(conn)
    ctx = AppContext(Settings(data_dir=tmp_path), conn, EventBus())
    ctx.credentials._kr = MemoryKeyring()
    return ctx


class _Trace:
    def __init__(self) -> None:
        self.writes: list[tuple] = []

    def write(self, key, value) -> None:  # noqa: ANN001
        self.writes.append((key, value))

    def values(self, key: str) -> list:
        return [v for k, v in self.writes if k == key]


class CountingAdapter:
    mode = "native"
    model = "fake-p3c-b"

    def __init__(self, text: str = "late") -> None:
        self.text = text
        self.calls = 0

    async def complete(self, messages, tools, **kwargs):  # noqa: ANN001, ANN003
        self.calls += 1
        return Completion(message=ChatMessage(role="assistant", content=self.text))


def _prepare(app: AppContext, *, topic_name: str = "分段暂存话题", turn_id: str = TURN):
    topic_id = app.topics.nodes.create_topic(topic_name).id
    fragment = app.fragments.get_or_create_open(topic_id)
    app.bindings.record_binding(turn_id, topic_id, fragment_id=fragment.id)
    user_message_id, _ = app.memory.append_message(
        topic_id=topic_id,
        role="user",
        content="原问题",
        content_type="text",
        model="fake-user",
        turn_id=turn_id,
    )
    return topic_id, fragment.id, user_message_id


def _ctx(turn_id: str = TURN, user_message_id: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        turn_id=turn_id,
        user_message_id=user_message_id,
        bound_topic=None,
        bound_fragment_id=None,
        mode="normal",
        trace=_Trace(),
    )


def _segments(*texts: str, answer_id: str = PRIMARY, topic_id: str = "topic_x", epoch: int = 1):
    return [
        {
            "segment_id": f"dl_{short_turn_id(TURN)}_{i + 1}",
            "delta_id": f"dl_{short_turn_id(TURN)}_{i + 1}",
            "answer_id": answer_id,
            "sequence": i + 1,
            "topic_id": topic_id,
            "content": text,
            "status": "complete",
            "delivery_epoch": epoch,
            "created_at": "2026-12-27T00:00:00+00:00",
            "tool_call_ids": [f"call_{i + 1}"],
        }
        for i, text in enumerate(texts)
    ]


def _answer(text_a: str, text_b: str | None = None, *, answer_id: str = PRIMARY, topic_id: str = "topic_x", epoch: int = 1, status: str = "complete"):
    chunks = [text_a] + ([text_b] if text_b is not None else [])
    segments = _segments(*chunks, answer_id=answer_id, topic_id=topic_id, epoch=epoch)
    for seg in segments:
        seg["status"] = status if status != "streaming" else "streaming"
    return {
        "answer_id": answer_id,
        "topic_id": topic_id,
        "delivery_epoch": epoch,
        "status": status,
        "content": join_answer_segments(chunks),
        "segments": segments,
    }


def _assistant_rows(app: AppContext, turn_id: str = TURN) -> list[dict]:
    return [
        dict(row)
        for row in app.conn.execute(
            "SELECT id, content, answer_key, fragment_id, turn_id, raw FROM messages "
            "WHERE role = 'assistant' AND turn_id = ? ORDER BY created_at, id",
            (turn_id,),
        )
    ]


def _snapshot_count(app: AppContext) -> int:
    return int(app.conn.execute("SELECT COUNT(*) FROM answer_segments").fetchone()[0])


# ── 1. store：紧凑、幂等、有界 ───────────────────────────────────────────


async def test_stage_persists_one_compact_snapshot_per_logical_answer_idempotent(app):
    topic_id, _fragment, user_message_id = _prepare(app)
    ctx = _ctx(TURN, user_message_id)
    store = AnswerSegmentStore(app, ctx)
    answers = [_answer("第一段正文", "第二段正文", topic_id=topic_id)]

    first = await store.stage(
        turn_id=TURN, user_message_id=user_message_id, answers=answers, status="complete"
    )
    assert first is True
    assert _snapshot_count(app) == 1
    writes_after_first = store.writes
    assert writes_after_first >= 1

    row = dict(app.conn.execute("SELECT * FROM answer_segments").fetchone())
    assert row["answer_key"] == topic_recovery.answer_key_for(TURN, user_message_id=user_message_id)
    assert row["answer_id"] == PRIMARY
    assert row["status"] == "complete"
    assert row["content"] == "第一段正文\n\n第二段正文"
    segments = json.loads(row["segments_json"])
    assert [s["content"] for s in segments] == ["第一段正文", "第二段正文"]
    # 紧凑：没有整段历史 / 工具输出 / 媒体字段；只有段落身份 + 文本。
    assert all("media" not in s and "raw" not in s for s in segments)

    # 同一快照重复写（loop 重试 / 幂等）→ 不再发 DB 写。
    for _ in range(3):
        again = await store.stage(
            turn_id=TURN, user_message_id=user_message_id, answers=answers, status="complete"
        )
        assert again is True
    assert _snapshot_count(app) == 1
    assert store.writes == writes_after_first

    # 内容变化 → 只更新这一行，不整段重写历史。
    answers[0]["segments"][1]["content"] = "第二段正文（更新）"
    answers[0]["content"] = join_answer_segments(["第一段正文", "第二段正文（更新）"])
    changed = await store.stage(
        turn_id=TURN, user_message_id=user_message_id, answers=answers, status="complete"
    )
    assert changed is True
    assert _snapshot_count(app) == 1
    assert store.writes == writes_after_first + 1
    row = dict(app.conn.execute("SELECT * FROM answer_segments").fetchone())
    assert row["content"] == "第一段正文\n\n第二段正文（更新）"


async def test_stage_continuation_answer_uses_operation_id_key_not_primary(app):
    topic_old, fragment_old, user_message_id = _prepare(app)
    topic_new = app.topics.nodes.create_topic("目标话题2").id
    target_fragment = app.fragments.get_or_create_open(topic_new)
    ctx = _ctx(TURN, user_message_id)
    store = AnswerSegmentStore(app, ctx)
    continuation_id = f"ans_{short_turn_id(TURN)}_e2"
    old_answer = _answer("旧话题回答", answer_id=PRIMARY, topic_id=topic_old)
    new_answer = _answer(
        "新话题回答", answer_id=continuation_id, topic_id=topic_new, epoch=2, status="streaming"
    )
    new_answer["parent_answer_id"] = PRIMARY
    new_answer["from_topic_id"] = topic_old

    ok = await store.stage(
        turn_id=TURN,
        user_message_id=user_message_id,
        answers=[old_answer, new_answer],
        status="streaming",
    )
    assert ok is True
    rows = {
        row["answer_key"]: dict(row)
        for row in app.conn.execute("SELECT * FROM answer_segments")
    }
    primary_key = topic_recovery.answer_key_for(TURN, user_message_id=user_message_id)
    continuation_key = topic_recovery.answer_key_for(TURN, user_message_id=None, operation_id=continuation_id)
    assert set(rows) == {primary_key, continuation_key}
    assert continuation_key != primary_key
    cont = rows[continuation_key]
    assert cont["answer_id"] == continuation_id
    assert cont["delivery_epoch"] == 2
    assert cont["topic_id"] == topic_new
    assert cont["parent_answer_id"] == PRIMARY
    assert cont["from_topic_id"] == topic_old
    assert cont["user_message_id"] is None, "续作答案不占用原用户消息归属"
    # 旧答案仍属于旧话题（不被移动到新话题）
    assert rows[primary_key]["topic_id"] == topic_old
    assert rows[primary_key]["delivery_epoch"] == 1


async def test_stage_failure_returns_false_logs_and_never_raises_to_loop(app):
    topic_id, _fragment, user_message_id = _prepare(app)
    ctx = _ctx(TURN, user_message_id)
    store = AnswerSegmentStore(app, ctx)
    # 模拟暂存表不可用（半截迁移 / 表缺失）——store 必须只记日志 + False。
    app.conn.execute("DROP TABLE answer_segments")
    result = await store.stage(
        turn_id=TURN,
        user_message_id=user_message_id,
        answers=[_answer("正文", topic_id=topic_id)],
        status="complete",
    )
    assert result is False
    assert store.last_error and "stage" in store.last_error
    assert ctx.answer_store_last_error == store.last_error
    assert any("answer_segments" in v for v in ctx.trace.values("answer_store_failed"))
    # 恢复表结构（迁移 95 DDL）后 store 正常工作（失败不毒化实例）。
    ddl = next(stmts for target, stmts in MIGRATIONS if target == 95)
    for stmt in ddl:
        app.conn.execute(stmt)
    ok = await store.stage(
        turn_id=TURN,
        user_message_id=user_message_id,
        answers=[_answer("正文", topic_id=topic_id)],
        status="complete",
    )
    assert ok is True
    assert _snapshot_count(app) == 1


# ── 2. save_normal_answer：同一事务收口、幂等、旧消息兼容 ───────────────


def test_save_success_clears_staged_snapshot_same_tx_and_retry_is_idempotent(app):
    topic_id, fragment_id, user_message_id = _prepare(app)
    answer = _answer("第一段", "第二段", topic_id=topic_id)
    # 同步用例直接预置暂存行（async 的 stage→save 全链路见下一个用例）。
    app.conn.execute(
        "INSERT INTO answer_segments (answer_key, turn_id, user_message_id, topic_id, fragment_id, "
        "answer_id, delivery_epoch, status, sequence, content, segments_json, first_staged_at, "
        "staged_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, 1, 'complete', 1, ?, ?, 't0', 't0', 't0')",
        (
            topic_recovery.answer_key_for(TURN, user_message_id=user_message_id),
            TURN,
            user_message_id,
            topic_id,
            fragment_id,
            PRIMARY,
            answer["content"],
            json.dumps(answer["segments"], ensure_ascii=False),
        ),
    )
    saved = topic_recovery.save_normal_answer(
        app,
        topic_id=topic_id,
        turn_id=TURN,
        user_message_id=user_message_id,
        content=answer["content"],
        content_type="text",
        model="fake-p3c-b",
        raw={"verified": {"ok": True}},
    )
    assert saved["created"] is True
    assert saved["answer_key"] == topic_recovery.answer_key_for(TURN, user_message_id=user_message_id)
    row = dict(app.conn.execute("SELECT * FROM answer_segments").fetchone())
    assert row["status"] == "answered"
    assert row["completed_message_id"] == saved["answer_id"]
    assert row["completed_at"]
    assert row["content"] == ""
    # R3 closeout: the answered row keeps metadata-only segments (no body copy).
    answered_segments = json.loads(row["segments_json"])
    assert [s["segment_id"] for s in answered_segments] == [
        f"dl_{short_turn_id(TURN)}_1",
        f"dl_{short_turn_id(TURN)}_2",
    ]
    assert all("content" not in s for s in answered_segments)
    rows = _assistant_rows(app)
    assert len(rows) == 1
    assert rows[0]["content"] == "第一段\n\n第二段"  # 一条逻辑消息，合并正文
    # 第二次保存同 answer_key：复用既有 answer_id，不新增消息、不复活暂存。
    again = topic_recovery.save_normal_answer(
        app,
        topic_id=topic_id,
        turn_id=TURN,
        user_message_id=user_message_id,
        content="不应覆盖的再次生成",
        content_type="text",
        model="fake-p3c-b",
    )
    assert again["created"] is False and again["existing"] is True
    assert again["answer_id"] == saved["answer_id"]
    assert len(_assistant_rows(app)) == 1
    assert _snapshot_count(app) == 1
    row = dict(app.conn.execute("SELECT * FROM answer_segments").fetchone())
    assert row["status"] == "answered" and row["content"] == ""


async def test_stage_then_save_normal_answer_clears_snapshot_end_to_end(app):
    topic_id, fragment_id, user_message_id = _prepare(app)
    ctx = _ctx(TURN, user_message_id)
    store = AnswerSegmentStore(app, ctx)
    answer = _answer("甲段", "乙段", topic_id=topic_id)
    assert await store.stage(
        turn_id=TURN, user_message_id=user_message_id, answers=[answer], status="complete"
    )
    saved = topic_recovery.save_normal_answer(
        app,
        topic_id=topic_id,
        turn_id=TURN,
        user_message_id=user_message_id,
        content=answer["content"],
        content_type="text",
        model="fake-p3c-b",
    )
    snap = store.get(turn_id=TURN, user_message_id=user_message_id)
    assert snap is not None and snap["status"] == "answered"
    assert snap["content"] == ""
    assert snap["completed_message_id"] == saved["answer_id"]
    # R3 closeout: the answered logical answer reads its compact saved metadata
    # against the formal message body → the same delivered segments, exact text.
    segs = read_answer_segments(app.conn, message_id=saved["answer_id"])
    assert len(segs) == 2
    assert [s["content"] for s in segs] == ["甲段", "乙段"]
    assert [s["sequence"] for s in segs] == [1, 2]
    assert all(s["legacy"] is False for s in segs)
    assert join_answer_segments(s["content"] for s in segs) == "甲段\n\n乙段"
    assert len(_assistant_rows(app)) == 1


def test_legacy_old_message_reads_as_single_segment_and_history_unchanged(app):
    topic_id, fragment_id, user_message_id = _prepare(app)
    msg_id, _ = app.memory.append_message(
        topic_id=topic_id,
        role="assistant",
        content="旧库里的一条完整回答\n没有分段元数据",
        content_type="text",
        model="legacy",
        fragment_id=fragment_id,
        turn_id=TURN,
    )
    segs = read_answer_segments(app.conn, message_id=msg_id)
    assert len(segs) == 1
    assert segs[0]["content"] == "旧库里的一条完整回答\n没有分段元数据"
    assert segs[0]["segment_id"] is None and segs[0]["delta_id"] is None
    assert segs[0]["sequence"] == 1 and segs[0]["legacy"] is True
    assert segs[0]["message_id"] == msg_id
    # 按轮次 / 原用户消息查也是同一份（单段）
    assert read_answer_segments(app.conn, turn_id=TURN, user_message_id=user_message_id) == []
    # 无快照、无答案身份 → []
    assert read_answer_segments(app.conn, turn_id="turn_nope") == []
    # 普通历史读取：仍是一条消息（合并正文，不拆成多行）。
    rows = _assistant_rows(app)
    assert len(rows) == 1 and rows[0]["content"] == "旧库里的一条完整回答\n没有分段元数据"


# ── 3. 保存失败 / 恢复 / 原始异常优先 ────────────────────────────────────


def test_save_failure_stashes_full_joined_answer_and_retry_recovers_once(app, monkeypatch):
    topic_id, fragment_id, user_message_id = _prepare(app)
    adapter = CountingAdapter()
    real_insert = topic_recovery._insert_normal_answer_message
    state = {"calls": 0}

    def _boom(*args, **kwargs):  # noqa: ANN001, ANN002, ANN003
        state["calls"] += 1
        raise RuntimeError("注入：保存失败")

    monkeypatch.setattr(topic_recovery, "_insert_normal_answer_message", _boom)
    full = "甲段正文\n\n乙段正文"
    with pytest.raises(RuntimeError, match="注入：保存失败"):
        topic_recovery.save_normal_answer(
            app,
            topic_id=topic_id,
            turn_id=TURN,
            user_message_id=user_message_id,
            content=full,
            content_type="text",
            model=adapter.model,
        )
    assert state["calls"] == 1
    key = topic_recovery.answer_key_for(TURN, user_message_id=user_message_id)
    run = dict(app.conn.execute("SELECT * FROM topic_answer_runs WHERE answer_key = ?", (key,)).fetchone())
    assert run["phase"] == topic_recovery.PHASE_STAGED
    assert run["staged_answer"] == full, "共享暂存必须是合并后的完整正文（不是某一段）"
    pending = [
        dict(r)
        for r in app.conn.execute(
            "SELECT * FROM topic_recovery_records WHERE answer_key = ? AND status = 'pending'", (key,)
        )
    ]
    assert len(pending) == 1 and pending[0]["failed_stage"] == "answer"
    assert _assistant_rows(app) == []
    # 解除故障：再次保存成功，正文完整且只有一条 assistant；模型从未被重调用。
    monkeypatch.setattr(topic_recovery, "_insert_normal_answer_message", real_insert)
    saved = topic_recovery.save_normal_answer(
        app,
        topic_id=topic_id,
        turn_id=TURN,
        user_message_id=user_message_id,
        content=full,
        content_type="text",
        model=adapter.model,
    )
    assert saved["created"] is True
    assert saved["closed_record_ids"] == [pending[0]["record_id"]]
    rows = _assistant_rows(app)
    assert len(rows) == 1 and rows[0]["content"] == full
    assert adapter.calls == 0
    assert _snapshot_count(app) == 0


def test_save_failure_for_continuation_uses_continuation_answer_key(app):
    topic_old, fragment_old, user_message_id = _prepare(app)
    topic_new = app.topics.nodes.create_topic("续作目标").id
    target_fragment = app.fragments.get_or_create_open(topic_new)
    # 绑定改向目标话题（case B 已批准后）；原用户消息仍在旧话题片段。
    app.bindings.rebind_topic_from_tool_nav(TURN, topic_new)
    app.bindings.record_binding(TURN, topic_new, fragment_id=target_fragment.id)
    continuation_id = f"ans_{short_turn_id(TURN)}_e2"
    cont_key = topic_recovery.answer_key_for(TURN, user_message_id=None, operation_id=continuation_id)
    real_insert = topic_recovery._insert_normal_answer_message

    def _boom(*args, **kwargs):  # noqa: ANN001, ANN002, ANN003
        raise RuntimeError("注入：续作保存失败")

    topic_recovery._insert_normal_answer_message = _boom
    try:
        with pytest.raises(RuntimeError, match="注入：续作保存失败"):
            topic_recovery.save_normal_answer(
                app,
                topic_id=topic_new,
                turn_id=TURN,
                user_message_id=None,
                content="目标话题的新回答",
                content_type="text",
                model="fake-p3c-b",
                fragment_id=target_fragment.id,
                cross_topic_fragment=True,
                answer_key=cont_key,
            )
    finally:
        topic_recovery._insert_normal_answer_message = real_insert
    run = dict(app.conn.execute("SELECT * FROM topic_answer_runs WHERE answer_key = ?", (cont_key,)).fetchone())
    assert run["phase"] == topic_recovery.PHASE_STAGED
    assert run["staged_answer"] == "目标话题的新回答"
    rec = dict(
        app.conn.execute(
            "SELECT * FROM topic_recovery_records WHERE answer_key = ? AND status = 'pending'", (cont_key,)
        ).fetchone()
    )
    assert rec["topic_id"] == topic_new
    assert rec["failed_stage"] == "answer"
    # 原主答案身份未被续作占用。
    assert (
        app.conn.execute(
            "SELECT 1 FROM topic_answer_runs WHERE answer_key = ?",
            (topic_recovery.answer_key_for(TURN, user_message_id=user_message_id),),
        ).fetchone()
        is None
    )
    # 原用户消息仍在旧话题片段（不被移动）。
    old_frag = app.conn.execute("SELECT fragment_id FROM messages WHERE id = ?", (user_message_id,)).fetchone()[0]
    assert old_frag == fragment_old


def test_snapshot_close_failure_does_not_break_success_or_mask_errors(app, monkeypatch):
    topic_id, _fragment, user_message_id = _prepare(app)
    monkeypatch.setattr(
        "agent.services.answer_segments.mark_answer_segments_answered",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("旁路异常B")),
    )
    # 暂存行收口旁路抛异常：正式保存仍然成功（消息已写入，异常不向外传）。
    saved = topic_recovery.save_normal_answer(
        app,
        topic_id=topic_id,
        turn_id=TURN,
        user_message_id=user_message_id,
        content="正文",
        content_type="text",
        model="fake-p3c-b",
    )
    assert saved["created"] is True
    assert len(_assistant_rows(app)) == 1
    # 原始保存异常仍照原样抛出（不被旁路影响）。
    monkeypatch.setattr(
        topic_recovery,
        "_insert_normal_answer_message",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("原异常A")),
    )
    with pytest.raises(RuntimeError, match="原异常A"):
        topic_recovery.save_normal_answer(
            app,
            topic_id=topic_id,
            turn_id=TURN,
            user_message_id=user_message_id,
            content="第二份正文",
            content_type="text",
            model="fake-p3c-b",
            answer_key="key_injected_failure",
        )


# ── 4. orchestrator.persist()：多段落 → 一条逻辑消息；续作答案归属 ──────


async def test_orchestrator_persist_saves_multi_segment_answer_as_one_message(app):
    topic_id, fragment_id, user_message_id = _prepare(app)
    ctx = _ctx(TURN, user_message_id)
    ctx.bound_topic = topic_id
    ctx.bound_fragment_id = fragment_id
    ctx.current_topic = topic_id
    answer = _answer("第一段正式正文", "第二段正式正文", topic_id=topic_id)
    result = SimpleNamespace(
        final_content=answer["content"],
        final_answer_id=answer["segments"][-1]["segment_id"],
        final_delivery_status="complete",
        formal_answer=True,
        paused_for_questions=False,
        delivery_body_suppressed=False,
        verification=None,
        final_annotation=None,
        answers=[answer],
        segments=list(answer["segments"]),
    )
    orch = TurnOrchestrator(app)
    final_topic = await orch.persist(ctx, SimpleNamespace(model="fake-p3c-b"), _Plan(topic=topic_id), result)
    assert final_topic == topic_id
    rows = _assistant_rows(app)
    assert len(rows) == 1, "多段落属于同一个逻辑答案 → 只有一条 assistant 消息"
    assert rows[0]["content"] == "第一段正式正文\n\n第二段正式正文"
    assert rows[0]["answer_key"] == topic_recovery.answer_key_for(TURN, user_message_id=user_message_id)
    assert rows[0]["fragment_id"] == fragment_id
    assert ctx.final_content == "第一段正式正文\n\n第二段正式正文"
    assert ctx.final_verification is None
    assert answer["message_id"] == rows[0]["id"]
    # 暂停标记不应出现在普通完成的上下文里
    assert not getattr(ctx, "paused_for_questions", False)


async def test_orchestrator_persist_saves_primary_then_continuation_under_their_own_topics(app):
    topic_old, fragment_old, user_message_id = _prepare(app)
    topic_new = app.topics.nodes.create_topic("续作目标话题B").id
    target_fragment = app.fragments.get_or_create_open(topic_new)
    # 已批准换题（case B）：绑定改向目标话题，原用户消息仍留在旧话题片段。
    app.bindings.rebind_topic_from_tool_nav(TURN, topic_new)
    app.bindings.record_binding(TURN, topic_new, fragment_id=target_fragment.id)
    continuation_id = f"ans_{short_turn_id(TURN)}_e2"
    old_answer = _answer("旧话题先交付的回答", topic_id=topic_old)
    new_answer = _answer(
        "目标话题续作的回答", answer_id=continuation_id, topic_id=topic_new, epoch=2
    )
    new_answer["parent_answer_id"] = PRIMARY
    new_answer["from_topic_id"] = topic_old
    ctx = _ctx(TURN, user_message_id)
    ctx.bound_topic = topic_new
    ctx.bound_fragment_id = target_fragment.id
    ctx.current_topic = topic_new
    ctx.answer_id = continuation_id
    ctx.delivery_epoch = 2
    ctx.topic_application_continuation = {
        "from_topic": topic_old,
        "source_answer_id": PRIMARY,
        "parent_answer_id": PRIMARY,
        "answer_id": continuation_id,
        "delivery_epoch": 2,
        "target_topic": topic_new,
        "fragment_id": target_fragment.id,
    }
    result = SimpleNamespace(
        final_content=new_answer["content"],
        final_answer_id=new_answer["segments"][-1]["segment_id"],
        final_delivery_status="complete",
        formal_answer=True,
        paused_for_questions=False,
        delivery_body_suppressed=False,
        verification=None,
        final_annotation=None,
        answers=[old_answer, new_answer],
        segments=list(old_answer["segments"]) + list(new_answer["segments"]),
    )
    orch = TurnOrchestrator(app)
    final_topic = await orch.persist(ctx, SimpleNamespace(model="fake-p3c-b"), _Plan(topic=topic_old), result)
    assert final_topic == topic_new
    rows = _assistant_rows(app)
    assert len(rows) == 2
    by_key = {row["answer_key"]: row for row in rows}
    primary_key = topic_recovery.answer_key_for(TURN, user_message_id=user_message_id)
    cont_key = topic_recovery.answer_key_for(TURN, user_message_id=None, operation_id=continuation_id)
    assert set(by_key) == {primary_key, cont_key}
    # 旧答案留在旧话题 / 旧片段；新答案属于目标话题 / 目标片段（旧用户消息未搬动）。
    assert by_key[primary_key]["fragment_id"] == fragment_old
    assert by_key[primary_key]["content"] == "旧话题先交付的回答"
    assert by_key[cont_key]["fragment_id"] == target_fragment.id
    assert by_key[cont_key]["content"] == "目标话题续作的回答"
    old_frag = app.conn.execute("SELECT fragment_id FROM messages WHERE id = ?", (user_message_id,)).fetchone()[0]
    assert old_frag == fragment_old
    # 目标话题里没有旧回答 / 原提问的副本：目标片段的全部消息只有这一条新回答。
    target_rows = app.conn.execute(
        "SELECT role, content FROM messages WHERE fragment_id = ?", (target_fragment.id,)
    ).fetchall()
    assert [(r["role"], r["content"]) for r in target_rows] == [("assistant", "目标话题续作的回答")]
    assert ctx.final_content == "目标话题续作的回答"
    assert ctx.position_fragment_id == target_fragment.id
    # 再次 persist（同轮幂等重放）：复用既有 message id，不新增。
    again = await orch.persist(ctx, SimpleNamespace(model="fake-p3c-b"), _Plan(topic=topic_old), result)
    assert again == topic_new
    assert len(_assistant_rows(app)) == 2
