# -*- coding: utf-8 -*-
"""R29 集成：消息卡片引用摘要 / 星球按卡筛选 / 引用详情与解绑（主 Agent 维护）。"""

from __future__ import annotations

import sqlite3

import pytest
from fastapi.testclient import TestClient

from agent.api.server import create_app
from agent.config import Settings
from agent.interactive import board_store, card_references, models


@pytest.fixture()
def client(db_conn: sqlite3.Connection, settings: Settings):
    app = create_app(settings, db_conn)
    with TestClient(app) as c:
        yield c


def _seed(conn: sqlite3.Connection) -> dict:
    stamp = models.now_iso()
    topic_id = models.new_id("topic")
    conn.execute(
        "INSERT INTO nodes (id, type, name, meta, created_at, updated_at)"
        " VALUES (?, 'topic', ?, '{}', ?, ?)",
        (topic_id, "引用测试话题", stamp, stamp),
    )
    fragment_id = models.new_id("frag")
    conn.execute(
        "INSERT INTO fragments (id, topic_id, summary, summary_version, created_at)"
        " VALUES (?, ?, '', 0, ?)",
        (fragment_id, topic_id, stamp),
    )
    message_id = models.new_id("msg")
    conn.execute(
        "INSERT INTO messages (id, fragment_id, role, content, content_type, raw, created_at)"
        " VALUES (?, ?, 'user', ?, 'text', '{}', ?)",
        (message_id, fragment_id, "这张卡里记了什么？", stamp),
    )
    conn.commit()
    board_id = board_store.ensure_topic_board(conn, topic_id)["boardId"]
    card = models.new_card("text", "引用测试卡正文")
    state = models.empty_state(board_id)
    state["cards"] = [card]
    board_store.save_board(conn, board_id, state, reason="r29-seed")
    refs = card_references.archive_and_attach(
        conn,
        board_id=board_id,
        topic_id=topic_id,
        message_id=message_id,
        cards=[card],
        source="model",
    )
    return {
        "topicId": topic_id,
        "fragmentId": fragment_id,
        "messageId": message_id,
        "boardId": board_id,
        "cardId": card["id"],
        "refId": refs[0]["refId"],
    }


def test_fragment_messages_expose_and_filter_card_refs(
    client: TestClient, db_conn: sqlite3.Connection
) -> None:
    facts = _seed(db_conn)
    page = client.get(f"/api/fragments/{facts['fragmentId']}/messages").json()
    assert page["messages"][0]["cardRefs"][0]["cardId"] == facts["cardId"]
    assert page["messages"][0]["cardRefs"][0]["version"] == 1

    filtered = client.get(
        f"/api/fragments/{facts['fragmentId']}/messages",
        params={"card_id": facts["cardId"]},
    ).json()
    assert filtered["total"] == 1
    assert filtered["filter"]["cardId"] == facts["cardId"]
    assert [m["id"] for m in filtered["messages"]] == [facts["messageId"]]

    other = client.get(
        f"/api/fragments/{facts['fragmentId']}/messages",
        params={"card_id": "c_does_not_exist"},
    ).json()
    assert other["total"] == 0 and other["messages"] == []


def test_reference_detail_and_detach(
    client: TestClient, db_conn: sqlite3.Connection
) -> None:
    facts = _seed(db_conn)
    detail = client.get(f"/api/interactive/card-references/{facts['refId']}")
    assert detail.status_code == 200, detail.text
    body = detail.json()
    assert body["cardId"] == facts["cardId"]
    assert body["version"] == 1
    assert body["availability"] == "readable"
    assert body["content"] == "引用测试卡正文"
    assert "path" not in str(body).lower() or "storedpath" not in str(body).lower()

    detached = client.post(f"/api/interactive/card-references/{facts['refId']}/detach")
    assert detached.status_code == 200, detached.text
    assert detached.json()["detached"] is True

    page = client.get(f"/api/fragments/{facts['fragmentId']}/messages").json()
    assert page["messages"][0].get("cardRefs", []) == []
    assert (
        client.get(
            f"/api/fragments/{facts['fragmentId']}/messages",
            params={"card_id": facts["cardId"]},
        ).json()["total"]
        == 0
    )
