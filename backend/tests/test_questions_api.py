"""统一提问 · HTTP 接口与待答门禁（A / 契约 §5）。

四个路由：
* GET  /api/questions/pending
* POST /api/questions/{id}/answers
* POST /api/questions/{id}/decline
* POST /api/questions/{id}/continuation

门禁（409 question_pending，且**不创建 turn / 不准备附件 / 不写新提交**）：
* POST /api/turns、POST /api/turns/{id}/resend、POST /api/interactive/boards/{id}/submissions
不拦：回执查询、答复/拒答/续作、板面草稿读写。

模型调用一律 fake（这里根本不碰模型：被拦的请求不会进入主循环）。
"""

from __future__ import annotations

import sqlite3

import pytest
from fastapi.testclient import TestClient

from agent.api.server import create_app
from agent.config import Settings
from agent.questions import models, service

QUESTIONS = [
    {"kind": "text", "prompt": "活动叫什么名字？"},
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


@pytest.fixture()
def client(db_conn: sqlite3.Connection, settings: Settings):
    app = create_app(settings, db_conn)
    # 凭据库在测试里不碰真实系统钥匙串（与既有 API 用例同一做法）。
    from agent.credentials.store import MemoryKeyring

    app.state.ctx.credentials._kr = MemoryKeyring()
    with TestClient(app) as c:
        yield c


@pytest.fixture()
def ctx(client: TestClient):
    return client.app.state.ctx


def _create_group(client: TestClient, *, origin_message: str = "帮我办一场活动") -> str:
    ctx = client.app.state.ctx
    public = service.create_group(
        ctx.conn,
        # 门禁按**实例**查：测试必须用这个 app 的真实 instance_id 建组
        instance_id=ctx.instance_id,
        turn_id="turn_1",
        topic_id="topic_1",
        mode="normal",
        delivery="chat",
        origin_message=origin_message,
        questions=QUESTIONS,
    )
    return public["questionGroupId"]


# ---------------------------------------------------------------------------
# GET /api/questions/pending
# ---------------------------------------------------------------------------


def test_pending_is_empty_and_read_only(client: TestClient, db_conn: sqlite3.Connection):
    before = service.revision(db_conn)
    resp = client.get("/api/questions/pending")
    assert resp.status_code == 200
    body = resp.json()
    assert body == {"ok": True, "pending": None, "retryable": None, "revision": before}


def test_pending_returns_waiting_group_without_internal_fields(
    client: TestClient, db_conn: sqlite3.Connection
):
    group_id = _create_group(client, origin_message="绝密原文不许出现在接口里")
    body = client.get("/api/questions/pending").json()

    assert body["ok"] is True
    pending = body["pending"]
    assert pending["questionGroupId"] == group_id
    assert pending["state"] == models.GROUP_WAITING
    assert pending["mode"] == "normal" and pending["delivery"] == "chat"
    assert [q["questionId"] for q in pending["questions"]] == ["q1", "q2"]
    assert body["retryable"] is None
    raw = client.get("/api/questions/pending").text
    assert "绝密原文" not in raw, "origin_message 属于服务端内部事实，绝不出现在响应里"
    assert client.app.state.ctx.instance_id not in raw, "instance_id 属于服务端内部事实，绝不出现在响应里"
    assert "originMessage" not in raw and "instanceId" not in raw


# ---------------------------------------------------------------------------
# POST /api/questions/{id}/answers
# ---------------------------------------------------------------------------


def test_answer_saves_group_and_reports_continuation(client: TestClient, ctx, db_conn):
    group_id = _create_group(client)
    # 没有 B 的续作宿主方法：答案照样保存，续作如实返回失败 + 可重试。
    # 集成后宿主方法真实存在（B 已实现），这里显式置空，保持本用例「宿主不可用」口径。
    setattr(ctx, "start_question_continuation", None)
    assert getattr(ctx, "start_question_continuation", None) is None

    resp = client.post(
        f"/api/questions/{group_id}/answers",
        json={"requestId": "req-1", "answers": ANSWERS},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True
    assert body["state"] == "answered"
    assert body["replayed"] is False
    assert body["questionGroupId"] == group_id
    assert body["continuation"]["ok"] is False
    assert body["continuation"]["state"] == models.CONTINUATION_FAILED
    assert body["continuation"]["code"] == "turn_unavailable"
    assert body["continuation"]["retryable"] is True
    assert body["group"]["answers"] == [
        {"questionId": "q1", "text": "春日市集"},
        {"questionId": "q2", "optionIds": ["o2"]},
    ]
    assert body["group"]["canRetryContinuation"] is True

    # 待答解除：门禁不再生效
    assert client.get("/api/questions/pending").json()["pending"] is None


def test_answer_replay_returns_first_result(client: TestClient, db_conn):
    group_id = _create_group(client)
    first = client.post(
        f"/api/questions/{group_id}/answers",
        json={"requestId": "req-1", "answers": ANSWERS},
    )
    assert first.status_code == 200

    replay = client.post(
        f"/api/questions/{group_id}/answers",
        json={"requestId": "req-1", "answers": []},  # 重放不重新校验
    )
    assert replay.status_code == 200, replay.text
    body = replay.json()
    assert body["replayed"] is True
    assert body["state"] == "answered"
    assert body["continuation"]["turnId"] == first.json()["continuation"]["turnId"]
    assert body["group"]["answers"] == first.json()["group"]["answers"]


def test_answer_on_answered_group_is_409(client: TestClient, db_conn):
    group_id = _create_group(client)
    client.post(
        f"/api/questions/{group_id}/answers",
        json={"requestId": "req-1", "answers": ANSWERS},
    )

    resp = client.post(
        f"/api/questions/{group_id}/answers",
        json={"requestId": "req-2", "answers": ANSWERS},
    )
    assert resp.status_code == 409
    detail = resp.json()["detail"]
    assert detail["error"] == "question_already_answered"
    assert detail["state"] == "answered"
    assert detail["questionGroupId"] == group_id


def test_invalid_answers_are_400_with_zero_write(client: TestClient, db_conn):
    group_id = _create_group(client)

    resp = client.post(
        f"/api/questions/{group_id}/answers",
        json={"requestId": "req-1", "answers": [{"questionId": "q1", "text": "只有一个"}]},
    )
    assert resp.status_code == 400, resp.text
    detail = resp.json()["detail"]
    assert detail["error"] == "answer_invalid"
    assert detail["errors"][0]["questionId"] == "q2"
    assert detail["errors"][0]["code"] == models.CODE_ANSWER_MISSING

    pending = client.get("/api/questions/pending").json()["pending"]
    assert pending is not None and pending["state"] == "waiting"
    assert pending["answers"] == []


def test_answer_unknown_group_is_404(client: TestClient):
    resp = client.post(
        "/api/questions/qgrp_missing/answers",
        json={"requestId": "req-1", "answers": ANSWERS},
    )
    assert resp.status_code == 404
    assert resp.json()["detail"]["error"] == "question_not_found"


# ---------------------------------------------------------------------------
# POST /api/questions/{id}/decline
# ---------------------------------------------------------------------------


def test_decline_is_idempotent_and_unblocks(client: TestClient, db_conn):
    group_id = _create_group(client)

    first = client.post(f"/api/questions/{group_id}/decline", json={"requestId": "decl-1"})
    assert first.status_code == 200, first.text
    assert first.json()["state"] == "declined"
    assert first.json()["replayed"] is False

    replay = client.post(f"/api/questions/{group_id}/decline", json={"requestId": "decl-1"})
    assert replay.status_code == 200
    assert replay.json()["replayed"] is True

    assert client.get("/api/questions/pending").json()["pending"] is None


def test_decline_after_answer_is_409(client: TestClient, db_conn):
    group_id = _create_group(client)
    client.post(
        f"/api/questions/{group_id}/answers",
        json={"requestId": "req-1", "answers": ANSWERS},
    )

    resp = client.post(f"/api/questions/{group_id}/decline", json={"requestId": "decl-1"})
    assert resp.status_code == 409
    assert resp.json()["detail"]["error"] == "question_already_answered"


# ---------------------------------------------------------------------------
# POST /api/questions/{id}/continuation
# ---------------------------------------------------------------------------


def test_continuation_retry_starts_the_reserved_turn(client: TestClient, ctx, db_conn):
    group_id = _create_group(client)
    # 集成后宿主方法真实存在：先置空让「回答」不启动续作（续作保持可重试），
    # 再装回替身验证 continuation 重试入口确实放行一次。
    setattr(ctx, "start_question_continuation", None)
    client.post(
        f"/api/questions/{group_id}/answers",
        json={"requestId": "req-1", "answers": ANSWERS},
    )
    calls: list[str] = []

    def starter(group):
        calls.append(group.group_id)
        return {
            "ok": True,
            "turnId": "turn_resume_1",
            "state": "started",
            "code": "",
            "reason": "",
            "retryable": False,
        }

    setattr(ctx, "start_question_continuation", starter)
    try:
        resp = client.post(
            f"/api/questions/{group_id}/continuation", json={"requestId": "retry-1"}
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        # 契约 §5：响应同 answers 的 continuation 段
        assert body["ok"] is True and body["state"] == "started"
        assert body["turnId"] == "turn_resume_1"
        assert body["continuation"]["state"] == "started"
        assert body["group"]["continuation"]["turnId"] == "turn_resume_1"
        assert body["group"]["canRetryContinuation"] is False
        assert calls == [group_id]

        again = client.post(
            f"/api/questions/{group_id}/continuation", json={"requestId": "retry-2"}
        )
        assert again.status_code == 200
        assert again.json()["replayed"] is True
        assert calls == [group_id], "已经放行的续作不得重复创建"
    finally:
        delattr(ctx, "start_question_continuation")


def test_continuation_before_answer_is_409(client: TestClient, db_conn):
    group_id = _create_group(client)
    resp = client.post(f"/api/questions/{group_id}/continuation", json={"requestId": "retry-1"})
    assert resp.status_code == 409
    assert resp.json()["detail"]["error"] == "continuation_not_ready"


# ---------------------------------------------------------------------------
# 门禁：/api/turns
# ---------------------------------------------------------------------------


def test_turn_send_is_blocked_and_creates_no_turn(client: TestClient, db_conn):
    group_id = _create_group(client)

    resp = client.post(
        "/api/turns",
        json={"message": "继续做吧", "client_request_id": "req-blocked-1"},
    )
    assert resp.status_code == 409, resp.text
    detail = resp.json()["detail"]
    assert detail["error"] == "question_pending"
    assert detail["questionGroupId"] == group_id
    assert detail["pending"] is True
    assert [q["questionId"] for q in detail["questions"]] == ["q1", "q2"]
    assert "有一组问题等待回答" in detail["reason"]

    # **证明没有创建 turn**：按请求身份查不到，TurnManager 里也没有这条请求
    assert client.get("/api/turns/by-request/req-blocked-1").status_code == 404
    assert ctx_lookup(client, "req-blocked-1") is None


def ctx_lookup(client: TestClient, request_id: str):
    return client.app.state.ctx.turns.lookup_request(request_id)


def test_turn_send_works_again_after_decline(client: TestClient, db_conn):
    group_id = _create_group(client)
    client.post(f"/api/questions/{group_id}/decline", json={"requestId": "decl-1"})

    resp = client.post(
        "/api/turns", json={"message": "继续做吧", "client_request_id": "req-after-1"}
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["accepted"] is True
    client.post(f"/api/turns/{resp.json()['turn_id']}/cancel")


def test_turn_send_works_again_after_answer(client: TestClient, db_conn):
    group_id = _create_group(client)
    client.post(
        f"/api/questions/{group_id}/answers",
        json={"requestId": "req-1", "answers": ANSWERS},
    )

    resp = client.post(
        "/api/turns", json={"message": "继续做吧", "client_request_id": "req-after-2"}
    )
    assert resp.status_code == 200, resp.text
    client.post(f"/api/turns/{resp.json()['turn_id']}/cancel")


# ---------------------------------------------------------------------------
# 门禁：resend / 板面提交（以及不拦的入口）
# ---------------------------------------------------------------------------


def test_resend_is_blocked_without_consuming_the_claim(client: TestClient, db_conn):
    stamp = "2026-12-12T00:00:00+00:00"
    db_conn.execute(
        "INSERT INTO turn_journal (turn_id, message, topic_id, notify, status, created_at, updated_at)"
        " VALUES (?, ?, NULL, 0, 'interrupted', ?, ?)",
        ("turn_interrupted_1", "进程退出时还没执行的消息", stamp, stamp),
    )
    _create_group(client)

    resp = client.post("/api/turns/turn_interrupted_1/resend")
    assert resp.status_code == 409, resp.text
    assert resp.json()["detail"]["error"] == "question_pending"
    # 被拦的重发不消费 claim：记录仍然可重发（门禁解除后还能再试）
    assert client.app.state.ctx.turn_journal.recoverable("turn_interrupted_1") is not None


def test_board_submission_is_blocked_but_drafts_are_not(client: TestClient, db_conn):
    board_id = client.post("/api/interactive/boards", json={"title": "测试板"}).json()["board"]["id"]
    _create_group(client)

    blocked = client.post(
        f"/api/interactive/boards/{board_id}/submissions",
        json={"requestedVisible": [], "note": ""},
    )
    assert blocked.status_code == 409, blocked.text
    detail = blocked.json()["detail"]
    assert detail["error"] == "question_pending"
    assert detail["pending"] is True

    # 草稿保存 / 读取不受门禁影响（用户仍可整理板面）
    saved = client.put(
        f"/api/interactive/drafts/{board_id}", json={"drafts": {"note": "先写着"}}
    )
    assert saved.status_code == 200, saved.text
    assert client.get(f"/api/interactive/drafts/{board_id}").status_code == 200


def test_reads_are_not_blocked_while_question_waiting(client: TestClient, db_conn):
    _create_group(client)
    assert client.get("/api/interactive/boards").status_code == 200
    assert client.get("/api/questions/pending").status_code == 200
    assert client.get("/api/turns/queue").status_code == 200
