"""统一提问 · 迁移与重启恢复（A / 契约 §3）。

进程重启后的三件事：

1. 其它实例遗留的 waiting 组接管到本实例 —— 门禁与读取**继续有效**，不会因为
   重启而静默放行新消息；
2. 卡在 starting 的续作改成 failed / interrupted —— 答案保留、可重试；
3. 全新库跑完迁移就具备 question_groups / 三个索引 / board_submissions.delivery_kind。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from agent.questions import models, service, store
from agent.storage.db import connect
from agent.storage.migrate import apply_migrations, current_version, missing_objects
from agent.storage.schema import COMPENSATION_VERSION, SCHEMA_VERSION

QUESTIONS = [
    {"kind": "text", "prompt": "活动叫什么名字？"},
    {"kind": "choice", "prompt": "风格？", "options": [{"label": "清新"}, {"label": "热闹"}]},
]
ANSWERS = [
    {"questionId": "q1", "text": "春日市集"},
    {"questionId": "q2", "optionIds": ["o1"]},
]


def _create(conn: sqlite3.Connection, instance_id: str, turn_id: str) -> str:
    public = service.create_group(
        conn,
        instance_id=instance_id,
        turn_id=turn_id,
        topic_id="topic_1",
        mode="normal",
        delivery="plan",
        questions=QUESTIONS,
    )
    return public["questionGroupId"]


# ---------------------------------------------------------------------------
# 迁移对象（全新库，真实迁移）
# ---------------------------------------------------------------------------


@pytest.mark.real_migrations
def test_fresh_migration_creates_question_objects(db_conn: sqlite3.Connection):
    # 本轮新增迁移 91/92（索引 + 补偿）后版本号继续前进：断言「最新 = 补偿」，
    # 只保留下界 90（统一提问那轮的实际版本），不写死具体号。
    assert current_version(db_conn) == SCHEMA_VERSION == COMPENSATION_VERSION
    assert SCHEMA_VERSION >= 90
    assert missing_objects(db_conn) == {"tables": [], "columns": [], "indexes": []}

    columns = {row[1] for row in db_conn.execute("PRAGMA table_info(question_groups)")}
    for name in (
        "id",
        "instance_id",
        "turn_id",
        "mode",
        "delivery",
        "questions",
        "answers",
        "state",
        "answer_request_id",
        "decline_request_id",
        "continuation_turn_id",
        "continuation_state",
        "continuation_error",
        "continuation_claimed_at",
        "answered_at",
        "declined_at",
    ):
        assert name in columns, f"question_groups 缺列 {name}"

    submit_columns = {row[1] for row in db_conn.execute("PRAGMA table_info(board_submissions)")}
    assert "delivery_kind" in submit_columns, "板面提交的交付方式列必须建出来"
    # 历史 delivery 列（交付 JSON 载荷）原样保留，绝不被新语义覆盖
    assert "delivery" in submit_columns

    indexes = {
        row[0] for row in db_conn.execute("SELECT name FROM sqlite_master WHERE type='index'")
    }
    assert {
        "idx_question_groups_state",
        "idx_question_groups_turn",
        "idx_question_groups_instance",
    } <= indexes

    # 历史行拿默认值 plan：交付方式对旧数据是可解释的
    stamp = "2026-12-12T00:00:00+00:00"
    db_conn.execute(
        "INSERT INTO boards (id, title, created_at, updated_at) VALUES ('b_old', '旧板', ?, ?)",
        (stamp, stamp),
    )
    db_conn.execute(
        "INSERT INTO board_submissions (id, board_id, seq, status, delivery, created_at,"
        " client_request_id) VALUES ('s_old', 'b_old', 1, 'succeeded', '{}', ?, 'req-old')",
        (stamp,),
    )
    row = db_conn.execute(
        "SELECT delivery, delivery_kind FROM board_submissions WHERE id='s_old'"
    ).fetchone()
    assert row["delivery"] == "{}", "历史交付 JSON 必须原样保留"
    assert row["delivery_kind"] == "plan", "历史提交按「规划交付」解释"

    report = service.recover(db_conn, instance_id="qio_fresh")
    assert report["takenOver"] == 0 and report["interrupted"] == 0


# ---------------------------------------------------------------------------
# 重启：接管 waiting / 打断 starting
# ---------------------------------------------------------------------------


def test_restart_takes_over_waiting_and_gate_keeps_working(db_conn: sqlite3.Connection):
    old_instance = "qio_old_process"
    group_id = _create(db_conn, old_instance, "turn_old_1")
    # 重启前：别的实例的待答对本实例不可见（各实例只看自己的行）
    assert service.active_gate(db_conn, instance_id="qio_new_process") is None

    report = service.recover(db_conn, instance_id="qio_new_process")
    assert report["takenOver"] == 1

    gate = service.active_gate(db_conn, instance_id="qio_new_process")
    assert gate is not None and gate["questionGroupId"] == group_id
    pending = service.pending_group(db_conn, instance_id="qio_new_process")
    assert pending is not None and pending["retryable"] is False

    # 接管之后答复照常生效（门禁不会因为重启丢掉入口）
    result = service.submit_answers(
        db_conn,
        group_id,
        answers=ANSWERS,
        request_id="req-after-restart",
        start_continuation=None,
    )
    assert result["state"] == "answered"
    assert service.active_gate(db_conn, instance_id="qio_new_process") is None
    stored = service.get_group(db_conn, group_id)
    assert stored is not None
    assert stored.instance_id == "qio_new_process"
    assert stored.answers[0].text == "春日市集"


def test_restart_marks_starting_continuation_failed_and_retryable(
    db_conn: sqlite3.Connection,
):
    old_instance = "qio_old_process"
    group_id = _create(db_conn, old_instance, "turn_old_2")
    service.submit_answers(
        db_conn, group_id, answers=ANSWERS, request_id="req-old", start_continuation=None
    )
    # 模拟：旧进程抢到了续作放行权、还没落终态就退出
    assert store.claim_continuation(db_conn, group_id, now="2026-12-12T00:00:00+00:00")
    assert service.get_group(db_conn, group_id).continuation_state == models.CONTINUATION_STARTING

    report = service.recover(db_conn, instance_id="qio_new_process")
    assert report["interrupted"] == 1

    stored = service.get_group(db_conn, group_id)
    assert stored is not None
    assert stored.continuation_state == models.CONTINUATION_FAILED
    assert stored.continuation_error == "interrupted"
    assert stored.continuation_turn_id == ""
    assert stored.answers[0].text == "春日市集", "恢复不得丢答案"
    assert stored.can_retry_continuation() is True

    retryable = service.retryable_group(db_conn, instance_id="qio_new_process")
    assert retryable is not None and retryable["questionGroupId"] == group_id

    calls: list[str] = []

    def starter(group):
        calls.append(group.group_id)
        return {"ok": True, "turnId": "turn_retry_1", "state": "started", "code": "", "reason": ""}

    retried = service.retry_continuation(
        db_conn, group_id, request_id="req-retry", start_continuation=starter
    )
    assert retried["continuation"]["state"] == models.CONTINUATION_STARTED
    assert retried["continuation"]["turnId"] == "turn_retry_1"
    assert calls == [group_id]


def test_recover_is_idempotent(db_conn: sqlite3.Connection):
    _create(db_conn, "qio_a", "turn_a_1")
    _create(db_conn, "qio_b", "turn_b_1")

    first = service.recover(db_conn, instance_id="qio_c")
    assert first["takenOver"] == 2
    second = service.recover(db_conn, instance_id="qio_c")
    assert second["takenOver"] == 0 and second["interrupted"] == 0


# ---------------------------------------------------------------------------
# 旧库 / 结构缺失：只读视图按空处理，不让门禁把发送打成 500
# ---------------------------------------------------------------------------


def test_missing_question_table_is_read_as_empty(tmp_path: Path):
    conn = sqlite3.connect(str(tmp_path / "bare.db"))
    conn.row_factory = sqlite3.Row
    try:
        assert service.pending_group(conn, instance_id="qio_x") is None
        assert service.active_gate(conn, instance_id="qio_x") is None
        assert service.retryable_group(conn, instance_id="qio_x") is None
        assert service.revision(conn) == 0
        report = service.recover(conn, instance_id="qio_x")
        assert report["ok"] is False
        assert report["skipped"] == "question_groups_missing"
    finally:
        conn.close()


def test_recover_requires_instance_id(db_conn: sqlite3.Connection):
    with pytest.raises(ValueError):
        service.recover(db_conn, instance_id="")
