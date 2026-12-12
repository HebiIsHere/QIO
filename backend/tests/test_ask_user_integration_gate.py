# -*- coding: utf-8 -*-
"""D · 统一提问门禁的跨层验收：新轮次 / 重发 / 板面提交 一律 409。

契约：docs/ask-user-contract-20261212.md §1（实例级全局门禁）、§5（门禁与不拦清单）、
§10 验收 2/4。只断言 HTTP 可见事实：状态码、冻结错误码、detail 形状与「不拦」入口，
不依赖 A/B 的内部实现。
"""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient

from agent.adapters.base import ChatMessage, Completion
from agent.api.server import create_app
from agent.config import Settings
from agent.questions import service


@pytest.fixture()
def client(db_conn, settings: Settings):
    from agent.credentials.store import MemoryKeyring

    app = create_app(settings, db_conn)
    ctx = app.state.ctx
    ctx.credentials._kr = MemoryKeyring()

    class _AnswerAdapter:
        mode = "native"
        model = "fake-ask-user-d"

        async def complete(self, messages, tools, **kwargs):  # noqa: ANN001, ANN003
            return Completion(
                message=ChatMessage(role="assistant", content="收到，我继续。"),
                finish_reason="stop",
            )

    async def _build():  # noqa: ANN202 - 测试替身
        return _AnswerAdapter()

    ctx.build_adapter = _build  # type: ignore[assignment]
    with TestClient(app) as c:
        yield c


def _ctx(client: TestClient):  # noqa: ANN201 - 测试辅助
    return client.app.state.ctx


def _create_waiting_group(client: TestClient) -> dict:
    ctx = _ctx(client)
    return service.create_group(
        ctx.conn,
        instance_id=ctx.instance_id,
        turn_id="turn_" + uuid.uuid4().hex[:10],
        topic_id="topic_gate_d",
        mode="normal",
        delivery="chat",
        origin_message="把这份方案继续写完",
        questions=[{"kind": "text", "prompt": "方案面向谁？"}],
    )


def _assert_gate_detail(response, group_id: str, group: dict) -> None:  # noqa: ANN001
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["error"] == "question_pending"
    assert detail["questionGroupId"] == group_id
    assert detail["pending"] is True
    assert [item["questionId"] for item in detail["questions"]] == [
        item["questionId"] for item in group["questions"]
    ]
    assert isinstance(detail["reason"], str) and detail["reason"].strip()
    # 门禁只给拒绝，不返回受理回执
    assert "turn_id" not in response.json()


def _decline(client: TestClient, group_id: str) -> None:
    response = client.post(f"/api/questions/{group_id}/decline", json={"requestId": "decline-" + uuid.uuid4().hex[:8]})
    assert response.status_code == 200, response.text
    assert response.json()["state"] == "declined"


def test_waiting_group_blocks_new_turn_with_actionable_detail(client: TestClient) -> None:
    group = _create_waiting_group(client)
    group_id = group["questionGroupId"]

    response = client.post("/api/turns", json={"message": "继续写吧"})
    _assert_gate_detail(response, group_id, group)

    # 轮询/查证入口不拦：GET by-request 是 404「本进程没有记录」，不是 question_pending。
    lookup = client.get("/api/turns/by-request/no-such-request")
    assert lookup.status_code == 404
    assert lookup.json().get("unknown") is True
    assert lookup.json().get("detail") is None

    # 问题接口本身当然不拦。
    assert client.get("/api/questions/pending").status_code == 200

    # 「不回答」之后同一发送动作放行。
    _decline(client, group_id)
    after = client.post("/api/turns", json={"message": "继续写吧"})
    assert after.status_code == 200, after.text
    body = after.json()
    assert body.get("ok") is True
    assert body.get("accepted") is True
    assert (body.get("detail") or {}).get("error") != "question_pending"


def test_waiting_group_blocks_resend_of_an_interrupted_turn(client: TestClient) -> None:
    ctx = _ctx(client)
    turn_id = "turn_interrupted_" + uuid.uuid4().hex[:8]
    ctx.turn_journal.accepted(turn_id=turn_id, message="这条没执行完", topic_id="topic_gate_d")
    ctx.turn_journal.running(turn_id)
    ctx.turn_journal.interrupt_stale()
    assert ctx.turn_journal.recoverable(turn_id) is not None

    group = _create_waiting_group(client)
    group_id = group["questionGroupId"]
    response = client.post(f"/api/turns/{turn_id}/resend", json={})
    _assert_gate_detail(response, group_id, group)

    _decline(client, group_id)
    after = client.post(f"/api/turns/{turn_id}/resend", json={})
    if after.status_code == 409:
        detail = after.json().get("detail")
        assert not (isinstance(detail, dict) and detail.get("error") == "question_pending"), after.text
    else:
        assert after.status_code == 200, after.text


def test_waiting_group_blocks_board_submission_but_not_drafts_or_reads(client: TestClient) -> None:
    board = client.post("/api/interactive/boards", json={"title": "问答门禁验收板"}).json()["board"]
    board_id = board["id"]

    group = _create_waiting_group(client)
    group_id = group["questionGroupId"]

    # 板面查看 / 草稿保存不受门禁影响。
    assert client.get(f"/api/interactive/boards/{board_id}/state").status_code == 200
    assert client.get(f"/api/interactive/drafts/{board_id}").status_code == 200
    draft = client.put(
        f"/api/interactive/drafts/{board_id}",
        json={"drafts": {"note-1": "待答时也能保存的草稿"}},
    )
    assert draft.status_code == 200, draft.text
    assert client.get(f"/api/interactive/drafts/{board_id}").json().get("drafts", {}).get("note-1") is not None
    assert client.get(f"/api/interactive/boards/{board_id}/submissions").status_code == 200

    # 新提交受理前被拦：409 question_pending。
    submit = client.post(
        f"/api/interactive/boards/{board_id}/submissions",
        json={"requestedVisible": [], "note": "把板面提交上去"},
    )
    _assert_gate_detail(submit, group_id, group)

    # 「不回答」后同一提交动作不再被问题门禁拦。
    _decline(client, group_id)
    retry = client.post(
        f"/api/interactive/boards/{board_id}/submissions",
        json={"requestedVisible": [], "note": "把板面提交上去"},
    )
    if retry.status_code == 409:
        detail = retry.json().get("detail")
        assert not (isinstance(detail, dict) and detail.get("error") == "question_pending"), retry.text
    else:
        assert retry.status_code == 200, retry.text


def test_gate_returned_for_each_entry_point_is_read_only(client: TestClient) -> None:
    """门禁检查不得写库：连点被拦后 pending 仍是同一组、答案仍为空。"""

    group = _create_waiting_group(client)
    group_id = group["questionGroupId"]

    for _ in range(3):
        assert client.post("/api/turns", json={"message": "再试一次"}).status_code == 409

    pending = client.get("/api/questions/pending").json()
    assert pending["pending"]["questionGroupId"] == group_id
    assert pending["pending"]["state"] == "waiting"
    assert pending["pending"]["answers"] == []
    assert pending["retryable"] is None

    stored = service.get_group(_ctx(client).conn, group_id)
    assert stored is not None
    assert stored.state == "waiting"
    assert stored.answers == []
    assert stored.answer_request_id == ""
