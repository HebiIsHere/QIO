# -*- coding: utf-8 -*-
"""程序轮重试（板面提交 / 意图续作）：按原轮已落库的程序事实继承。

失败轮的「重试」走通用发送接口（POST /api/turns，带 retry_of_turn_id）。修复前：

* 新轮 user 消息落 content_type= text，内部指令被当成用户消息展示；
* turn.mode / board_* 绑定丢失，模型请求里没有「当前互动板面的可信运行信息」。

本案钉住：
1. 提交轮重试：content_type=board_submission + 同 raw；正文用**原轮保存的**内容；
   模型请求重新带互动板面上下文（提交 id / 材料）；
2. 普通消息重试、未知 retry_of_turn_id：仍是 text（行为不变）；
3. 原提交记录已不存在：409 + 可读原因，不创建新轮；
4. 意图续作轮重试：content_type=intent_execution + 原事实 + 板面上下文。

不联网、不调用真实模型：
cd backend; & ./.venv/Scripts/python.exe -m pytest tests/test_program_turn_retry.py -q
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from agent.interactive import intent_service, records, submission

from test_p3_b_support import add_submission, intent_scope, intent_spec, make_board
from test_release_step2_d import _make_app, _wait_turn_end

BOARD = "board_retry_program"
CARD = "c_retry_program"
BOARD_INTENT = "board_retry_intent"
SUBMISSION_INTENT = "sub_retry_intent"
BOARD_RESEND = "board_retry_resend"
SUBMISSION_RESEND = "sub_retry_resend"


class _RecordingAdapter:
    """脚本化 fake provider：记录收到的模型消息，返回一段普通正文（不联网）。"""

    mode = "native"
    model = "fake-retry"

    def __init__(self, text: str = "（测试用回答）") -> None:
        self.text = text
        self.calls: list[list] = []

    async def complete(self, messages, tools, *, temperature=None, max_tokens=None):
        from agent.adapters.base import ChatMessage, Completion

        self.calls.append(list(messages))
        return Completion(message=ChatMessage(role="assistant", content=self.text))


class _FakeApp:
    def __init__(self, app, adapter) -> None:
        self.app = app
        self.adapter = adapter

    def __getattr__(self, name):
        return getattr(self.app, name)


def _fake_app(db_conn, settings):
    app = _make_app(db_conn, settings)
    adapter = _RecordingAdapter()
    app.state.ctx.build_adapter = AsyncMock(return_value=adapter)
    return app, adapter


def _seed_board(client) -> dict:
    created = client.post(
        "/api/interactive/boards", json={"boardId": BOARD, "title": "程序轮重试"}
    )
    assert created.status_code == 200, created.text[:400]
    card = {
        "id": CARD,
        "kind": "text",
        "content": "程序轮重试验证用的材料。",
        "meta": {"title": "材料"},
        "x": 120,
        "y": 120,
        "w": 300,
        "h": 160,
        "checked": False,
        "hidden": False,
        "folded": False,
        "bookmarked": False,
        "deleted": False,
        "participation": "included",
        "createdAt": "2026-12-11T00:00:00+00:00",
        "updatedAt": "2026-12-11T00:00:00+00:00",
    }
    state = {
        "boardId": BOARD,
        "seq": 0,
        "updatedAt": "2026-12-11T00:00:00+00:00",
        "cards": [card],
        "groups": [],
        "links": [],
        "selection": [CARD],
        "participationVersion": 1,
    }
    saved = client.put(
        f"/api/interactive/boards/{BOARD}/state", json={"state": state, "reason": "seed"}
    )
    assert saved.status_code == 200, saved.text[:400]
    return saved.json()


def _user_row(conn, turn_id: str):
    return conn.execute(
        "SELECT id, content, content_type, raw FROM messages"
        " WHERE turn_id = ? AND role = 'user'",
        (turn_id,),
    ).fetchone()


def _content_text(message) -> str:
    if isinstance(message, dict):
        return str(message.get("content") or "")
    return str(getattr(message, "content", "") or "")


def _role_of(message) -> str:
    if isinstance(message, dict):
        return str(message.get("role") or "")
    return str(getattr(message, "role", "") or "")


def _system_text(messages) -> str:
    return "\n".join(
        _content_text(message)
        for message in (messages or [])
        if _role_of(message) == "system"
    )


def _all_system_text(adapter) -> str:
    """本夹具里 build_adapter 被多种用途复用（主对话 / 要求解析）：扫全部调用。"""
    return "\n".join(_system_text(call) for call in adapter.calls)


def _make_topic(ctx) -> str:
    topic = ctx.topics.nodes.create_topic("程序轮重试测试").id
    fragment = ctx.fragments.get_or_create_open(topic).id
    ctx.navigation.enter_topic(topic, fragment_id=fragment)
    return topic


def _count_messages(conn) -> int:
    return int(conn.execute("SELECT COUNT(*) AS n FROM messages").fetchone()["n"] or 0)


def test_submission_retry_inherits_program_facts(db_conn, settings):
    app, adapter = _fake_app(db_conn, settings)
    with TestClient(app) as client:
        _seed_board(client)
        submitted = client.post(f"/api/interactive/boards/{BOARD}/submissions", json={})
        assert submitted.status_code == 200, submitted.text[:400]
        body = submitted.json()
        original_turn = str(body["turnId"])
        submission_id = str(body["submission"]["id"])
        _wait_turn_end(app, original_turn)
        original = _user_row(db_conn, original_turn)
        assert original["content_type"] == submission.SUBMISSION_CONTENT_TYPE

        # 客户端同时传了别的文本：程序轮重试必须重放**原轮保存的正文**（服务端事实）。
        retried = client.post(
            "/api/turns",
            json={
                "message": "客户端伪造的文本",
                "retry_of_turn_id": original_turn,
                "client_request_id": "retry-program-1",
            },
        )
        assert retried.status_code == 200, retried.text[:400]
        retry_turn = str(retried.json()["turn_id"])
        _wait_turn_end(app, retry_turn)

        row = _user_row(db_conn, retry_turn)
        assert row is not None
        assert row["content_type"] == submission.SUBMISSION_CONTENT_TYPE
        assert row["content"] == original["content"]
        assert "客户端伪造的文本" not in row["content"]
        facts = json.loads(row["raw"])["board_submission"]
        assert facts == {"board_id": BOARD, "submission_id": submission_id}

        # 运行时绑定恢复：模型请求重新带互动板面上下文（提交 id 在里面）。
        system_text = _all_system_text(adapter)
        assert "当前互动板面的可信运行信息" in system_text
        assert submission_id in system_text
        assert "当前运行于互动模式" in system_text


def test_normal_message_retry_stays_text(db_conn, settings):
    app, _adapter = _fake_app(db_conn, settings)
    with TestClient(app) as client:
        first = client.post("/api/turns", json={"message": "普通对话消息"})
        assert first.status_code == 200, first.text[:400]
        first_turn = str(first.json()["turn_id"])
        _wait_turn_end(app, first_turn)

        retried = client.post(
            "/api/turns",
            json={"message": "普通对话消息", "retry_of_turn_id": first_turn},
        )
        assert retried.status_code == 200, retried.text[:400]
        retry_turn = str(retried.json()["turn_id"])
        _wait_turn_end(app, retry_turn)
        row = _user_row(db_conn, retry_turn)
        assert row["content_type"] == "text"
        assert row["content"] == "普通对话消息"
        assert row["raw"] in (None, "", "{}")


def test_unknown_retry_target_keeps_text(db_conn, settings):
    app, _adapter = _fake_app(db_conn, settings)
    with TestClient(app) as client:
        retried = client.post(
            "/api/turns",
            json={"message": "没有对应原轮的消息", "retry_of_turn_id": "turn_not_exists"},
        )
        assert retried.status_code == 200, retried.text[:400]
        retry_turn = str(retried.json()["turn_id"])
        _wait_turn_end(app, retry_turn)
        row = _user_row(db_conn, retry_turn)
        assert row["content_type"] == "text"


def test_retry_rejected_when_original_submission_missing(db_conn, settings):
    app, _adapter = _fake_app(db_conn, settings)
    with TestClient(app) as client:
        ctx = app.state.ctx
        topic = _make_topic(ctx)
        ctx.memory.append_message(
            topic_id=topic,
            role="user",
            content="【互动板面提交】board_id=board_gone submission_id=sub_gone",
            content_type=submission.SUBMISSION_CONTENT_TYPE,
            raw={"board_submission": {"board_id": "board_gone", "submission_id": "sub_gone"}},
            turn_id="turn_gone_program",
        )

        # 板面还在、提交记录不在：这才是「原提交不存在」的可达场景。
        make_board(db_conn, board_id="board_gone")
        before = _count_messages(db_conn)
        retried = client.post(
            "/api/turns",
            json={
                "message": "【互动板面提交】board_id=board_gone submission_id=sub_gone",
                "retry_of_turn_id": "turn_gone_program",
            },
        )
        assert retried.status_code == 409, retried.text[:400]
        assert "原提交记录已经不在了" in retried.text
        assert _count_messages(db_conn) == before


def test_resend_inherits_program_facts(db_conn, settings):
    """进程掐断后的「重新发送」也是重跑同一轮：同样继承程序事实。"""
    app, adapter = _fake_app(db_conn, settings)
    with TestClient(app) as client:
        ctx = app.state.ctx
        topic = _make_topic(ctx)
        make_board(db_conn, board_id=BOARD_RESEND)
        add_submission(
            db_conn, board_id=BOARD_RESEND, submission_id=SUBMISSION_RESEND
        )
        content = (
            f"【互动板面提交】board_id={BOARD_RESEND} submission_id={SUBMISSION_RESEND}"
        )
        ctx.memory.append_message(
            topic_id=topic,
            role="user",
            content=content,
            content_type=submission.SUBMISSION_CONTENT_TYPE,
            raw={
                "board_submission": {
                    "board_id": BOARD_RESEND,
                    "submission_id": SUBMISSION_RESEND,
                }
            },
            turn_id="turn_resend_program",
        )
        ctx.turn_journal.accepted(
            turn_id="turn_resend_program", message=content, topic_id=topic
        )
        ctx.turn_journal.running("turn_resend_program")
        db_conn.execute(
            "UPDATE turn_journal SET status = 'interrupted'"
            " WHERE turn_id = 'turn_resend_program'"
        )
        db_conn.commit()

        resent = client.post("/api/turns/turn_resend_program/resend")
        assert resent.status_code == 200, resent.text[:400]
        new_turn = str(resent.json()["turn_id"])
        _wait_turn_end(app, new_turn)

        row = _user_row(db_conn, new_turn)
        assert row is not None
        assert row["content_type"] == submission.SUBMISSION_CONTENT_TYPE
        facts = json.loads(row["raw"])["board_submission"]
        assert facts == {
            "board_id": BOARD_RESEND,
            "submission_id": SUBMISSION_RESEND,
        }
        system_text = _all_system_text(adapter)
        assert "当前互动板面的可信运行信息" in system_text


def test_intent_execution_retry_inherits_program_facts(db_conn, settings):
    app, adapter = _fake_app(db_conn, settings)
    with TestClient(app) as client:
        ctx = app.state.ctx
        topic = _make_topic(ctx)
        make_board(db_conn, board_id=BOARD_INTENT)
        add_submission(db_conn, board_id=BOARD_INTENT, submission_id=SUBMISSION_INTENT)
        proposed = intent_service.propose_intents(
            db_conn,
            board_id=BOARD_INTENT,
            submission_id=SUBMISSION_INTENT,
            intents=[
                intent_spec(
                    "r0",
                    title="整理这组资料",
                    scope=intent_scope(allowed_actions=["create_card"]),
                )
            ],
        )
        assert proposed.get("ok") is True, proposed
        intent_ids = [str(item["intent_id"]) for item in proposed["intents"]]
        confirmed = intent_service.confirm_intents(
            db_conn, board_id=BOARD_INTENT, intent_ids=intent_ids
        )
        assert confirmed.get("ok") is True, confirmed
        facts = records.turn_record_facts(
            board_id=BOARD_INTENT,
            submission_id=SUBMISSION_INTENT,
            topic_id=topic,
            intent_ids=intent_ids,
            source="confirm",
            turn_id="turn_intent_program",
            attempt=1,
            authorization_versions={intent_id: 1 for intent_id in intent_ids},
            intent_titles=[{"id": intent_id, "title": "整理这组资料"} for intent_id in intent_ids],
        )
        ctx.memory.append_message(
            topic_id=topic,
            role="user",
            content="【互动意图执行】按已确认范围继续执行",
            content_type=records.CONTENT_TYPE,
            raw={records.RAW_KEY: facts},
            turn_id="turn_intent_program",
        )

        retried = client.post(
            "/api/turns",
            json={
                "message": "【互动意图执行】按已确认范围继续执行",
                "retry_of_turn_id": "turn_intent_program",
            },
        )
        assert retried.status_code == 200, retried.text[:400]
        retry_turn = str(retried.json()["turn_id"])
        end = _wait_turn_end(app, retry_turn)

        row = _user_row(db_conn, retry_turn)
        assert row["content_type"] == records.CONTENT_TYPE
        raw = json.loads(row["raw"])[records.RAW_KEY]
        assert raw["record_key"] == facts["record_key"]
        assert raw["intent_ids"] == intent_ids
        system_text = _all_system_text(adapter)
        summary = [
            (_role_of(message), _content_text(message)[:60])
            for call in adapter.calls
            for message in call
        ]
        assert "当前互动板面的可信运行信息" in system_text, (end, summary)
        assert SUBMISSION_INTENT in system_text, (end, summary)

