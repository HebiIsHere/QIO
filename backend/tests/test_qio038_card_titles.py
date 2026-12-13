# -*- coding: utf-8 -*-
"""#5 回归：文字卡 / 文件卡的引用标题（显示名称）。

覆盖现有覆盖锁不住的三种具体回归：

1. 没有 meta.title 的文字卡，归档标题由**正文首行**推导（去 markdown 记号、截断）；
   没有 meta.title 的文件卡由**当时文件名**推导 —— 两张卡在引用入口不再都显示
   「未命名卡片」；
2. 旧归档（本修复之前写入、title 为空）从**归档自己的快照**兼容推导标题，
   不读当前卡片；当前卡片后来改名 / 改内容，旧引用的名称不变；
3. 标题取自**被引用的那一版**：同一张卡第 2 版改名后，第 1 版引用仍是第 1 版的名称。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from agent.interactive import board_store, card_references, models
from agent.services.attachments import AttachmentService
from agent.storage.migration_r29_card_refs import apply as apply_card_refs_migration

pytestmark = pytest.mark.real_migrations

BOARD_ID = "board_titles"
TOPIC_ID = "topic_titles"


@pytest.fixture()
def conn(db_conn):
    apply_card_refs_migration(db_conn)
    yield db_conn


@pytest.fixture()
def service(conn, tmp_path: Path) -> AttachmentService:
    return AttachmentService(conn, tmp_path)


def _save(conn, cards: list[dict]) -> dict:
    state = {
        "boardId": BOARD_ID,
        "cards": cards,
        "groups": [],
        "links": [],
        "selection": [],
    }
    return board_store.save_board(conn, BOARD_ID, state)["state"]


def _message(conn, message_id: str) -> str:
    conn.execute(
        "INSERT INTO messages (id, fragment_id, role, content, content_type, model, raw, "
        "created_at, storage_tier, turn_id) "
        "VALUES (?, NULL, 'user', '请看这两张卡', 'text', NULL, '{}', "
        "'2026-12-13T00:00:00+00:00', 'hot', 'turn_titles')",
        (message_id,),
    )
    return message_id


def _ready_file(service: AttachmentService, tmp_path: Path):
    source = tmp_path / "fixture.txt"
    source.write_bytes("A01：12.8 MPa\n".encode("utf-8"))
    return service.run_prepare(service.prepare(str(source), topic_id=TOPIC_ID).id)


def _text_card(content: str, *, card_id: str = "c_text", title: str | None = None) -> dict:
    card = models.new_card("text", content, id=card_id, participation="included")
    card["meta"] = dict(card.get("meta") or {})
    if title is not None:
        card["meta"]["title"] = title
    return card


def _file_card(att, *, card_id: str = "c_file", title: str | None = None) -> dict:
    card = models.new_card("file", "文件卡自身说明", id=card_id, participation="included")
    block = {"name": "fixture.txt", "size": int(att.size_bytes), "attachmentId": att.id}
    card["meta"] = {"name": "fixture.txt", "file": block}
    if title is not None:
        card["meta"]["title"] = title
    return card


def _archive(conn, service, *, card_id: str, state: dict | None = None) -> dict:
    return card_references.archive_card(
        conn,
        board_id=BOARD_ID,
        topic_id=TOPIC_ID,
        card_id=card_id,
        state=state,
        attachments=service,
    )


def test_card_title_prefers_explicit_then_body_first_line_then_file_name():
    # 显式标题永远优先
    assert card_references.card_title(_text_card("正文首行", title="显式标题")) == "显式标题"
    # 正文首行：去掉 heading 记号 / 行内强调 / 链接地址
    assert (
        card_references.card_title(_text_card("# 冷却水压力记录\n\nA01：12.8 MPa"))
        == "冷却水压力记录"
    )
    assert (
        card_references.card_title(_text_card("> **重点**：见 [记录](https://x.test/a)"))
        == "重点：见 记录"
    )
    # 空行跳过，继续往下找第一行有内容的文字
    assert card_references.card_title(_text_card("\n\nA01：12.8 MPa")) == "A01：12.8 MPa"
    # 过长截断（仍是一行，带省略号）
    long_title = card_references.card_title(_text_card("这是一行非常长的正文标题" * 8))
    assert long_title.endswith("…")
    assert len(long_title) <= card_references._TITLE_MAX_CHARS

    class _Att:
        size_bytes = 18
        id = "att_fake"
        original_name = "fixture.txt"

    # 文件卡：没有显式标题时用文件名；有显式标题时优先
    assert card_references.card_title(_file_card(_Att(), title=None)) == "fixture.txt"
    assert card_references.card_title(_file_card(_Att(), title="压力记录")) == "压力记录"
    # 没有任何可用名称：返回空串（兜底文案由界面决定，后端不编造名称）
    empty = models.new_card("file", "", id="c_empty", participation="included")
    empty["meta"] = {"file": {"attachmentId": "att_x"}}
    assert card_references.card_title(empty) == ""


def test_reference_entries_distinguish_text_and_file_cards(conn, service, tmp_path):
    _message(conn, "msg_titles")
    att = _ready_file(service, tmp_path)
    text_card = _text_card("冷却水压力记录\n\nA01：12.8 MPa")
    file_card = _file_card(att)
    state = _save(conn, [text_card, file_card])

    text_archive = _archive(conn, service, card_id="c_text", state=state)
    file_archive = _archive(conn, service, card_id="c_file", state=state)
    # 归档时就把推导标题冻结进 title 列（不是展示层临时算）
    assert text_archive["title"] == "冷却水压力记录"
    assert file_archive["title"] == "fixture.txt"

    refs = card_references.attach_to_message(
        conn,
        message_id="msg_titles",
        board_id=BOARD_ID,
        topic_id=TOPIC_ID,
        archives=[text_archive, file_archive],
        attachments=service,
    )
    summaries = card_references.message_ref_summaries(
        conn, ["msg_titles"], attachments=service
    )["msg_titles"]
    assert {item["cardId"]: item["title"] for item in summaries} == {
        "c_text": "冷却水压力记录",
        "c_file": "fixture.txt",
    }
    # 详情入口同一份标题
    for ref in refs:
        detail = card_references.reference_detail(
            conn, ref["refId"], attachments=service
        )
        assert detail is not None
        assert detail["title"] in ("冷却水压力记录", "fixture.txt")
        assert detail["title"] != ""


def test_old_archive_without_title_derives_from_archive_snapshot_and_stays_stable(
    conn, service, tmp_path
):
    """旧归档 title 为空：按归档快照推导；当前卡片改名 / 改内容后旧引用名称不变。"""
    _message(conn, "msg_old_title")
    att = _ready_file(service, tmp_path)
    old_state = _save(
        conn,
        [
            _text_card("旧版正文第一行\n\n旧版第二行"),
            _file_card(att),
        ],
    )
    text_archive = _archive(conn, service, card_id="c_text", state=old_state)
    file_archive = _archive(conn, service, card_id="c_file", state=old_state)
    # 模拟修复前写入的旧归档：title 列是空串
    conn.execute(
        "UPDATE interactive_card_archives SET title = '' WHERE id IN (?, ?)",
        (text_archive["archiveId"], file_archive["archiveId"]),
    )
    refs = card_references.attach_to_message(
        conn,
        message_id="msg_old_title",
        board_id=BOARD_ID,
        topic_id=TOPIC_ID,
        archives=[text_archive["archiveId"], file_archive["archiveId"]],
        attachments=service,
    )
    summaries = card_references.message_ref_summaries(
        conn, ["msg_old_title"], attachments=service
    )["msg_old_title"]
    assert {item["cardId"]: item["title"] for item in summaries} == {
        "c_text": "旧版正文第一行",
        "c_file": "fixture.txt",
    }

    # 旧归档详情（历史版本阅读）与改绑候选也使用同一份推导标题
    detail = card_references.reference_detail(conn, refs[0]["refId"], attachments=service)
    assert detail is not None and detail["title"] == "旧版正文第一行"
    audit = card_references.archive_detail(
        conn, text_archive["archiveId"], attachments=service
    )
    assert audit is not None and audit["title"] == "旧版正文第一行"
    options = card_references.list_card_archives(
        conn, board_id=BOARD_ID, card_id="c_text", attachments=service
    )["archives"]
    assert options[0]["title"] == "旧版正文第一行"

    # 当前卡片改名 + 改内容：旧引用与旧归档的名称都不跟着变
    changed_state = _save(
        conn,
        [
            _text_card("全新的正文第一行", title="新标题"),
            _file_card(att, title="新文件卡标题"),
        ],
    )
    _archive(conn, service, card_id="c_text", state=changed_state)
    summaries_after = card_references.message_ref_summaries(
        conn, ["msg_old_title"], attachments=service
    )["msg_old_title"]
    assert {item["cardId"]: item["title"] for item in summaries_after} == {
        "c_text": "旧版正文第一行",
        "c_file": "fixture.txt",
    }


def test_new_reference_uses_title_of_the_referenced_version(conn, service, tmp_path):
    """同一张卡第 1 版 / 第 2 版内容不同：两条引用各自显示被引用版本的名称。"""
    _message(conn, "msg_versions")
    state_v1 = _save(conn, [_text_card("第一版标题行\n\n第一版正文")])
    ref_v1 = _archive(conn, service, card_id="c_text", state=state_v1)
    state_v2 = _save(conn, [_text_card("第二版标题行\n\n第二版正文")])
    ref_v2 = _archive(conn, service, card_id="c_text", state=state_v2)
    assert ref_v1["title"] == "第一版标题行"
    assert ref_v2["title"] == "第二版标题行"
    assert ref_v1["version"] == 1 and ref_v2["version"] == 2
    card_references.attach_to_message(
        conn,
        message_id="msg_versions",
        board_id=BOARD_ID,
        topic_id=TOPIC_ID,
        archives=[ref_v1["archiveId"], ref_v2["archiveId"]],
        attachments=service,
    )
    items = card_references.message_ref_summaries(
        conn, ["msg_versions"], attachments=service
    )["msg_versions"]
    assert {item["version"]: item["title"] for item in items} == {
        1: "第一版标题行",
        2: "第二版标题行",
    }
