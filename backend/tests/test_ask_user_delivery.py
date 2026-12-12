# -*- coding: utf-8 -*-
"""B 定向测试：规划交付限制（正文不发布 / 不落库）与聊天绑定不再自动续作。

口径（契约 docs/ask-user-contract-20261212.md §7）：

* 规划轮（board_delivery=="plan"）成功提问 / 成功提案 → 正文丢弃；
  正式发布（loop 的 ASSISTANT / final_content）与消息持久化（orchestrator.persist）
  **两处同时抑制**，刷新历史也读不到正文；
* 聊天绑定不再把板上普通聊天自动续作到 waiting 提交（旧 board_waiting 只读兼容）；
  交付方式读 board_submissions.delivery_kind（不是提交内容 JSON 的 delivery 列）。

只跑本文件：cd backend && uv run --frozen pytest tests/test_ask_user_delivery.py -q
"""

from __future__ import annotations

import sqlite3
from types import SimpleNamespace

import pytest

from agent.api.bus import EventBus
from agent.config import Settings
from agent.interactive import submission
from agent.interactive import records as interactive_records
from agent.services.app import AppContext
from agent.services.turn_orchestrator import TurnOrchestrator, _Plan

from test_p3_a_support import BOARD, add_submission, make_board, migrated_conn


def _ensure_delivery_kind(conn: sqlite3.Connection) -> None:
    """在测试库里模拟迁移 89 的 delivery_kind 列（A 的分支就位前也能跑）。

    生产迁移由 A 负责；这里只补同名列与同一个默认值，不改任何历史列。
    """
    try:
        conn.execute(
            "ALTER TABLE board_submissions ADD COLUMN delivery_kind TEXT NOT NULL"
            " DEFAULT 'plan'"
        )
    except sqlite3.OperationalError:
        pass


# ---------------------------------------------------------------------------
# 聊天绑定：不再自动续作 waiting 提交
# ---------------------------------------------------------------------------


def test_chat_binding_does_not_auto_resume_waiting_submission(tmp_path):
    conn = migrated_conn(tmp_path)
    try:
        _ensure_delivery_kind(conn)
        make_board(conn)
        sid = add_submission(conn)
        submission.bind_submission_turn(
            conn,
            submission_id=sid,
            turn_id="turn_first",
            resume_state={"topicId": "topic-original", "kind": "submission"},
        )
        waiting = submission.record_waiting(
            conn, board_id=BOARD, submission_id=sid, question="哪一张卡片？"
        )
        # 板上普通聊天（只带 boardId）：不再自动接续 waiting 提交
        binding = submission.resolve_chat_binding(
            conn, mode="interactive", board_id=BOARD, current_topic="topic-current"
        )
        assert binding["submissionId"] == ""
        assert binding["resume"] is False
        assert binding["delivery"] == "chat"
        assert binding["topicId"] == "topic-current"
        assert binding["resolvedQuestionIds"] == ()
        # waiting 视图仍然可读（旧记录只读兼容，供前端展示）
        assert binding["waiting"]["waiting"] is True
        assert waiting["id"] in binding["waiting"]["questionIds"]
        # 显式带 submissionId 仍是续作，并读提交的 delivery_kind
        conn.execute(
            "UPDATE board_submissions SET delivery_kind = 'plan' WHERE id = ?", (sid,)
        )
        explicit = submission.resolve_chat_binding(
            conn, mode="interactive", board_id=BOARD, submission_id=sid
        )
        assert explicit["submissionId"] == sid
        assert explicit["resume"] is True
        assert explicit["delivery"] == "plan"
    finally:
        conn.close()


