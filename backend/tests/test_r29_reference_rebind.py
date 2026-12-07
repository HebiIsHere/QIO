# -*- coding: utf-8 -*-
"""R29-C 引用改绑：定向用例（契约 docs/multi-board-20261207-contract.md §3）。

覆盖（与任务清单逐项对应）：

* 同板面 + 同话题 + 同卡片的历史归档改绑成功，只改这一条关联的 archive_id；
* 跨板面 / 跨话题 / 跨卡片 / cleaned 目标被拒绝，且原引用仍可 detail；
* 同一条消息已经引用目标版本时去重（deduped=true，不重复写入、不改原关联）；
* 事务内写入失败整体回滚，原引用保持不变，可重试；
* 只读入口列出可改绑归档（版本 / 可用性 / 是否可选，不泄路径）；
* API 状态的 400 / 404 / 409 映射与稳定 code。

用临时 SQLite + 真实迁移，本文件的表由迁移 87 模块 apply() 建；不跑模型。
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from agent.api.server import create_app
from agent.config import Settings
from agent.credentials.store import MemoryKeyring
from agent.interactive import board_store, card_references, models
from agent.storage.migration_r29_card_refs import apply as apply_card_refs_migration

pytestmark = pytest.mark.real_migrations

BOARD_ID = "board_rebind"
OTHER_BOARD_ID = "board_rebind_other"
TOPIC_ID = "topic_rebind"
OTHER_TOPIC_ID = "topic_rebind_other"


# ---------------------------------------------------------------------------
# 夹具
# ---------------------------------------------------------------------------


@pytest.fixture()
def conn(db_conn):
    apply_card_refs_migration(db_conn)
    yield db_conn


@pytest.fixture()
def client(conn, settings: Settings):
    app = create_app(settings, conn)
    app.state.ctx.credentials._kr = MemoryKeyring()
    (settings.data_dir / "attachments").mkdir(parents=True, exist_ok=True)
    with TestClient(app) as c:
        yield c


@pytest.fixture()
def service(client):
    return client.app.state.ctx.attachments


# ---------------------------------------------------------------------------
# 构造器
# ---------------------------------------------------------------------------


def _save(conn, cards, *, board_id: str = BOARD_ID) -> dict:
    state = {
        "boardId": board_id,
        "cards": cards,
        "groups": [],
        "links": [],
        "selection": [],
    }
    return board_store.save_board(conn, board_id, state)["state"]


def _text_card(*, content: str = "第一版内容", card_id: str = "c_text", title: str = "说明卡") -> dict:
    card = models.new_card("text", content, id=card_id, participation="included")
    card["meta"] = {**card.get("meta", {}), "title": title}
    return card


def _file_card(*, content: str, attachment_id: str, card_id: str = "c_file") -> dict:
    card = models.new_card("file", content, id=card_id, participation="included")
    card["meta"] = {
        "title": "材料卡",
        "file": {"name": "材料.txt", "size": 12, "attachmentId": attachment_id},
    }
    return card


def _message(conn, *, message_id: str, content: str = "请看这张卡") -> str:
    conn.execute(
        "INSERT INTO messages (id, fragment_id, role, content, content_type, model, raw, "
        "created_at, storage_tier, turn_id) "
        "VALUES (?, NULL, 'user', ?, 'text', NULL, '{}', ?, 'hot', ?)",
        (message_id, content, "2026-12-07T00:00:00+00:00", "turn_rebind"),
    )
    return message_id


def _archive(
    conn,
    service,
    *,
    state: dict,
    card_id: str,
    board_id: str = BOARD_ID,
    topic_id: str = TOPIC_ID,
) -> dict:
    return card_references.archive_card(
        conn,
        board_id=board_id,
        topic_id=topic_id,
        card_id=card_id,
        state=state,
        attachments=service,
    )


def _attach(conn, service, *, message_id: str, archives: list[str], topic_id: str = TOPIC_ID) -> list[dict]:
    return card_references.attach_to_message(
        conn,
        message_id=message_id,
        board_id=BOARD_ID,
        topic_id=topic_id,
        archives=archives,
        attachments=service,
    )


def _ref_archive_id(conn, ref_id: str) -> str:
    row = conn.execute(
        "SELECT archive_id FROM interactive_message_card_refs WHERE id = ?", (ref_id,)
    ).fetchone()
    assert row is not None
    return str(row["archive_id"])


def _all_keys(value, out: set[str]) -> set[str]:
    if isinstance(value, dict):
        for key, item in value.items():
            out.add(str(key))
            _all_keys(item, out)
    elif isinstance(value, list):
        for item in value:
            _all_keys(item, out)
    return out


# ---------------------------------------------------------------------------
# 成功路径
# ---------------------------------------------------------------------------


def test_rebind_same_board_topic_moves_only_that_reference(conn, service):
    state = _save(conn, [_text_card(content="第一版正文")])
    first = _archive(conn, service, state=state, card_id="c_text")
    second = _archive(
        conn, service, state=_save(conn, [_text_card(content="第二版正文")]), card_id="c_text"
    )
    assert (first["version"], second["version"]) == (1, 2)

    _message(conn, message_id="msg_rebind", content="原消息文本不变")
    _message(conn, message_id="msg_other", content="另一条消息")
    refs = _attach(
        conn, service, message_id="msg_rebind", archives=[first["archiveId"]]
    )
    other_refs = _attach(
        conn, service, message_id="msg_other", archives=[first["archiveId"]]
    )
    target_ref = refs[0]
    assert target_ref["version"] == 1

    result = card_references.rebind_reference(
        conn, target_ref["refId"], second["archiveId"], attachments=service
    )
    assert result["ok"] is True
    assert result["changed"] is True
    assert result["deduped"] is False
    assert result["refId"] == target_ref["refId"]
    assert result["requestedRefId"] == target_ref["refId"]
    assert result["previousArchiveId"] == first["archiveId"]
    assert result["archiveId"] == second["archiveId"]
    assert result["reference"]["version"] == 2
    assert result["reference"]["archiveId"] == second["archiveId"]
    assert result["detail"]["version"] == 2
    assert result["detail"]["content"] == "第二版正文"
    # 只改这一条关联：别的消息仍指向第一版，归档两份都还在
    assert _ref_archive_id(conn, target_ref["refId"]) == second["archiveId"]
    assert _ref_archive_id(conn, other_refs[0]["refId"]) == first["archiveId"]
    assert card_references.archive_detail(conn, first["archiveId"], attachments=service) is not None
    assert card_references.archive_detail(conn, second["archiveId"], attachments=service) is not None
    # 原消息文本没有被改写
    message = conn.execute(
        "SELECT content FROM messages WHERE id = 'msg_rebind'"
    ).fetchone()
    assert message["content"] == "原消息文本不变"

    # 幂等重试：已经指向目标版本，不重复写，明确 deduped。
    again = card_references.rebind_reference(
        conn, target_ref["refId"], second["archiveId"], attachments=service
    )
    assert again["changed"] is False
    assert again["deduped"] is True
    assert again["refId"] == target_ref["refId"]
    assert _ref_archive_id(conn, target_ref["refId"]) == second["archiveId"]


def test_rebind_dedupes_when_message_already_references_target(conn, service):
    state = _save(conn, [_text_card(content="第一版")])
    first = _archive(conn, service, state=state, card_id="c_text")
    second = _archive(
        conn, service, state=_save(conn, [_text_card(content="第二版")]), card_id="c_text"
    )
    _message(conn, message_id="msg_dupe")
    refs = _attach(
        conn,
        service,
        message_id="msg_dupe",
        archives=[first["archiveId"], second["archiveId"]],
    )
    first_ref = next(item for item in refs if item["archiveId"] == first["archiveId"])
    second_ref = next(item for item in refs if item["archiveId"] == second["archiveId"])

    result = card_references.rebind_reference(
        conn, first_ref["refId"], second["archiveId"], attachments=service
    )
    assert result["changed"] is False
    assert result["deduped"] is True
    # 返回既有目标关联，不写重复行
    assert result["refId"] == second_ref["refId"]
    assert result["requestedRefId"] == first_ref["refId"]
    assert result["reference"]["refId"] == second_ref["refId"]
    assert result["reference"]["version"] == 2
    assert _ref_archive_id(conn, first_ref["refId"]) == first["archiveId"]
    rows = conn.execute(
        "SELECT archive_id FROM interactive_message_card_refs WHERE message_id = 'msg_dupe'"
    ).fetchall()
    assert sorted(str(row["archive_id"]) for row in rows) == sorted(
        [first["archiveId"], second["archiveId"]]
    )


# ---------------------------------------------------------------------------
# 拒绝路径：目标不合法时原引用保持不变
# ---------------------------------------------------------------------------


def test_rebind_rejects_cross_board_and_keeps_original(conn, service):
    state = _save(conn, [_text_card(content="本板第一版")])
    first = _archive(conn, service, state=state, card_id="c_text")
    cross = _archive(
        conn,
        service,
        state=_save(conn, [_text_card(content="别的板面同一张卡")], board_id=OTHER_BOARD_ID),
        card_id="c_text",
        board_id=OTHER_BOARD_ID,
    )
    _message(conn, message_id="msg_cross_board")
    ref = _attach(conn, service, message_id="msg_cross_board", archives=[first["archiveId"]])[0]

    with pytest.raises(card_references.BoardMismatch) as caught:
        card_references.rebind_reference(
            conn, ref["refId"], cross["archiveId"], attachments=service
        )
    assert caught.value.code == "board_mismatch"
    assert _ref_archive_id(conn, ref["refId"]) == first["archiveId"]
    detail = card_references.reference_detail(conn, ref["refId"], attachments=service)
    assert detail is not None and detail["version"] == 1


def test_rebind_rejects_cross_topic_and_keeps_original(conn, service):
    state = _save(conn, [_text_card(content="本话题第一版")])
    first = _archive(conn, service, state=state, card_id="c_text")
    other_topic = _archive(
        conn,
        service,
        state=_save(conn, [_text_card(content="别的话题第二版")]),
        card_id="c_text",
        topic_id=OTHER_TOPIC_ID,
    )
    _message(conn, message_id="msg_cross_topic")
    ref = _attach(conn, service, message_id="msg_cross_topic", archives=[first["archiveId"]])[0]

    with pytest.raises(card_references.TopicMismatch) as caught:
        card_references.rebind_reference(
            conn, ref["refId"], other_topic["archiveId"], attachments=service
        )
    assert caught.value.code == "topic_mismatch"
    assert _ref_archive_id(conn, ref["refId"]) == first["archiveId"]
    assert card_references.reference_detail(conn, ref["refId"], attachments=service)["version"] == 1


def test_rebind_rejects_other_card_and_inactive_reference(conn, service):
    state = _save(conn, [_text_card(content="卡一"), _text_card(content="卡二", card_id="c_text_2")])
    first = _archive(conn, service, state=state, card_id="c_text")
    other_card = _archive(conn, service, state=state, card_id="c_text_2")
    _message(conn, message_id="msg_other_card")
    ref = _attach(conn, service, message_id="msg_other_card", archives=[first["archiveId"]])[0]

    with pytest.raises(card_references.CardMismatch) as caught:
        card_references.rebind_reference(
            conn, ref["refId"], other_card["archiveId"], attachments=service
        )
    assert caught.value.code == "card_mismatch"
    assert _ref_archive_id(conn, ref["refId"]) == first["archiveId"]

    # 已移除的引用不可改绑（state='detached'）
    card_references.detach_reference(conn, ref["refId"])
    with pytest.raises(card_references.ReferenceInactive) as inactive:
        card_references.rebind_reference(
            conn, ref["refId"], first["archiveId"], attachments=service
        )
    assert inactive.value.code == "reference_inactive"
    detail = card_references.reference_detail(conn, ref["refId"], attachments=service)
    assert detail is not None and detail["state"] == "detached"


def test_rebind_rejects_cleaned_target_and_keeps_original(conn, service):
    # 第一版：文件卡归档时没有登记任何附件身份 -> retryable（可作为原引用）
    first_state = _save(conn, [_file_card(content="第一版材料", attachment_id="")])
    first = _archive(conn, service, state=first_state, card_id="c_file")
    assert first["availability"] == "retryable"
    # 第二版：声明的附件行不存在 -> cleaned（不可改绑）
    cleaned_state = _save(conn, [_file_card(content="第二版材料", attachment_id="att_missing")])
    cleaned = _archive(conn, service, state=cleaned_state, card_id="c_file")
    assert cleaned["availability"] == "cleaned"

    _message(conn, message_id="msg_cleaned")
    ref = _attach(conn, service, message_id="msg_cleaned", archives=[first["archiveId"]])[0]
    with pytest.raises(card_references.ArchiveCleaned) as caught:
        card_references.rebind_reference(
            conn, ref["refId"], cleaned["archiveId"], attachments=service
        )
    assert caught.value.code == "archive_cleaned"
    assert _ref_archive_id(conn, ref["refId"]) == first["archiveId"]
    assert card_references.reference_detail(conn, ref["refId"], attachments=service)["version"] == 1


def test_rebind_missing_archive_or_reference_is_structured(conn, service):
    state = _save(conn, [_text_card()])
    archived = _archive(conn, service, state=state, card_id="c_text")
    _message(conn, message_id="msg_missing")
    ref = _attach(conn, service, message_id="msg_missing", archives=[archived["archiveId"]])[0]

    with pytest.raises(card_references.ArchiveNotFound) as missing_archive:
        card_references.rebind_reference(conn, ref["refId"], "arch_missing", attachments=service)
    assert missing_archive.value.code == "archive_not_found"

    with pytest.raises(card_references.ReferenceNotFound) as missing_ref:
        card_references.rebind_reference(conn, "cref_missing", archived["archiveId"], attachments=service)
    assert missing_ref.value.code == "reference_not_found"


# ---------------------------------------------------------------------------
# 事务回滚
# ---------------------------------------------------------------------------


def test_rebind_transaction_failure_rolls_back_and_can_retry(conn, service):
    state = _save(conn, [_text_card(content="回滚第一版")])
    first = _archive(conn, service, state=state, card_id="c_text")
    second = _archive(
        conn, service, state=_save(conn, [_text_card(content="回滚第二版")]), card_id="c_text"
    )
    _message(conn, message_id="msg_rollback")
    ref = _attach(conn, service, message_id="msg_rollback", archives=[first["archiveId"]])[0]

    # 真实事务内失败：UPDATE 被触发器 ABORT；必须整体回滚并给稳定 code。
    conn.execute(
        "CREATE TRIGGER r29_rebind_abort BEFORE UPDATE ON interactive_message_card_refs "
        "BEGIN SELECT RAISE(ABORT, 'r29 rebind failure'); END"
    )
    with pytest.raises(card_references.ReferenceFailed) as caught:
        card_references.rebind_reference(
            conn, ref["refId"], second["archiveId"], attachments=service
        )
    assert caught.value.code == "reference_failed"
    assert _ref_archive_id(conn, ref["refId"]) == first["archiveId"]
    detail = card_references.reference_detail(conn, ref["refId"], attachments=service)
    assert detail is not None and detail["version"] == 1

    conn.execute("DROP TRIGGER r29_rebind_abort")
    retried = card_references.rebind_reference(
        conn, ref["refId"], second["archiveId"], attachments=service
    )
    assert retried["changed"] is True
    assert _ref_archive_id(conn, ref["refId"]) == second["archiveId"]


# ---------------------------------------------------------------------------
# 只读入口：可改绑归档列表
# ---------------------------------------------------------------------------


def test_list_card_archives_filters_topic_and_never_exposes_paths(conn, service):
    state = _save(conn, [_text_card(content="版本一")])
    first = _archive(conn, service, state=state, card_id="c_text")
    second = _archive(
        conn, service, state=_save(conn, [_text_card(content="版本二")]), card_id="c_text"
    )
    other_topic = _archive(
        conn,
        service,
        state=_save(conn, [_text_card(content="版本三别的話題")]),
        card_id="c_text",
        topic_id=OTHER_TOPIC_ID,
    )

    payload = card_references.list_card_archives(
        conn,
        board_id=BOARD_ID,
        card_id="c_text",
        topic_id=TOPIC_ID,
        attachments=service,
    )
    assert payload["total"] == 2
    assert [item["version"] for item in payload["archives"]] == [2, 1]
    assert {item["archiveId"] for item in payload["archives"]} == {
        first["archiveId"],
        second["archiveId"],
    }
    assert all(item["selectable"] is True for item in payload["archives"])
    assert other_topic["archiveId"] not in {item["archiveId"] for item in payload["archives"]}
    keys = _all_keys(payload, set())
    assert "stored_path" not in keys and "source_path" not in keys and "path" not in keys

    everything = card_references.list_card_archives(
        conn, board_id=BOARD_ID, card_id="c_text", attachments=service
    )
    assert everything["total"] == 3


def test_rebind_and_archives_api_statuses(client, conn, service):
    state = _save(conn, [_text_card(content="接口第一版")])
    first = _archive(conn, service, state=state, card_id="c_text")
    second = _archive(
        conn, service, state=_save(conn, [_text_card(content="接口第二版")]), card_id="c_text"
    )
    _message(conn, message_id="msg_api")
    ref = _attach(conn, service, message_id="msg_api", archives=[first["archiveId"]])[0]

    listing = client.get(
        f"/api/interactive/boards/{BOARD_ID}/cards/c_text/archives",
        params={"topic_id": TOPIC_ID},
    )
    assert listing.status_code == 200, listing.text
    body = listing.json()
    assert body["cardId"] == "c_text"
    assert [item["version"] for item in body["archives"]] == [2, 1]

    rebind = client.post(
        f"/api/interactive/card-references/{ref['refId']}/rebind",
        json={"archiveId": second["archiveId"]},
    )
    assert rebind.status_code == 200, rebind.text
    body = rebind.json()
    assert body["changed"] is True and body["deduped"] is False
    assert body["reference"]["version"] == 2
    assert body["detail"]["content"] == "接口第二版"

    # 400：archiveId 非法
    bad = client.post(
        f"/api/interactive/card-references/{ref['refId']}/rebind",
        json={"archiveId": "../etc/passwd"},
    )
    assert bad.status_code == 400, bad.text
    assert "archiveId" in bad.json()["detail"]

    # 404：引用不存在 / 归档不存在
    assert (
        client.post(
            "/api/interactive/card-references/cref_missing/rebind",
            json={"archiveId": first["archiveId"]},
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/api/interactive/card-references/{ref['refId']}/rebind",
            json={"archiveId": "arch_missing"},
        ).status_code
        == 404
    )

    # 409：README 之外的目标版本不存在于同话题 -> 用跨话题归档验证
    cross = _archive(
        conn,
        service,
        state=_save(conn, [_text_card(content="接口第三版")]),
        card_id="c_text",
        topic_id=OTHER_TOPIC_ID,
    )
    conflict = client.post(
        f"/api/interactive/card-references/{ref['refId']}/rebind",
        json={"archiveId": cross["archiveId"]},
    )
    assert conflict.status_code == 409, conflict.text
    assert conflict.json()["detail"].startswith("topic_mismatch:")
    # 失败后原引用仍可 detail，且仍是成功改绑后的第二版
    detail = client.get(f"/api/interactive/card-references/{ref['refId']}")
    assert detail.status_code == 200
    assert detail.json()["version"] == 2
