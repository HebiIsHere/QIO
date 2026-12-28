"""统一提问 · 存储与状态机（A / 契约 §2 §3 §4）。

覆盖点：

* 建组：题型校验、稳定 id、waiting 落库、public() 不暴露服务端内部字段；
* 答案：整组校验（逐题错误）、幂等重放、answered/declined 冲突、零写入；
* 并发：回答与拒答都以 WHERE state='waiting' 条件更新 —— 两个连接上只有一个成功；
* 续作：CAS 只放行一次、回调失败答案保留、None 回调按 turn_unavailable；
* 恢复：接管其它实例的 waiting、starting → failed/interrupted。

只跑本文件与 test_fu_w3_b01_schema.py（主智能体跑全量）。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from agent.questions import models, service, store
from agent.storage.db import connect

QUESTIONS = [
    {"kind": "text", "prompt": "活动叫什么名字？", "placeholder": "例如：春日市集"},
    {
        "kind": "choice",
        "prompt": "想要什么风格？",
        "options": [{"label": "清新"}, {"label": "热闹"}],
    },
]

ANSWERS = [
    {"questionId": "q1", "text": "春日市集"},
    {"questionId": "q2", "optionIds": ["o2"]},
]


def _create(conn: sqlite3.Connection, **overrides):
    payload = {
        "instance_id": "inst_a",
        "turn_id": "turn_1",
        "topic_id": "topic_1",
        "mode": "normal",
        "delivery": "chat",
        "origin_message": "帮我办一场活动",
        "intro": "先确认两件事",
        "questions": QUESTIONS,
    }
    payload.update(overrides)
    return service.create_group(conn, **payload)


def _group_id(public: dict) -> str:
    return public["questionGroupId"]


def _second_connection(conn: sqlite3.Connection) -> sqlite3.Connection:
    """同一个库文件的第二个连接（模拟并发请求各自持有连接）。"""
    path = conn.execute("PRAGMA database_list").fetchone()[2]
    return connect(Path(path))


def _starter(calls: list, *, ok: bool = True, turn_id: str = "turn_resume_1", code: str = "", reason: str = ""):
    def start(group):
        calls.append(group.group_id)
        return {
            "ok": ok,
            "turnId": turn_id if ok else "",
            "state": "started" if ok else "failed",
            "code": code,
            "reason": reason,
            "retryable": not ok,
        }

    return start


# ---------------------------------------------------------------------------
# 建组
# ---------------------------------------------------------------------------


def test_create_group_writes_waiting_row_with_stable_ids(db_conn: sqlite3.Connection):
    public = _create(db_conn)

    assert public["state"] == models.GROUP_WAITING
    assert public["questionGroupId"].startswith("qgrp_")
    assert public["turnId"] == "turn_1"
    assert public["mode"] == "normal" and public["delivery"] == "chat"
    assert [q["questionId"] for q in public["questions"]] == ["q1", "q2"]
    assert public["questions"][0]["kind"] == "text"
    assert [o["optionId"] for o in public["questions"][1]["options"]] == ["o1", "o2"]
    assert public["intro"] == "先确认两件事"
    # 服务端内部字段绝不出现在 API 形状里
    assert "instanceId" not in public and "originMessage" not in public

    stored = service.get_group(db_conn, public["questionGroupId"])
    assert stored is not None
    assert stored.origin_message == "帮我办一场活动"
    assert stored.instance_id == "inst_a"
    assert stored.questions[1].options[1].label == "热闹"


def test_create_group_rejects_invalid_questions_without_writing(db_conn: sqlite3.Connection):
    before = db_conn.execute("SELECT COUNT(*) AS n FROM question_groups").fetchone()["n"]

    with pytest.raises(models.QuestionValidationError) as empty:
        _create(db_conn, questions=[])
    assert empty.value.code == models.CODE_QUESTION_INVALID

    with pytest.raises(models.QuestionValidationError) as choice:
        _create(
            db_conn,
            questions=[{"kind": "choice", "prompt": "只有一项", "options": [{"label": "唯一"}]}],
        )
    assert choice.value.code == models.CODE_QUESTION_INVALID

    with pytest.raises(models.QuestionValidationError):
        _create(db_conn, delivery="execute")  # 问句组只有 chat / plan

    after = db_conn.execute("SELECT COUNT(*) AS n FROM question_groups").fetchone()["n"]
    assert after == before, "校验失败必须零写入"


# ---------------------------------------------------------------------------
# 答案：校验 / 保存 / 幂等 / 冲突
# ---------------------------------------------------------------------------


def test_invalid_answers_keep_group_waiting_and_write_nothing(db_conn: sqlite3.Connection):
    group_id = _group_id(_create(db_conn))

    with pytest.raises(models.QuestionValidationError) as excinfo:
        service.submit_answers(
            db_conn,
            group_id,
            answers=[{"questionId": "q1", "text": "春日市集"}],  # 少答 q2
            request_id="req-1",
            start_continuation=None,
        )
    assert excinfo.value.code == service.CODE_ANSWER_INVALID
    assert excinfo.value.errors[0]["questionId"] == "q2"
    assert excinfo.value.errors[0]["code"] == models.CODE_ANSWER_MISSING
    assert set(excinfo.value.errors[0]) == {"questionId", "code", "message"}

    group = service.get_group(db_conn, group_id)
    assert group is not None and group.state == models.GROUP_WAITING
    assert group.answers == []
    assert group.answer_request_id == ""


def test_submit_answers_saves_group_and_starts_continuation_once(db_conn: sqlite3.Connection):
    group_id = _group_id(_create(db_conn))
    calls: list[str] = []

    result = service.submit_answers(
        db_conn,
        group_id,
        answers=ANSWERS,
        request_id="req-1",
        start_continuation=_starter(calls),
    )

    assert result["ok"] is True and result["state"] == "answered" and result["replayed"] is False
    assert result["continuation"]["state"] == "started"
    assert result["continuation"]["turnId"] == "turn_resume_1"
    assert calls == [group_id]

    stored = service.get_group(db_conn, group_id)
    assert stored is not None
    assert stored.state == models.GROUP_ANSWERED
    assert stored.answer_request_id == "req-1"
    assert stored.answers[0].text == "春日市集"
    assert stored.answers[1].option_ids == ["o2"]
    assert stored.continuation_state == models.CONTINUATION_STARTED
    assert stored.continuation_turn_id == "turn_resume_1"
    assert stored.answered_at

    # 已保存的答案不会因为续作而丢
    assert result["group"]["answers"] == [
        {"questionId": "q1", "text": "春日市集"},
        {"questionId": "q2", "optionIds": ["o2"]},
    ]


def test_same_request_id_replays_first_result_without_revalidating(db_conn: sqlite3.Connection):
    group_id = _group_id(_create(db_conn))
    calls: list[str] = []
    first = service.submit_answers(
        db_conn, group_id, answers=ANSWERS, request_id="req-1", start_continuation=_starter(calls)
    )

    # 同一 requestId 重放：答案内容可以是任何东西（不再校验），续作也不会再启动一次
    replay = service.submit_answers(
        db_conn,
        group_id,
        answers=[],
        request_id="req-1",
        start_continuation=_starter(calls),
    )

    assert replay["replayed"] is True
    assert replay["state"] == "answered"
    assert replay["continuation"]["state"] == first["continuation"]["state"]
    assert replay["continuation"]["turnId"] == "turn_resume_1"
    assert calls == [group_id], "重放不得重复启动续作"
    assert replay["group"]["answers"] == first["group"]["answers"]


def test_answered_group_rejects_other_request_id_and_keeps_answers(db_conn: sqlite3.Connection):
    group_id = _group_id(_create(db_conn))
    service.submit_answers(
        db_conn, group_id, answers=ANSWERS, request_id="req-1", start_continuation=None
    )

    with pytest.raises(service.QuestionStateError) as excinfo:
        service.submit_answers(
            db_conn,
            group_id,
            answers=[{"questionId": "q1", "text": "改主意了"}, {"questionId": "q2", "optionIds": ["o1"]}],
            request_id="req-2",
            start_continuation=None,
        )
    assert excinfo.value.code == models.CODE_QUESTION_ALREADY_ANSWERED
    assert excinfo.value.group is not None and excinfo.value.group.state == models.GROUP_ANSWERED

    stored = service.get_group(db_conn, group_id)
    assert stored is not None
    assert stored.answers[0].text == "春日市集", "已保存的答案绝不能被后到的请求覆盖"


def test_declined_group_rejects_late_answer(db_conn: sqlite3.Connection):
    group_id = _group_id(_create(db_conn))
    service.decline_group(db_conn, group_id, request_id="decl-1")

    with pytest.raises(service.QuestionStateError) as excinfo:
        service.submit_answers(
            db_conn, group_id, answers=ANSWERS, request_id="req-1", start_continuation=None
        )
    assert excinfo.value.code == models.CODE_QUESTION_DECLINED
    stored = service.get_group(db_conn, group_id)
    assert stored is not None and stored.state == models.GROUP_DECLINED
    assert stored.answers == []


# ---------------------------------------------------------------------------
# 拒答
# ---------------------------------------------------------------------------


def test_decline_is_idempotent_and_replay_is_reported(db_conn: sqlite3.Connection):
    group_id = _group_id(_create(db_conn))

    first = service.decline_group(db_conn, group_id, request_id="decl-1")
    assert first["state"] == models.GROUP_DECLINED and first["replayed"] is False

    replay = service.decline_group(db_conn, group_id, request_id="decl-1")
    assert replay["state"] == models.GROUP_DECLINED and replay["replayed"] is True

    # 终态本身是幂等的：换一个 requestId 再来一次也不会报错、不会改库；
    # 这一次调用没有改变状态，因此同样按重放返回。
    again = service.decline_group(db_conn, group_id, request_id="decl-2")
    assert again["state"] == models.GROUP_DECLINED and again["replayed"] is True

    stored = service.get_group(db_conn, group_id)
    assert stored is not None and stored.decline_request_id == "decl-1"
    assert stored.declined_at


def test_decline_after_answer_conflicts(db_conn: sqlite3.Connection):
    group_id = _group_id(_create(db_conn))
    service.submit_answers(
        db_conn, group_id, answers=ANSWERS, request_id="req-1", start_continuation=None
    )

    with pytest.raises(service.QuestionStateError) as excinfo:
        service.decline_group(db_conn, group_id, request_id="decl-1")
    assert excinfo.value.code == models.CODE_QUESTION_ALREADY_ANSWERED


def test_unknown_group_is_question_not_found(db_conn: sqlite3.Connection):
    with pytest.raises(service.QuestionStateError) as excinfo:
        service.submit_answers(
            db_conn, "qgrp_nope", answers=ANSWERS, request_id="req-1", start_continuation=None
        )
    assert excinfo.value.code == models.CODE_QUESTION_NOT_FOUND

    with pytest.raises(service.QuestionStateError) as decline:
        service.decline_group(db_conn, "qgrp_nope", request_id="decl-1")
    assert decline.value.code == models.CODE_QUESTION_NOT_FOUND


# ---------------------------------------------------------------------------
# 并发：回答 vs 拒答（两个连接，条件更新只有一个能成功）
# ---------------------------------------------------------------------------


def test_answer_and_decline_race_only_one_wins(db_conn: sqlite3.Connection):
    """两个真实连接上，waiting → answered / declined 的条件更新只有一个 rowcount=1。"""
    group_id = _group_id(_create(db_conn))
    other = _second_connection(db_conn)
    try:
        answered = store.mark_answered(
            db_conn,
            group_id,
            answers=[models.AnswerItem(question_id="q1", text="A"), models.AnswerItem(question_id="q2", option_ids=["o1"])],
            request_id="req-race",
            now="2026-12-12T00:00:00+00:00",
        )
        declined = store.mark_declined(
            other, group_id, request_id="decl-race", now="2026-12-12T00:00:01+00:00"
        )
        assert (answered, declined) == (True, False), "同一组只能有一个状态迁移成功"

        # 输的一方走服务层：按库里真实状态回 409，不覆盖答案
        with pytest.raises(service.QuestionStateError) as excinfo:
            service.decline_group(db_conn, group_id, request_id="decl-race-2")
        assert excinfo.value.code == models.CODE_QUESTION_ALREADY_ANSWERED

        stored = service.get_group(db_conn, group_id)
        assert stored is not None
        assert stored.state == models.GROUP_ANSWERED
        assert [answer.question_id for answer in stored.answers] == ["q1", "q2"]
        assert stored.decline_request_id == ""
    finally:
        other.close()


def test_decline_first_then_answer_is_rejected_and_answers_stay_empty(db_conn: sqlite3.Connection):
    group_id = _group_id(_create(db_conn))
    other = _second_connection(db_conn)
    try:
        assert store.mark_declined(
            other, group_id, request_id="decl-race", now="2026-12-12T00:00:00+00:00"
        )
        assert (
            store.mark_answered(
                db_conn,
                group_id,
                answers=[models.AnswerItem(question_id="q1", text="迟到")],
                request_id="req-race",
                now="2026-12-12T00:00:01+00:00",
            )
            is False
        )
        with pytest.raises(service.QuestionStateError) as excinfo:
            service.submit_answers(
                db_conn, group_id, answers=ANSWERS, request_id="req-race", start_continuation=None
            )
        assert excinfo.value.code == models.CODE_QUESTION_DECLINED

        stored = service.get_group(db_conn, group_id)
        assert stored is not None and stored.state == models.GROUP_DECLINED
        assert stored.answers == []
    finally:
        other.close()


# ---------------------------------------------------------------------------
# 续作：CAS 只放行一次 / 失败保留答案 / 可重试
# ---------------------------------------------------------------------------


def test_continuation_cas_only_releases_once(db_conn: sqlite3.Connection):
    group_id = _group_id(_create(db_conn))
    service.submit_answers(
        db_conn, group_id, answers=ANSWERS, request_id="req-1", start_continuation=None
    )

    moment = "2026-12-12T00:00:00+00:00"
    # 答案保存时已经 failed（没有 starter）→ 第一次抢占成功，之后谁也抢不到
    assert store.claim_continuation(db_conn, group_id, now=moment) is True
    assert store.claim_continuation(db_conn, group_id, now=moment) is False
    assert store.claim_continuation(db_conn, group_id, now=moment) is False


def test_continuation_failure_keeps_answers_and_is_retryable(db_conn: sqlite3.Connection):
    group_id = _group_id(_create(db_conn))

    def boom(group):
        raise RuntimeError("reserve failed: db down")

    result = service.submit_answers(
        db_conn, group_id, answers=ANSWERS, request_id="req-1", start_continuation=boom
    )
    assert result["state"] == "answered"
    assert result["continuation"]["ok"] is False
    assert result["continuation"]["state"] == models.CONTINUATION_FAILED
    assert result["continuation"]["retryable"] is True
    assert "reserve failed" in result["continuation"]["reason"]

    stored = service.get_group(db_conn, group_id)
    assert stored is not None
    assert stored.state == models.GROUP_ANSWERED
    assert stored.answers[0].text == "春日市集", "续作失败不得回滚已保存的答案"
    assert stored.continuation_state == models.CONTINUATION_FAILED
    assert stored.can_retry_continuation() is True

    calls: list[str] = []
    retried = service.retry_continuation(
        db_conn,
        group_id,
        request_id="req-retry-1",
        start_continuation=_starter(calls),
    )
    assert retried["continuation"]["state"] == models.CONTINUATION_STARTED
    assert calls == [group_id]
    stored = service.get_group(db_conn, group_id)
    assert stored is not None and stored.continuation_turn_id == "turn_resume_1"


def test_retry_continuation_after_start_is_replayed_not_restarted(db_conn: sqlite3.Connection):
    group_id = _group_id(_create(db_conn))
    calls: list[str] = []
    service.submit_answers(
        db_conn, group_id, answers=ANSWERS, request_id="req-1", start_continuation=_starter(calls)
    )

    replay = service.retry_continuation(
        db_conn, group_id, request_id="req-retry-1", start_continuation=_starter(calls)
    )
    assert replay["replayed"] is True
    assert replay["continuation"]["state"] == models.CONTINUATION_STARTED
    assert replay["continuation"]["turnId"] == "turn_resume_1"
    assert calls == [group_id], "已经放行过的续作绝不重复创建"


def test_retry_continuation_requires_answered_group(db_conn: sqlite3.Connection):
    group_id = _group_id(_create(db_conn))
    with pytest.raises(service.QuestionStateError) as excinfo:
        service.retry_continuation(
            db_conn, group_id, request_id="req-retry-1", start_continuation=None
        )
    assert excinfo.value.code == models.CODE_CONTINUATION_NOT_READY


def test_declined_group_rejects_late_continuation_retry_and_survives_recover(
    db_conn: sqlite3.Connection,
):
    group_id = _group_id(_create(db_conn))
    declined = service.decline_group(db_conn, group_id, request_id="decl-1")
    revision_after_decline = declined["revision"]
    calls: list[str] = []

    with pytest.raises(service.QuestionStateError) as excinfo:
        service.retry_continuation(
            db_conn,
            group_id,
            request_id="retry-after-decline",
            start_continuation=_starter(calls),
        )
    assert excinfo.value.code == models.CODE_QUESTION_DECLINED
    assert calls == []

    # 重启恢复只接管 waiting / 可重试续作；已拒答是终态，迟到的重试仍不能续作。
    report = service.recover(db_conn, instance_id="inst_after_restart")
    assert report["interrupted"] == 0 and report["takenOver"] == 0
    with pytest.raises(service.QuestionStateError) as again:
        service.retry_continuation(
            db_conn,
            group_id,
            request_id="retry-after-restart",
            start_continuation=_starter(calls),
        )
    assert again.value.code == models.CODE_QUESTION_DECLINED

    stored = service.get_group(db_conn, group_id)
    assert stored is not None
    assert stored.state == models.GROUP_DECLINED
    assert stored.answers == [] and stored.answer_request_id == ""
    assert stored.continuation_state == models.CONTINUATION_NONE
    assert stored.continuation_turn_id == ""
    assert stored.decline_request_id == "decl-1"
    assert service.revision(db_conn) == revision_after_decline
    assert service.active_gate(db_conn, instance_id="inst_after_restart") is None
    assert service.retryable_group(db_conn, instance_id="inst_after_restart") is None
    assert calls == []


def test_missing_starter_marks_turn_unavailable(db_conn: sqlite3.Connection):
    group_id = _group_id(_create(db_conn))
    result = service.submit_answers(
        db_conn, group_id, answers=ANSWERS, request_id="req-1", start_continuation=None
    )
    assert result["continuation"]["ok"] is False
    assert result["continuation"]["code"] == service.CODE_TURN_UNAVAILABLE
    assert result["continuation"]["retryable"] is True
    stored = service.get_group(db_conn, group_id)
    assert stored is not None and stored.state == models.GROUP_ANSWERED


def test_mark_continuation_turn_writes_but_keeps_state(db_conn: sqlite3.Connection):
    group_id = _group_id(_create(db_conn))
    service.submit_answers(
        db_conn, group_id, answers=ANSWERS, request_id="req-1", start_continuation=None
    )
    assert service.mark_continuation_turn(db_conn, group_id, "turn_bound_1") is True
    stored = service.get_group(db_conn, group_id)
    assert stored is not None
    assert stored.continuation_turn_id == "turn_bound_1"
    assert stored.continuation_state == models.CONTINUATION_FAILED
    # 已经写过就不再改（同一组只认第一次绑定）
    assert service.mark_continuation_turn(db_conn, group_id, "turn_other") is False


# ---------------------------------------------------------------------------
# 读取视图 / 恢复
# ---------------------------------------------------------------------------


def test_pending_and_retryable_views(db_conn: sqlite3.Connection):
    assert service.pending_group(db_conn, instance_id="inst_a") is None
    assert service.active_gate(db_conn, instance_id="inst_a") is None

    group_id = _group_id(_create(db_conn))
    pending = service.pending_group(db_conn, instance_id="inst_a")
    assert pending is not None and pending["retryable"] is False
    assert pending["group"]["questionGroupId"] == group_id
    assert service.active_gate(db_conn, instance_id="inst_a")["questionGroupId"] == group_id
    # 其它实例看不到本实例的待答
    assert service.active_gate(db_conn, instance_id="inst_b") is None

    service.submit_answers(
        db_conn, group_id, answers=ANSWERS, request_id="req-1", start_continuation=None
    )
    assert service.active_gate(db_conn, instance_id="inst_a") is None
    retryable = service.retryable_group(db_conn, instance_id="inst_a")
    assert retryable is not None and retryable["canRetryContinuation"] is True

    pending = service.pending_group(db_conn, instance_id="inst_a")
    assert pending is not None and pending["retryable"] is True


def test_recover_takes_over_waiting_and_interrupts_starting(db_conn: sqlite3.Connection):
    waiting_id = _group_id(_create(db_conn, instance_id="inst_old", turn_id="turn_old_1"))
    starting_id = _group_id(_create(db_conn, instance_id="inst_old", turn_id="turn_old_2"))
    service.submit_answers(
        db_conn, starting_id, answers=ANSWERS, request_id="req-old", start_continuation=None
    )
    # 模拟：上一进程在 starting 中间退出（答案已保存、续作还没落终态）
    assert store.claim_continuation(db_conn, starting_id, now="2026-12-12T00:00:00+00:00")

    report = service.recover(db_conn, instance_id="inst_new")
    # 接管两个：waiting 组 + 被改成 failed 之后变成「可重试」的已答组（重试入口不能丢）
    assert report["takenOver"] == 2
    assert report["interrupted"] == 1

    waiting = service.get_group(db_conn, waiting_id)
    assert waiting is not None
    assert waiting.instance_id == "inst_new", "遗留 waiting 组必须归属到新实例，门禁才继续有效"
    assert waiting.state == models.GROUP_WAITING

    interrupted = service.get_group(db_conn, starting_id)
    assert interrupted is not None
    assert interrupted.continuation_state == models.CONTINUATION_FAILED
    assert interrupted.continuation_error == "interrupted"
    assert interrupted.answers[0].text == "春日市集", "恢复不得丢答案"
    assert interrupted.can_retry_continuation() is True

    # 幂等：再恢复一次没有新的可接管对象
    again = service.recover(db_conn, instance_id="inst_new")
    assert again["takenOver"] == 0 and again["interrupted"] == 0


def test_change_fact_is_the_same_for_group_or_public(db_conn: sqlite3.Connection):
    """事件事实只有四个字段，对象形状与 public 形状给出来必须一模一样（B 也用这份）。"""
    public = _create(db_conn)
    fact = service.change_fact(public)
    assert set(fact) == {"questionGroupId", "state", "mode", "delivery"}
    assert fact == {
        "questionGroupId": public["questionGroupId"],
        "state": models.GROUP_WAITING,
        "mode": "normal",
        "delivery": "chat",
    }
    stored = service.get_group(db_conn, public["questionGroupId"])
    assert stored is not None
    assert service.change_fact(stored) == fact


def test_revision_moves_with_state_changes(db_conn: sqlite3.Connection):
    before = service.revision(db_conn)
    group_id = _group_id(_create(db_conn))
    created = service.revision(db_conn)
    assert created > before

    service.submit_answers(
        db_conn, group_id, answers=ANSWERS, request_id="req-1", start_continuation=None
    )
    assert service.revision(db_conn) > created