def test_submission_delivery_kind_defaults_to_plan_without_column():
    # 迁移未应用的旧库（没有 delivery_kind 列）：按 plan 兜底，绝不读 delivery 列。
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    try:
        conn.execute(
            "CREATE TABLE board_submissions (id TEXT PRIMARY KEY, delivery TEXT)"
        )
        conn.execute(
            "INSERT INTO board_submissions (id, delivery) VALUES ('sub_1', '{}')"
        )
        assert submission.submission_delivery_kind(conn, "sub_1") == "plan"
        assert submission.submission_delivery_kind(conn, "sub_missing") == "plan"
        assert submission.submission_delivery_kind(conn, "") == "plan"
    finally:
        conn.close()


def test_record_submission_writes_delivery_kind_plan(tmp_path):
    conn = migrated_conn(tmp_path)
    try:
        _ensure_delivery_kind(conn)
        make_board(conn)
        submission._record_submission(
            conn,
            submission_id="sub_delivery_kind",
            board_id=BOARD,
            seq=1,
            status="succeeded",
            before={},
            after={},
            visible={},
            expressions=[],
            baseline={},
            delivery={},
            content_hash="x",
            error=None,
        )
        row = conn.execute(
            "SELECT delivery_kind, delivery FROM board_submissions WHERE id = ?",
            ("sub_delivery_kind",),
        ).fetchone()
        assert row["delivery_kind"] == "plan"
        # delivery 列仍是提交内容 JSON（这里空对象），没有被当成交付方式改写
        assert row["delivery"] == "{}"
        assert submission.submission_delivery_kind(conn, "sub_delivery_kind") == "plan"
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 持久化抑制：暂停 / 规划交付丢弃的正文不落库（刷新历史读不到）
# ---------------------------------------------------------------------------


class _Trace:
    def __init__(self) -> None:
        self.writes: list[tuple] = []

    def write(self, key, value) -> None:  # noqa: ANN001
        self.writes.append((key, value))


@pytest.fixture()
def app_ctx(db_conn, tmp_path):
    return AppContext(Settings(data_dir=tmp_path), db_conn, EventBus())


def _ctx(turn_id: str) -> SimpleNamespace:
    return SimpleNamespace(
        turn_id=turn_id,
        user_message_id=None,
        bound_topic="topic_1",
        bound_fragment_id=None,
        mode="interactive",
        trace=_Trace(),
    )


async def _persist(app_ctx, ctx, result):
    orchestrator = TurnOrchestrator(app_ctx)
    adapter = SimpleNamespace(model="fake-model")
    plan = _Plan(topic="topic_1")
    return await orchestrator.persist(ctx, adapter, plan, result)


def _assistant_rows(app_ctx, turn_id: str) -> int:
    row = app_ctx.conn.execute(
        "SELECT COUNT(*) AS n FROM messages WHERE turn_id = ? AND role = 'assistant'",
        (turn_id,),
    ).fetchone()
    return int(row["n"] or 0)


async def test_persist_skips_paused_question_turn(app_ctx):
    ctx = _ctx("turn_paused")
    result = SimpleNamespace(
        final_content="这段正文不能落库",
        formal_answer=False,
        paused_for_questions=True,
        delivery_body_suppressed=False,
        verification=None,
    )

    await _persist(app_ctx, ctx, result)

    assert _assistant_rows(app_ctx, "turn_paused") == 0
    assert ("messages", "question_paused") in ctx.trace.writes


async def test_persist_skips_suppressed_plan_body(app_ctx):
    ctx = _ctx("turn_suppressed")
    result = SimpleNamespace(
        final_content="规划轮的正文不能落库",
        formal_answer=False,
        paused_for_questions=False,
        delivery_body_suppressed=True,
        verification=None,
    )

    await _persist(app_ctx, ctx, result)

    assert _assistant_rows(app_ctx, "turn_suppressed") == 0
    assert ("messages", "delivery_body_suppressed") in ctx.trace.writes


def test_question_resume_kind_is_a_program_message_kind():
    facts = interactive_records.turn_message_facts(
        interactive_records.KIND_QUESTION_RESUME
    )
    assert facts["message_kind"] == "question_resume"
    assert facts["message_label"] == "问答续作"
    assert facts["message_display"]
