"""R29-B 卡片归档与引用：定向用例（契约 docs/multi-board-20261207-contract.md §3）。

覆盖（与任务清单逐项对应）：

* 版本规则：内容变化才 +1；同内容复用归档；
* 移动 / 缩放 / 参与开关 / 重复引用不增版；
* 同名同大小但字节不同 -> 不同内容哈希 / 新版本；
* 同一消息重复引用去重（message_ref_summaries 一次批量返回）；
* detach 只改本条关联，归档与别的消息引用不动（重复调用幂等）；
* 删卡不删归档，历史仍可读；
* availability = readable | retryable | cleaned（只确认清理才 cleaned）；
* SQL 分页（COUNT + LIMIT/OFFSET）与归属错误；
* 写引用失败保留原消息、可重试且重试不重复归档；
* reference_board_cards 只认可信运行上下文 / 本轮读取账本里实际读到的版本。

用临时 SQLite + apply_migrations（real_migrations），本文件的表由迁移 87 模块 apply() 建；
不跑模型（工具直接调用，模型 fake 的等价物）。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from agent.api.server import create_app
from agent.config import Settings
from agent.credentials.store import MemoryKeyring
from agent.interactive import board_store, card_references, models, runtime, tool_models
from agent.interactive.board_tools import build_board_tools
from agent.storage.migration_r29_card_refs import apply as apply_card_refs_migration

pytestmark = pytest.mark.real_migrations

BOARD_ID = "board_refs"
OTHER_BOARD_ID = "board_other"
TOPIC_ID = "topic_refs"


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


def _card_in(state: dict, card_id: str) -> dict:
    for card in state.get("cards") or []:
        if card.get("id") == card_id:
            return dict(card)
    raise AssertionError("saved state has no card " + card_id)


def _text_card(*, content: str = "第一版内容", card_id: str = "c_text", title: str = "说明卡") -> dict:
    card = models.new_card("text", content, id=card_id, participation="included")
    card["meta"] = {**card.get("meta", {}), "title": title}
    return card


def _file_card(att, *, card_id: str = "c_file", title: str = "材料卡", name: str | None = None) -> dict:
    card = models.new_card("file", "这张材料用于核对归档", id=card_id, participation="included")
    card["meta"] = {
        "title": title,
        "file": {
            "name": name or att.original_name,
            "size": int(att.size_bytes),
            "attachmentId": att.id,
        },
    }
    return card


def _message(conn, *, message_id: str, turn_id: str = "turn_1", content: str = "请看这张卡") -> str:
    conn.execute(
        "INSERT INTO messages (id, fragment_id, role, content, content_type, model, raw, "
        "created_at, storage_tier, turn_id) "
        "VALUES (?, NULL, 'user', ?, 'text', NULL, '{}', ?, 'hot', ?)",
        (message_id, content, "2026-12-07T00:00:00+00:00", turn_id),
    )
    return message_id


def _ready_attachment(service, tmp_path: Path, *, sub: str, name: str, data: bytes):
    folder = tmp_path / sub
    folder.mkdir(parents=True, exist_ok=True)
    source = folder / name
    source.write_bytes(data)
    prepared = service.prepare(str(source), topic_id=TOPIC_ID)
    ready = service.run_prepare(prepared.id)
    assert ready.state == "ready", ready.state
    return ready


def _archive(conn, service, *, state: dict, card_id: str, board_id: str = BOARD_ID) -> dict:
    return card_references.archive_card(
        conn,
        board_id=board_id,
        topic_id=TOPIC_ID,
        card_id=card_id,
        state=state,
        attachments=service,
    )


def _archive_rows(conn, card_id: str, board_id: str = BOARD_ID) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM interactive_card_archives WHERE board_id = ? AND card_id = ? "
        "ORDER BY content_version",
        (board_id, card_id),
    ).fetchall()
    return [dict(row) for row in rows]


def _ref_rows(conn, message_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM interactive_message_card_refs WHERE message_id = ? ORDER BY created_at, id",
        (message_id,),
    ).fetchall()
    return [dict(row) for row in rows]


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
# 版本规则
# ---------------------------------------------------------------------------


def test_content_version_increments_only_on_content_change(conn, service):
    state = _save(conn, [_text_card(content="第一版内容")])
    first = _archive(conn, service, state=state, card_id="c_text")
    assert first["version"] == 1
    assert first["reused"] is False

    repeated = _archive(conn, service, state=state, card_id="c_text")
    assert repeated["archiveId"] == first["archiveId"]
    assert repeated["version"] == 1
    assert repeated["reused"] is True

    changed_state = _save(conn, [_text_card(content="第二版内容：增加了新的说明。")])
    second = _archive(conn, service, state=changed_state, card_id="c_text")
    assert second["version"] == 2
    assert second["archiveId"] != first["archiveId"]
    assert second["contentHash"] != first["contentHash"]

    rows = _archive_rows(conn, "c_text")
    assert [int(row["content_version"]) for row in rows] == [1, 2]
    # 历史版本内容保留：第 1 版仍是旧正文
    old = card_references.archive_detail(conn, first["archiveId"], attachments=service)
    assert old is not None and old["version"] == 1
    assert old["content"] == "第一版内容"


def test_move_size_participation_and_reference_repetition_do_not_bump_version(conn, service):
    _message(conn, message_id="msg_layout")
    state = _save(conn, [_text_card(content="布局无关内容")])
    first = _archive(conn, service, state=state, card_id="c_text")

    # x / y / w / h / folded / bookmarked / selection / display 都不是内容
    moved = _card_in(state, "c_text")
    moved.update({"x": 640.0, "y": 320.0, "w": 400.0, "h": 220.0, "folded": True, "bookmarked": True})
    moved["meta"] = {**moved.get("meta", {}), "display": {"width": 100, "height": 50}}
    state2 = _save(conn, [moved])
    assert _archive(conn, service, state=state2, card_id="c_text")["archiveId"] == first["archiveId"]
    assert _archive(conn, service, state=state2, card_id="c_text")["version"] == 1

    # 参与开关（included <-> excluded）不改变内容
    excluded = _card_in(state2, "c_text")
    excluded["participation"] = "excluded"
    state3 = _save(conn, [excluded])
    assert _archive(conn, service, state=state3, card_id="c_text")["archiveId"] == first["archiveId"]

    # 重复引用不增版、不重复挂载
    for _ in range(3):
        card_references.attach_to_message(
            conn,
            message_id="msg_layout",
            board_id=BOARD_ID,
            topic_id=TOPIC_ID,
            archives=[first["archiveId"]],
            attachments=service,
        )
    refs = _ref_rows(conn, "msg_layout")
    assert len(refs) == 1
    assert int(_archive_rows(conn, "c_text")[0]["content_version"]) == 1


def test_same_name_same_size_different_bytes_is_a_new_version(conn, service, tmp_path):
    att_one = _ready_attachment(
        service, tmp_path, sub="same-a", name="同名.txt", data=b"AAAAA"
    )
    att_two = _ready_attachment(
        service, tmp_path, sub="same-b", name="同名.txt", data=b"BBBBB"
    )
    assert att_one.original_name == att_two.original_name
    assert int(att_one.size_bytes) == int(att_two.size_bytes)
    assert att_one.id != att_two.id

    state = _save(conn, [_file_card(att_one)])
    first = _archive(conn, service, state=state, card_id="c_file")
    assert first["version"] == 1
    assert first["availability"] == "readable"

    replaced = _file_card(att_two)
    state2 = _save(conn, [replaced])
    second = _archive(conn, service, state=state2, card_id="c_file")
    assert second["version"] == 2
    assert second["contentHash"] != first["contentHash"]

    # 两份归档都能读到各自版本（第 1 版仍指向第一份真实副本）
    old = card_references.archive_detail(conn, first["archiveId"], attachments=service)
    new = card_references.archive_detail(conn, second["archiveId"], attachments=service)
    assert old is not None and new is not None
    assert old["file"]["available"] is True and new["file"]["available"] is True
    assert old["file"]["name"] == "同名.txt" and new["file"]["size"] == 5

    # 同内容复用托管副本：同一份附件再归档一次不会新增副本
    copies_before = conn.execute("SELECT COUNT(*) AS n FROM attachments").fetchone()["n"]
    _archive(conn, service, state=state2, card_id="c_file")
    copies_after = conn.execute("SELECT COUNT(*) AS n FROM attachments").fetchone()["n"]
    assert copies_after == copies_before


# ---------------------------------------------------------------------------
# 消息引用 / detach
# ---------------------------------------------------------------------------


def test_message_refs_are_deduped_and_summaries_are_batched(conn, service):
    _message(conn, message_id="msg_two")
    state = _save(conn, [_text_card(content="引用卡一"), _text_card(content="引用卡二", card_id="c_text_2")])
    first = _archive(conn, service, state=state, card_id="c_text")
    second = _archive(conn, service, state=state, card_id="c_text_2")

    attached = card_references.attach_to_message(
        conn,
        message_id="msg_two",
        board_id=BOARD_ID,
        topic_id=TOPIC_ID,
        archives=[first, second],
        attachments=service,
    )
    assert len(attached) == 2
    again = card_references.attach_to_message(
        conn,
        message_id="msg_two",
        board_id=BOARD_ID,
        topic_id=TOPIC_ID,
        archives=[first["archiveId"], second["archiveId"]],
        attachments=service,
    )
    assert [item["refId"] for item in again] == [item["refId"] for item in attached]
    assert len(_ref_rows(conn, "msg_two")) == 2

    summaries = card_references.message_ref_summaries(
        conn, ["msg_two", "msg_without_refs"], attachments=service
    )
    assert set(summaries) == {"msg_two", "msg_without_refs"}
    assert summaries["msg_without_refs"] == []
    items = summaries["msg_two"]
    assert len(items) == 2
    assert set(items[0]) == {
        "refId",
        "archiveId",
        "cardId",
        "version",
        "title",
        "kind",
        "availability",
    }
    assert {item["cardId"] for item in items} == {"c_text", "c_text_2"}


def test_detach_only_unlinks_this_reference(conn, service):
    _message(conn, message_id="msg_detach")
    _message(conn, message_id="msg_detach_other")
    state = _save(conn, [_text_card(content="保留的引用"), _text_card(content="要解绑的引用", card_id="c_text_2")])
    keep = _archive(conn, service, state=state, card_id="c_text")
    drop = _archive(conn, service, state=state, card_id="c_text_2")
    refs = card_references.attach_to_message(
        conn,
        message_id="msg_detach",
        board_id=BOARD_ID,
        topic_id=TOPIC_ID,
        archives=[keep, drop],
        attachments=service,
    )
    # 另一条消息也引用同一份归档：解绑本消息的引用，不能连带删掉它的关联或归档。
    other_refs = card_references.attach_to_message(
        conn,
        message_id="msg_detach_other",
        board_id=BOARD_ID,
        topic_id=TOPIC_ID,
        archives=[drop["archiveId"]],
        attachments=service,
    )
    assert len(other_refs) == 1
    other_ref_id = other_refs[0]["refId"]
    drop_ref = next(item for item in refs if item["cardId"] == "c_text_2")
    assert other_ref_id != drop_ref["refId"]

    first = card_references.detach_reference(conn, drop_ref["refId"])
    assert first["ok"] is True and first["detached"] is True
    assert first["changed"] is True

    summaries = card_references.message_ref_summaries(conn, ["msg_detach"], attachments=service)
    assert [item["cardId"] for item in summaries["msg_detach"]] == ["c_text"]

    detail = card_references.reference_detail(conn, drop_ref["refId"], attachments=service)
    assert detail is not None and detail["state"] == "detached"
    # 归档本身仍在（detach 不删归档）
    assert card_references.archive_detail(conn, drop["archiveId"], attachments=service) is not None

    second = card_references.detach_reference(conn, drop_ref["refId"])
    assert second["changed"] is False and second["detached"] is True

    # 另一条引用不受影响
    keep_ref = next(item for item in refs if item["cardId"] == "c_text")
    assert card_references.reference_detail(conn, keep_ref["refId"], attachments=service)["state"] == "active"
    # 另一条消息对同一归档的引用在首次解绑和幂等重试后都保留
    for _ in range(2):
        other_summaries = card_references.message_ref_summaries(
            conn, ["msg_detach_other"], attachments=service
        )
        assert [
            (item["refId"], item["archiveId"])
            for item in other_summaries["msg_detach_other"]
        ] == [(other_ref_id, drop["archiveId"])]
        other_detail = card_references.reference_detail(
            conn, other_ref_id, attachments=service
        )
        assert other_detail is not None and other_detail["state"] == "active"
    # 原始关联行保留历史：本消息的活动引用只剩 keep，drop 行明确为 detached 墓碑。
    other_rows = _ref_rows(conn, "msg_detach_other")
    assert [(row["id"], row["state"]) for row in other_rows] == [(other_ref_id, "active")]
    detach_rows = _ref_rows(conn, "msg_detach")
    assert sorted((row["id"], row["state"]) for row in detach_rows) == sorted(
        [(keep_ref["refId"], "active"), (drop_ref["refId"], "detached")]
    )
    assert conn.execute(
        "SELECT COUNT(*) AS n FROM interactive_card_archives WHERE id = ?",
        (drop["archiveId"],),
    ).fetchone()["n"] == 1


def test_deleted_card_keeps_history_readable(client, conn, service):
    _message(conn, message_id="msg_history")
    state = _save(conn, [_text_card(content="删卡前的正文", title="会被删掉的卡")])
    archived = _archive(conn, service, state=state, card_id="c_text")
    refs = card_references.attach_to_message(
        conn,
        message_id="msg_history",
        board_id=BOARD_ID,
        topic_id=TOPIC_ID,
        archives=[archived["archiveId"]],
        attachments=service,
    )

    # 删卡（不再出现在板面状态里）
    _save(conn, [])

    payload = client.get(
        "/api/interactive/boards/" + BOARD_ID + "/cards/c_text/references"
    ).json()
    assert payload["cardId"] == "c_text"
    assert payload["card"]["exists"] is False
    assert payload["card"]["title"] == "会被删掉的卡"
    assert payload["card"]["currentVersion"] == 1
    assert payload["total"] == 1
    assert payload["references"][0]["refId"] == refs[0]["refId"]

    detail = client.get("/api/interactive/card-references/" + refs[0]["refId"]).json()
    assert detail["availability"] == "readable"
    assert detail["content"] == "删卡前的正文"


# ---------------------------------------------------------------------------
# 文件可用性
# ---------------------------------------------------------------------------


def test_file_availability_readable_retryable_cleaned(conn, service, tmp_path):
    _message(conn, message_id="msg_file")
    att = _ready_attachment(service, tmp_path, sub="avail", name="材料.txt", data=b"hello")
    state = _save(conn, [_file_card(att)])
    archived = _archive(conn, service, state=state, card_id="c_file")
    refs = card_references.attach_to_message(
        conn,
        message_id="msg_file",
        board_id=BOARD_ID,
        topic_id=TOPIC_ID,
        archives=[archived["archiveId"]],
        attachments=service,
    )
    ref_id = refs[0]["refId"]

    readable = card_references.reference_detail(conn, ref_id, attachments=service)
    assert readable["availability"] == "readable"
    assert readable["file"]["available"] is True
    assert readable["file"]["downloadUrl"] == "/api/attachments/" + att.id + "/content"

    # 副本暂时读不到（文件被移走；行还在）-> retryable，不谎报已清理
    stored = Path(service.get(att.id, check=False).stored_path)
    aside = stored.with_name(stored.name + ".aside")
    stored.rename(aside)
    retryable = card_references.reference_detail(conn, ref_id, attachments=service)
    assert retryable["availability"] == "retryable"
    assert retryable["availabilityReason"]
    assert retryable["file"]["available"] is False
    assert "downloadUrl" not in retryable["file"]
    assert retryable["content"] == "这张材料用于核对归档"

    # 恢复副本 -> 又变回 readable（临时失败不等于清理）
    aside.rename(stored)
    assert card_references.reference_detail(conn, ref_id, attachments=service)["availability"] == "readable"

    # 既有删除/清理流程移除了附件行 -> cleaned：只保留历史标题，无预览/下载
    service.delete(att.id)
    cleaned = card_references.reference_detail(conn, ref_id, attachments=service)
    assert cleaned["availability"] == "cleaned"
    assert cleaned["title"] == "材料卡"
    assert cleaned["file"]["available"] is False
    assert "downloadUrl" not in cleaned["file"]
    assert cleaned["content"] != ""


def test_file_card_without_any_attachment_is_retryable_not_cleaned(conn, service):
    _message(conn, message_id="msg_no_att")
    card = models.new_card("file", "没有登记附件", id="c_no_att", participation="included")
    card["meta"] = {"title": "无附件卡", "file": {"name": "未知.txt", "size": 3}}
    state = _save(conn, [card])
    archived = _archive(conn, service, state=state, card_id="c_no_att")
    refs = card_references.attach_to_message(
        conn,
        message_id="msg_no_att",
        board_id=BOARD_ID,
        topic_id=TOPIC_ID,
        archives=[archived["archiveId"]],
        attachments=service,
    )
    detail = card_references.reference_detail(conn, refs[0]["refId"], attachments=service)
    assert detail["availability"] == "retryable"
    assert detail["file"]["available"] is False


# ---------------------------------------------------------------------------
# 分页 / 归属 / 重试
# ---------------------------------------------------------------------------


def test_retry_after_temporary_unreadable_file_reuses_version(conn, service, tmp_path):
    """临时读不到 -> retryable；恢复后重试复用**同一版本**并补真实托管副本（不增版）。"""
    folder = tmp_path / "retry"
    folder.mkdir(parents=True, exist_ok=True)
    source = folder / "暂时读不到.txt"
    source.write_bytes(b"retry-bytes")
    prepared = service.prepare(str(source), topic_id=TOPIC_ID)
    assert prepared.state == "prepared"

    state = _save(conn, [_file_card(prepared)])
    moved = source.with_name("moved-away.txt")
    source.rename(moved)
    first = _archive(conn, service, state=state, card_id="c_file")
    assert first["version"] == 1
    assert first["availability"] == "retryable"
    assert first["reused"] is False

    # 源文件恢复可读：重试必须复用同一归档 / 版本，并补上真实托管副本事实
    moved.rename(source)
    retried = _archive(conn, service, state=state, card_id="c_file")
    assert retried["archiveId"] == first["archiveId"]
    assert retried["version"] == 1
    assert retried["reused"] is True
    assert retried["availability"] == "readable"
    rows = _archive_rows(conn, "c_file")
    assert len(rows) == 1
    assert rows[0]["attachment_id"], "重试后应补上真实托管副本 id"
    assert rows[0]["content_hash"] == first["contentHash"]


def test_pagination_is_sql_side(client, conn, service):
    _message(conn, message_id="msg_page_0")
    state = None
    for index in range(5):
        state = _save(conn, [_text_card(content="第 " + str(index + 1) + " 版内容")])
        archived = _archive(conn, service, state=state, card_id="c_text")
        if index > 0:
            _message(conn, message_id="msg_page_" + str(index), content="第 " + str(index + 1) + " 轮")
        card_references.attach_to_message(
            conn,
            message_id="msg_page_" + str(index),
            board_id=BOARD_ID,
            topic_id=TOPIC_ID,
            archives=[archived["archiveId"]],
            attachments=service,
        )

    page_one = card_references.card_messages(conn, board_id=BOARD_ID, card_id="c_text", offset=0, limit=2, attachments=service)
    page_two = card_references.card_messages(conn, board_id=BOARD_ID, card_id="c_text", offset=2, limit=2, attachments=service)
    page_three = card_references.card_messages(conn, board_id=BOARD_ID, card_id="c_text", offset=4, limit=2, attachments=service)
    assert page_one["total"] == 5 == page_two["total"] == page_three["total"]
    assert len(page_one["references"]) == 2
    assert len(page_two["references"]) == 2
    assert len(page_three["references"]) == 1
    ids = [
        item["refId"]
        for page in (page_one, page_two, page_three)
        for item in page["references"]
    ]
    assert len(ids) == len(set(ids)) == 5
    assert page_one["card"]["exists"] is True
    assert page_one["card"]["currentVersion"] == 5
    assert page_one["offset"] == 0 and page_one["limit"] == 2

    http_page = client.get(
        "/api/interactive/boards/" + BOARD_ID + "/cards/c_text/references",
        params={"offset": 1, "limit": 2},
    ).json()
    assert http_page["total"] == 5
    assert len(http_page["references"]) == 2
    assert http_page["offset"] == 1 and http_page["limit"] == 2


def test_ownership_errors_and_http_404s(client, conn, service):
    assert client.get(
        "/api/interactive/boards/board_missing/cards/c_text/references"
    ).status_code == 404
    assert client.get("/api/interactive/card-references/cref_missing").status_code == 404
    assert client.post("/api/interactive/card-references/cref_missing/detach").status_code == 404

    _message(conn, message_id="msg_owner")
    state = _save(conn, [_text_card(content="归属核对")])
    archived = _archive(conn, service, state=state, card_id="c_text")

    with pytest.raises(card_references.BoardMismatch):
        card_references.attach_to_message(
            conn,
            message_id="msg_owner",
            board_id=OTHER_BOARD_ID,
            topic_id=TOPIC_ID,
            archives=[archived["archiveId"]],
            attachments=service,
        )
    # 零写入：跨板面拒绝后没有留下关联
    assert _ref_rows(conn, "msg_owner") == []

    other = card_references.card_messages(
        conn, board_id=OTHER_BOARD_ID, card_id="c_text", attachments=service
    )
    assert other["card"]["exists"] is False
    assert other["total"] == 0


def test_reference_write_failure_keeps_message_and_retry_is_idempotent(conn, service):
    message_id = _message(conn, message_id="msg_retry", content="原消息内容保持不变")
    state = _save(conn, [_text_card(content="重试幂等")])
    card = _card_in(state, "c_text")

    with pytest.raises(card_references.MessageNotFound):
        card_references.archive_and_attach(
            conn,
            board_id=BOARD_ID,
            topic_id=TOPIC_ID,
            message_id="msg_missing",
            cards=[card],
            attachments=service,
        )
    # 事务回滚：没有留下只有归档没有引用的半截状态
    assert _archive_rows(conn, "c_text") == []
    assert conn.execute(
        "SELECT content FROM messages WHERE id = ?", (message_id,)
    ).fetchone()["content"] == "原消息内容保持不变"

    first = card_references.archive_and_attach(
        conn,
        board_id=BOARD_ID,
        topic_id=TOPIC_ID,
        message_id=message_id,
        cards=[card],
        attachments=service,
    )
    second = card_references.archive_and_attach(
        conn,
        board_id=BOARD_ID,
        topic_id=TOPIC_ID,
        message_id=message_id,
        cards=[card],
        attachments=service,
    )
    assert len(first) == len(second) == 1
    assert first[0]["archiveId"] == second[0]["archiveId"]
    assert first[0]["refId"] == second[0]["refId"]
    assert len(_archive_rows(conn, "c_text")) == 1
    assert len(_ref_rows(conn, message_id)) == 1
    assert conn.execute(
        "SELECT content FROM messages WHERE id = ?", (message_id,)
    ).fetchone()["content"] == "原消息内容保持不变"


# ---------------------------------------------------------------------------
# 模型引用工具
# ---------------------------------------------------------------------------


def test_reference_tool_uses_trusted_turn_and_this_turn_read_versions(client, conn, service):
    """引用只认**本轮读取账本**：先 board_read_cards，再 reference_board_cards。

    R29 修复轮 B：旧实现允许「只给卡 ID 就按当前可见板面 / 本话题归档挂引用」，
    用户随后保存的新版本会被误挂到旧讨论上；现在只认本轮实际读到的版本，
    没读到的卡 / 上一轮的读取事实一律拒绝且零写入。
    """
    _save(conn, [_text_card(content="工具要引用的卡")])
    _message(conn, message_id="msg_tool", turn_id="turn_tool")
    ctx = client.app.state.ctx
    tools = {item.name: item for item in build_board_tools(ctx)}
    read_tool = tools["board_read_cards"]
    tool = tools["reference_board_cards"]
    token = runtime.set_board_turn(
        runtime.BoardTurnContext(
            turn_id="turn_tool",
            mode=runtime.MODE_INTERACTIVE,
            board_id=BOARD_ID,
            topic_id=TOPIC_ID,
        )
    )
    try:
        # 没读就引用 → 明确失败（零写入），不按当前可见卡猜版本
        unread = asyncio.run(tool.run(card_ids=["c_text"]))
        assert unread.ok is False
        assert unread.code == "reference_not_read"
        assert _ref_rows(conn, "msg_tool") == []

        async def scenario():
            read = await read_tool.run(card_ids=["c_text"])
            assert read.ok is True, read.error
            first = await tool.run(card_ids=["c_text"])
            repeated = await tool.run(card_ids=["c_text"], note="同一张卡")
            rejected = await tool.run(card_ids=["c_not_here"])
            return read, first, repeated, rejected

        read, result, repeated, rejected = asyncio.run(scenario())
        assert result.ok is True, result.error
        assert result.code == "card_references_attached"
        assert result.data["message_id"] == "msg_tool"
        assert result.data["refs"][0]["cardId"] == "c_text"
        assert result.data["refs"][0]["version"] == 1
        # 引用锁定的是**本轮读到的那一版**（对象版本由板面基线决定，不在这里假设具体数字）
        assert result.data["items"][0]["cardVersion"] == read.data["cards"][0]["version"]

        assert repeated.ok is True, repeated.error
        assert repeated.data["refs"][0]["refId"] == result.data["refs"][0]["refId"]
        assert len(_ref_rows(conn, "msg_tool")) == 1

        assert rejected.ok is False
        assert rejected.code == "reference_not_read"

        # 删掉当前卡之后：本轮没有读到它，不能用编号猜 → 拒绝，且没有写入
        _save(conn, [])
        _message(conn, message_id="msg_tool_2", turn_id="turn_tool_2", content="继续讨论刚才那张卡")
        token2 = runtime.set_board_turn(
            runtime.BoardTurnContext(
                turn_id="turn_tool_2",
                mode=runtime.MODE_INTERACTIVE,
                board_id=BOARD_ID,
                topic_id=TOPIC_ID,
            )
        )
        try:
            deleted = asyncio.run(tool.run(card_ids=["c_text"]))
        finally:
            runtime.reset_board_turn(token2)
        assert deleted.ok is False
        assert deleted.code == "reference_not_read"
        assert deleted.data["zero_writes"] is True
        assert _ref_rows(conn, "msg_tool_2") == []
        assert len(_archive_rows(conn, "c_text")) == 1
    finally:
        runtime.reset_board_turn(token)

    # 普通模式（没有可信绑定）一律拒绝
    normal = asyncio.run(tool.run(card_ids=["c_text"]))
    assert normal.ok is False
    assert normal.code == "interactive_unavailable"


def test_reference_tool_argument_model_is_registered():
    model = tool_models.TOOL_ARG_MODELS["reference_board_cards"]
    assert model.__name__ == "BoardReferenceCardsArgs"
    schema = tool_models.tool_argument_schemas()["reference_board_cards"]
    assert "card_ids" in schema["properties"]
    assert "note" in schema["properties"]
    with pytest.raises(ValidationError):
        model(card_ids=[])
    with pytest.raises(ValidationError):
        model(card_ids=["c1"], note="x" * (tool_models.MAX_NOTE_CHARS + 1))


def test_archive_detail_never_exposes_storage_paths(conn, service, tmp_path):
    att = _ready_attachment(service, tmp_path, sub="paths", name="路径.txt", data=b"path-check")
    state = _save(conn, [_file_card(att)])
    archived = _archive(conn, service, state=state, card_id="c_file")
    detail = card_references.archive_detail(conn, archived["archiveId"], attachments=service)
    assert detail is not None
    keys = _all_keys(detail, set())
    assert "stored_path" not in keys
    assert "source_path" not in keys
    assert "storedPath" not in keys
    assert "sourcePath" not in keys
    serialized = json.dumps(detail, ensure_ascii=False)
    assert str(tmp_path) not in serialized
    assert str(tmp_path / "data") not in serialized
