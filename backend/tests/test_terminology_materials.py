# -*- coding: utf-8 -*-
"""术语接入：每段文字属于哪个对象（QIO 产品术语规范 · 模型可见载荷）。

同一句「备注 / 说明」在互动板上是不同对象，模型必须能从**本轮请求**或**工具结果**
分清它们，而不是把它们混成一段「备注」：

* 文字卡正文      —— 卡片 kind="text" 的 content；材料条目的 text
* 文件卡自身说明  —— 卡片 kind="file" 的 content（**不是**源文件正文）
* 文件卡用户说明  —— 附件记录上的 user_note（file_ref / 材料条目）
* 提交备注        —— 整次提交的 delivery.note（submission_turn_message）
* 卡片引用说明    —— reference_board_cards 的 note（引用缘由，不是卡片正文）
* 源文件正文      —— 材料 / 附件读取真正返回的 text

本文件用四段彼此不同的短文字 + 一条不同的引用说明钉住：

1. submission_turn_message 用「新增文字卡：…」表达正文、用「提交备注：…」表达整次提交
   的备注，且不出现内部事件名 note_added；旧 note_added 事件仍由 diff_states 产出；
2. board_read_cards / _card_snapshot 的卡片 content 带 content_scope；file_ref 带
   user_note_scope 与 user_note_state（provided / empty / unavailable 三种不同事实）；
3. 材料条目：文字卡 text = 文字卡正文；文件卡 text = 源文件正文 + 用户说明各归各位；
   源文件不可读时仍 read=false / reason，但用户说明不丢；
4. 提交快照源文件 stale 时仍带用户说明，且不把 stale 说成已读、不用说明冒充正文；
5. 理解上下文（模型可见 JSON）里 changes 带 kind_label、requirement 带 text_scope /
   note_scope、材料条目带 content_scope。

运行：cd backend; & ./.venv/Scripts/python.exe -m pytest tests/test_terminology_materials.py -q
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path

import pytest

from agent import prompts
from agent.interactive import (
    board_store,
    card_references,
    materials,
    models,
    runtime,
    submission,
    understanding,
)
from agent.interactive.board_tools import _card_snapshot, build_board_tools
from agent.services.attachments import AttachmentService

BOARD = "board_terminology"
SUB = "sub_terminology"
TURN = "turn_terminology"
TOPIC = "topic_terminology"

#: 四段彼此不同的短文字（都远小于摘要 24 字上限，断言逐字可见）。
TEXT_CARD_BODY = "文字卡正文：把这三份材料按时间排序"
FILE_CARD_SELF = "文件卡自身说明：封面上的那句话"
FILE_USER_NOTE = "文件卡用户说明：这份才是最终版"
SUBMISSION_NOTE = "提交备注：先看第二份材料"
SOURCE_BODY = "源文件正文：第一行\n源文件正文：第二行"
REFERENCE_NOTE = "卡片引用说明：讨论时引用这张卡"


# ---------------------------------------------------------------------------
# 夹具与构造器
# ---------------------------------------------------------------------------


@pytest.fixture()
def svc(db_conn: sqlite3.Connection, tmp_path: Path) -> AttachmentService:
    return AttachmentService(db_conn, tmp_path / "data")


def _text_card(content: str = TEXT_CARD_BODY, *, card_id: str = "c_text") -> dict:
    return models.new_card(
        "text", content, id=card_id, participation=models.PARTICIPATION_INCLUDED
    )


def _file_card(
    att_id: str | None,
    *,
    card_id: str,
    content: str = FILE_CARD_SELF,
    name: str = "材料.txt",
    size: int | None = None,
) -> dict:
    block: dict = {"name": name}
    if att_id:
        block["attachmentId"] = att_id
        if size is not None:
            block["size"] = int(size)
    card = models.new_card("file", content, id=card_id)
    card["meta"] = {"title": name, "file": block}
    return card


def _source_attachment(
    svc: AttachmentService,
    tmp_path: Path,
    *,
    name: str = "材料.txt",
    body: bytes | str = SOURCE_BODY,
    user_note: str = "",
):
    """登记一份真实可读的源文件（register_source：不复制，读的就是这个文件）。"""
    source = tmp_path / ("src-" + name)
    source.write_bytes(body.encode("utf-8") if isinstance(body, str) else body)
    att = svc.register_source(
        path=str(source),
        source_kind="desktop_path",
        topic_id=TOPIC,
        user_note=user_note,
    )
    assert att.state == "ready", (att.state, att.error)
    return att, source


def _save(
    conn: sqlite3.Connection, cards: list[dict], *, board_id: str = BOARD
) -> dict:
    board_store.ensure_board(conn, board_id=board_id)
    state = models.empty_state(board_id)
    state["cards"] = list(cards)
    board_store.save_board(conn, board_id, state, reason="test")
    return board_store.current_state(conn, board_id)


def _record_submission(
    conn: sqlite3.Connection,
    state: dict,
    *,
    submission_id: str = SUB,
    expressions: list[dict] | None = None,
    note: str = "",
    svc: AttachmentService | None = None,
) -> dict:
    """落一条真实形状的提交记录（材料版本 = 提交受理时冻结的 sha256）。"""
    snapshot = submission.project_snapshot(state)
    if svc is not None:
        snapshot = materials.stamp_snapshot_material_versions(
            conn, snapshot, attachments=svc
        )
    conn.execute(
        "INSERT OR REPLACE INTO board_submissions (id, board_id, seq, status,"
        " before_state, after_state, visible, expressions, baseline, delivery,"
        " content_hash, error, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            submission_id,
            BOARD,
            1,
            "succeeded",
            models.dumps(models.empty_state(BOARD)),
            models.dumps(snapshot),
            models.dumps(snapshot),
            models.dumps(list(expressions or [])),
            "{}",
            models.dumps({"note": note}),
            "",
            None,
            models.now_iso(),
        ),
    )
    return snapshot


class _FakeApp:
    """板面工具的最小宿主：连接 + 附件服务（_attachments 认这两个入口）。"""

    def __init__(self, conn: sqlite3.Connection, attachments: AttachmentService | None = None):
        self.conn = conn
        self.attachments = attachments


def _tools(conn: sqlite3.Connection, svc: AttachmentService | None = None) -> dict:
    return {tool.name: tool for tool in build_board_tools(_FakeApp(conn, svc))}


@contextmanager
def _bound(*, board_id: str = BOARD):
    token = runtime.set_board_turn(
        runtime.BoardTurnContext(
            turn_id=TURN,
            mode=runtime.MODE_INTERACTIVE,
            board_id=board_id,
            submission_id="",
            topic_id=TOPIC,
            attempt=1,
        )
    )
    try:
        yield
    finally:
        runtime.reset_board_turn(token)


@contextmanager
def _bound_submission(submission_id: str):
    """本轮绑定提交的读卡上下文：与生产 TurnContext 的 board_submission_id 同义。"""
    token = runtime.set_board_turn(
        runtime.BoardTurnContext(
            turn_id=TURN,
            mode=runtime.MODE_INTERACTIVE,
            board_id=BOARD,
            submission_id=submission_id,
            topic_id=TOPIC,
            attempt=1,
        )
    )
    try:
        yield
    finally:
        runtime.reset_board_turn(token)


def _message(conn: sqlite3.Connection, *, message_id: str = "msg_terminology") -> str:
    """本轮真实用户消息（引用工具只挂到台账里的这条消息上）。"""
    conn.execute(
        "INSERT INTO messages (id, fragment_id, role, content, content_type, model, raw, "
        "created_at, storage_tier, turn_id) "
        "VALUES (?, NULL, 'user', ?, 'text', NULL, '{}', ?, 'hot', ?)",
        (message_id, "请读一下这几张卡", models.now_iso(), TURN),
    )
    return message_id


# ---------------------------------------------------------------------------
# 1) 提交消息：文字卡正文 vs 提交备注
# ---------------------------------------------------------------------------


def test_submission_message_names_text_card_body_and_submission_note() -> None:
    """「新增文字卡：<正文>」与「提交备注：<备注>」是两行、两个对象，不出现内部事件名。"""
    after = {"cards": [_text_card()], "groups": [], "links": [], "selection": []}
    expressions = submission.diff_states({"cards": []}, after)
    # 旧内部事件名继续产出（事件名不改）；模型消息里不出现它。
    assert [item["kind"] for item in expressions] == ["note_added"]

    message = submission.submission_turn_message(
        board_id=BOARD,
        submission_id=SUB,
        after=after,
        expressions=expressions,
        note=SUBMISSION_NOTE,
    )
    change_line = [line for line in message.splitlines() if line.startswith("- ")][0]
    note_line = [line for line in message.splitlines() if line.startswith("提交备注：")][0]
    assert change_line == "- 新增文字卡：" + TEXT_CARD_BODY
    assert note_line == "提交备注：" + SUBMISSION_NOTE
    # 内部事件名与旧的「用户备注」文案都不该出现在模型可见文本里。
    assert "note_added" not in message
    assert "用户备注" not in message
    # 两段文字不互相冒充（正文不进备注行，备注不进改动行）。
    assert SUBMISSION_NOTE not in change_line
    assert TEXT_CARD_BODY not in note_line


def test_legacy_note_added_event_still_degrades_to_new_text_card_wording() -> None:
    """旧记录里存的 note_added 表达式重新进消息时仍表达为「新增文字卡」。"""
    legacy = [
        {
            "id": "e1",
            "kind": "note_added",
            "cardIds": ["c_text"],
            "summary": "新增文字卡：" + TEXT_CARD_BODY,
        },
    ]
    message = submission.submission_turn_message(
        board_id=BOARD,
        submission_id=SUB,
        after={"cards": [_text_card()], "groups": [], "links": [], "selection": []},
        expressions=legacy,
        note="",
    )
    assert "- 新增文字卡：" + TEXT_CARD_BODY in message
    assert "note_added" not in message


# ---------------------------------------------------------------------------
# 2) 读卡工具：content_scope + file_ref 的用户说明状态
# ---------------------------------------------------------------------------


async def test_board_read_cards_labels_content_and_file_user_note(
    db_conn: sqlite3.Connection, svc: AttachmentService, tmp_path: Path
) -> None:
    noted, _ = _source_attachment(svc, tmp_path, name="有说明.txt", user_note=FILE_USER_NOTE)
    silent, _ = _source_attachment(svc, tmp_path, name="没说明.txt", user_note="")
    _save(
        db_conn,
        [
            _text_card(),
            _file_card(noted.id, card_id="c_file_note", size=noted.size_bytes),
            _file_card(
                silent.id,
                card_id="c_file_silent",
                name="没说明.txt",
                size=silent.size_bytes,
            ),
            _file_card(None, card_id="c_file_ghost", name="未关联.txt"),
        ],
    )
    with _bound():
        read = await _tools(db_conn, svc)["board_read_cards"].run()
    assert read.ok is True, read.error
    by_id = {item["id"]: item for item in read.data["cards"]}

    text = by_id["c_text"]
    assert text["content"] == TEXT_CARD_BODY
    assert text["content_scope"] == "文字卡正文"

    noted_card = by_id["c_file_note"]
    assert noted_card["content"] == FILE_CARD_SELF
    assert noted_card["content_scope"] == "文件卡自身说明", "文件卡的 content 不是源文件正文"
    ref = noted_card["file_ref"]
    assert ref["user_note"] == FILE_USER_NOTE
    assert ref["user_note_scope"] == "文件卡用户说明"
    assert ref["user_note_state"] == "provided"
    # 卡片自身说明、用户说明、源文件正文互不冒充。
    assert FILE_USER_NOTE not in noted_card["content"]
    assert SOURCE_BODY not in noted_card["content"]
    assert TEXT_CARD_BODY not in ref["user_note"]

    silent_card = by_id["c_file_silent"]
    assert silent_card["file_ref"]["user_note"] == ""
    assert silent_card["file_ref"]["user_note_state"] == "empty", "用户确实没写说明"

    ghost_card = by_id["c_file_ghost"]
    assert ghost_card["file_ref"]["missing_reason"], "引用不可用必须如实说原因"
    assert ghost_card["file_ref"]["user_note_state"] == "unavailable", (
        "读不到附件记录 ≠ 用户没写说明"
    )
    assert (
        ghost_card["file_ref"]["user_note_state"]
        != silent_card["file_ref"]["user_note_state"]
    )


def test_card_snapshot_labels_card_content_scope(
    svc: AttachmentService, tmp_path: Path
) -> None:
    """_card_snapshot（写工具回执）同样带 content_scope 与用户说明状态。"""
    noted, _ = _source_attachment(svc, tmp_path, name="写工具.txt", user_note=FILE_USER_NOTE)
    reply = models.new_card(models.REPLY_KIND, "成果卡正文：这一版结论", id="c_reply")
    assert _card_snapshot(_text_card(), attachment_service=svc)["content_scope"] == "文字卡正文"
    assert _card_snapshot(reply, attachment_service=svc)["content_scope"] == "成果卡正文"
    file_snap = _card_snapshot(_file_card(noted.id, card_id="c_f"), attachment_service=svc)
    assert file_snap["content_scope"] == "文件卡自身说明"
    assert file_snap["file_ref"]["user_note"] == FILE_USER_NOTE
    assert file_snap["file_ref"]["user_note_scope"] == "文件卡用户说明"
    assert file_snap["file_ref"]["user_note_state"] == "provided"
    ghost = _card_snapshot(_file_card(None, card_id="c_g"), attachment_service=svc)
    assert ghost["file_ref"]["user_note_state"] == "unavailable"
    # 附件服务不可用时同样是「无法确认」，不能变成「用户没写说明」。
    no_service = _card_snapshot(_file_card(noted.id, card_id="c_n"), attachment_service=None)
    assert no_service["file_ref"]["user_note_state"] == "unavailable"


# ---------------------------------------------------------------------------
# 3) 材料条目：文字卡正文 / 源文件正文 / 文件卡用户说明
# ---------------------------------------------------------------------------


def test_materials_keep_text_card_body_and_source_file_apart(
    db_conn: sqlite3.Connection, svc: AttachmentService, tmp_path: Path
) -> None:
    noted, _ = _source_attachment(svc, tmp_path, user_note=FILE_USER_NOTE)
    text_card = _text_card()
    file_card = _file_card(noted.id, card_id="c_file", size=noted.size_bytes)
    entries = materials.resolve_materials(
        db_conn,
        state={"cards": [text_card, file_card], "groups": [], "links": [], "selection": []},
        cards=[text_card, file_card],
        attachments=svc,
    )
    by_card = {entry["cardId"]: entry for entry in entries}

    text_entry = by_card["c_text"]
    assert text_entry["text"] == TEXT_CARD_BODY
    assert text_entry["content_scope"] == "文字卡正文"

    file_entry = by_card["c_file"]
    assert file_entry["read"] is True
    assert SOURCE_BODY.splitlines()[0] in file_entry["text"], "文件卡条目的 text 是源文件正文"
    assert file_entry["content_scope"] == "源文件正文"
    assert FILE_USER_NOTE not in file_entry["text"], "用户说明不是源文件正文"
    assert file_entry["user_note"] == FILE_USER_NOTE
    assert file_entry["user_note_scope"] == "文件卡用户说明"
    assert file_entry["user_note_state"] == "provided"
    assert SOURCE_BODY.splitlines()[0] not in file_entry["user_note"]


def test_unreadable_source_keeps_user_note_but_not_as_body(
    db_conn: sqlite3.Connection, svc: AttachmentService, tmp_path: Path
) -> None:
    att, _ = _source_attachment(
        svc, tmp_path, name="安装包.exe", body=b"MZ not a document", user_note=FILE_USER_NOTE
    )
    card = _file_card(att.id, card_id="c_exe", name="安装包.exe")
    entry = materials.resolve_materials(
        db_conn,
        state={"cards": [card], "groups": [], "links": [], "selection": []},
        cards=[card],
        attachments=svc,
    )[0]
    assert entry["read"] is False
    assert entry["text"] == "", "没读到正文时 text 必须是空串"
    assert entry["reason"], "不可读必须给可读原因"
    assert entry["content_scope"] == "源文件正文"
    assert entry["user_note"] == FILE_USER_NOTE, "附件记录在，用户说明就要如实给出"
    assert entry["user_note_scope"] == "文件卡用户说明"
    assert entry["user_note_state"] == "provided"

    ghost_card = _file_card(None, card_id="c_no_att")
    ghost = materials.resolve_materials(
        db_conn,
        state={"cards": [ghost_card], "groups": [], "links": [], "selection": []},
        cards=[ghost_card],
        attachments=svc,
    )[0]
    assert ghost["read"] is False
    assert ghost["user_note"] == ""
    assert ghost["user_note_state"] == "unavailable", "没有附件记录时无法确认用户说明"


# ---------------------------------------------------------------------------
# 4) 提交快照：源文件 stale 仍带用户说明，但不冒充已读
# ---------------------------------------------------------------------------


def test_submission_snapshot_stale_source_keeps_user_note(
    db_conn: sqlite3.Connection, svc: AttachmentService, tmp_path: Path
) -> None:
    noted, source = _source_attachment(svc, tmp_path, user_note=FILE_USER_NOTE)
    state = _save(
        db_conn,
        [_text_card(), _file_card(noted.id, card_id="c_file", size=noted.size_bytes)],
    )
    expressions = submission.diff_states({"cards": []}, state)
    _record_submission(db_conn, state, expressions=expressions, note=SUBMISSION_NOTE, svc=svc)

    fresh = materials.submission_materials(
        db_conn, board_id=BOARD, submission_id=SUB, attachments=svc
    )
    assert fresh["available"] is True, fresh["reason"]
    fresh_entry = {entry["cardId"]: entry for entry in fresh["materials"]}["c_file"]
    assert fresh_entry["read"] is True
    assert SOURCE_BODY.splitlines()[0] in fresh_entry["text"]
    assert fresh_entry["user_note"] == FILE_USER_NOTE
    assert fresh_entry["user_note_state"] == "provided"

    # 提交之后源文件被改：旧内容不可得 → stale，不交付新内容，也不丢用户说明。
    changed_body = "源文件正文：提交之后被改过的新的更长的第三行内容"
    source.write_bytes((changed_body + "\n" + SOURCE_BODY).encode("utf-8"))

    stale = materials.submission_materials(
        db_conn, board_id=BOARD, submission_id=SUB, attachments=svc
    )
    assert {item["cardId"] for item in stale["stale"]} == {"c_file"}
    entry = {item["cardId"]: item for item in stale["materials"]}["c_file"]
    assert entry["read"] is False, "stale 绝不能说成已读"
    assert entry["text"] == ""
    assert "重新提交" in entry["reason"]
    assert changed_body not in entry["text"], "不能用变化后的新内容冒充提交当时的正文"
    assert entry["content_scope"] == "源文件正文"
    assert entry["user_note"] == FILE_USER_NOTE, "没有正文不等于没有用户说明"
    assert entry["user_note_scope"] == "文件卡用户说明"
    assert entry["user_note_state"] == "provided"


# ---------------------------------------------------------------------------
# 5) 引用结果：note 是「卡片引用说明」
# ---------------------------------------------------------------------------


async def test_reference_result_marks_per_card_notes_and_versions(
    db_conn: sqlite3.Connection, svc: AttachmentService
) -> None:
    second_body = "第二张文字卡正文：先核对交付范围"
    _save(
        db_conn,
        [
            _text_card(),
            _text_card(second_body, card_id="c_text_2"),
        ],
    )
    _message(db_conn)
    tools = _tools(db_conn, svc)
    with _bound():
        read = await tools["board_read_cards"].run(card_ids=["c_text", "c_text_2"])
        assert read.ok is True, read.error
        result = await tools["reference_board_cards"].run(
            references=[
                {"card_id": "c_text_2", "note": "第二张卡的引用说明"},
                {"card_id": "c_text", "note": "第一张卡的引用说明"},
            ],
            note=REFERENCE_NOTE,
        )
        # 兼容输入：card_ids + 顶层 note 仍然可用，逐卡 note 为空。
        compat = await tools["reference_board_cards"].run(
            card_ids=["c_text"], note="兼容顶层说明"
        )

    assert result.ok is True, result.error
    assert result.data["note"] == REFERENCE_NOTE, "顶层 note 原值必须保留"
    assert result.data["note_scope"] == "卡片引用说明"
    assert result.data["count"] == 2
    read_versions = {card["id"]: card["version"] for card in read.data["cards"]}
    items = {item["cardId"]: item for item in result.data["items"]}
    assert set(items) == {"c_text", "c_text_2"}
    # 逐卡说明跟着实际 cardId / cardVersion，不按输入 / 返回下标配对。
    assert items["c_text"]["note"] == "第一张卡的引用说明"
    assert items["c_text_2"]["note"] == "第二张卡的引用说明"
    assert items["c_text"]["cardVersion"] == read_versions["c_text"]
    assert items["c_text_2"]["cardVersion"] == read_versions["c_text_2"]
    for item in items.values():
        assert item["note_scope"] == "卡片引用说明"

    # 实际下发给模型的工具定义：顶层 note 与 references[].note 各有专属说明。
    ref_spec = tools["reference_board_cards"].parameters
    assert "顶层 note" in ref_spec["properties"]["note"]["description"]
    assert "references[].note" in ref_spec["properties"]["references"]["description"]

    assert compat.ok is True, compat.error
    assert compat.data["note"] == "兼容顶层说明"
    assert compat.data["note_scope"] == "卡片引用说明"
    assert compat.data["items"][0]["note"] == ""
    assert compat.data["items"][0]["cardId"] == "c_text"


def _preexisting_archive(
    conn: sqlite3.Connection,
    svc: AttachmentService,
    card: dict,
    *,
    board_id: str = BOARD,
) -> dict:
    """在测量轮之前先为同一内容建立归档（模拟「已有归档」）。"""
    _message(conn, message_id="msg_preexisting")
    return card_references.archive_and_attach_snapshots(
        conn,
        board_id=board_id,
        topic_id=TOPIC,
        message_id="msg_preexisting",
        snapshots=[
            {
                "card": card,
                "cardVersion": int(card.get("version", 1)),
                "versionSource": runtime.CARD_READ_VERSION_OBJECT,
                "readIndex": 0,
                "readAt": models.now_iso(),
                "readSource": "latest",
                "readBasis": "current",
            }
        ],
        source="test",
        attachments=svc,
    )


@pytest.mark.parametrize("preexisting", [False, True], ids=["fresh", "existing"])
async def test_reference_same_content_versions_keep_separate_receipts(
    db_conn: sqlite3.Connection, svc: AttachmentService, preexisting: bool
) -> None:
    """第 1 版与第 3 版正文相同：归档复用一个，但回执必须两条、各自带说明。"""
    original = "恢复后的同一段正文：归档只应有一份"
    changed = "中间改过的正文：不应进入归档"
    board_id = BOARD + ("_same_content_existing" if preexisting else "_same_content_fresh")
    first = _text_card(original, card_id="c_text")
    first_state = _save(db_conn, [first], board_id=board_id)
    if preexisting:
        _preexisting_archive(db_conn, svc, first_state["cards"][0], board_id=board_id)

    _message(db_conn)
    tools = _tools(db_conn, svc)
    with _bound(board_id=board_id):
        # 本轮先读第 1 版，再改正文并恢复，随后读第 3 版。
        first_read = await tools["board_read_cards"].run(card_ids=["c_text"])
        first_version = int(first_read.data["cards"][0]["version"])
        second_card = _text_card(changed, card_id="c_text")
        second_card["version"] = first_version + 1
        _save(db_conn, [second_card], board_id=board_id)
        third_card = _text_card(original, card_id="c_text")
        third_card["version"] = first_version + 2
        _save(db_conn, [third_card], board_id=board_id)
        third_read = await tools["board_read_cards"].run(card_ids=["c_text"])
        third_version = int(third_read.data["cards"][0]["version"])
        result = await tools["reference_board_cards"].run(
            references=[
                {"card_id": "c_text", "version": first_version, "note": "第1版说明"},
                {"card_id": "c_text", "version": third_version, "note": "第3版说明"},
            ],
            note=REFERENCE_NOTE,
        )

    assert first_version == int(first_state["cards"][0]["version"])
    assert first_version != third_version
    assert first_read.data["cards"][0]["content"] == original
    assert third_read.data["cards"][0]["content"] == original
    assert result.ok is True, result.error
    # 归档/消息关联仍按实际归档复用：一份归档、一条消息关联。
    assert len({item["archiveId"] for item in result.data["items"]}) == 1
    assert len(result.data["refs"]) == 1
    assert result.data["count"] == 1
    # 每条通过校验的读取版本仍各有一条回执，说明不合并。
    assert len(result.data["items"]) == 2
    items = {item["cardVersion"]: item for item in result.data["items"]}
    assert set(items) == {first_version, third_version}
    assert items[first_version]["note"] == "第1版说明"
    assert items[third_version]["note"] == "第3版说明"
    assert items[first_version]["archiveId"] == items[third_version]["archiveId"]
    assert items[first_version]["refId"] == items[third_version]["refId"]
    assert all(item["note_scope"] == "卡片引用说明" for item in items.values())


async def test_reference_same_card_multiple_versions_keep_each_note(
    db_conn: sqlite3.Connection, svc: AttachmentService
) -> None:
    """同一张卡的两个读取版本各自带说明：回执按 cardVersion 对应，不按下标配对。"""
    board_id = BOARD + "_multi_version"
    first_state = _save(
        db_conn, [_text_card("第一版正文", card_id="c_text")], board_id=board_id
    )
    first_version = int(first_state["cards"][0]["version"])
    _message(db_conn)
    tools = _tools(db_conn, svc)
    with _bound(board_id=board_id):
        first_read = await tools["board_read_cards"].run(card_ids=["c_text"])
        second_card = _text_card("第二版正文", card_id="c_text")
        second_card["version"] = first_version + 1
        second_state = _save(db_conn, [second_card], board_id=board_id)
        second_version = int(second_state["cards"][0]["version"])
        second_read = await tools["board_read_cards"].run(card_ids=["c_text"])
        result = await tools["reference_board_cards"].run(
            references=[
                {"card_id": "c_text", "version": second_version, "note": "第二版说明"},
                {"card_id": "c_text", "version": first_version, "note": "第一版说明"},
            ],
            note=REFERENCE_NOTE,
        )

    assert first_read.data["cards"][0]["version"] == first_version
    assert second_read.data["cards"][0]["version"] == second_version
    assert result.ok is True, result.error
    assert result.data["count"] == 2
    items = {item["cardVersion"]: item for item in result.data["items"]}
    assert set(items) == {first_version, second_version}
    assert items[first_version]["note"] == "第一版说明"
    assert items[second_version]["note"] == "第二版说明"
    assert all(item["note_scope"] == "卡片引用说明" for item in items.values())


async def test_reference_mixed_references_and_card_ids_merge_same_read_version(
    db_conn: sqlite3.Connection, svc: AttachmentService
) -> None:
    """references 与 card_ids 指向同一读取版本：只算一条引用，原说明不被空值覆盖。"""
    board_id = BOARD + "_mixed_reference"
    state = _save(db_conn, [_text_card()], board_id=board_id)
    version = int(state["cards"][0]["version"])
    _message(db_conn)
    tools = _tools(db_conn, svc)
    with _bound(board_id=board_id):
        read = await tools["board_read_cards"].run(card_ids=["c_text"])
        result = await tools["reference_board_cards"].run(
            references=[
                {"card_id": "c_text", "version": version, "note": "引用说明"}
            ],
            card_ids=["c_text"],
            note=REFERENCE_NOTE,
        )

    # 本轮只读了这一版：显式版本与省略版本解析到同一读取事实。
    assert version == 1
    assert read.data["cards"][0]["version"] == version
    assert result.ok is True, result.error
    # 一条读取事实只回一条回执；references + card_ids 不是两次引用。
    assert len(result.data["items"]) == 1
    assert result.data["count"] == 1
    assert len(result.data["refs"]) == 1
    item = result.data["items"][0]
    assert item["cardId"] == "c_text"
    assert item["cardVersion"] == version
    # card_ids 没有说明，不能把 references 的原说明挤成空串。
    assert item["note"] == "引用说明"
    assert item["note_scope"] == "卡片引用说明"
    assert result.data["note"] == REFERENCE_NOTE


async def test_board_read_cards_latest_follows_bound_submission_basis(
    db_conn: sqlite3.Connection, svc: AttachmentService
) -> None:
    """绑定提交时 latest 仍读提交快照；未绑定提交才读当前板面。"""
    old_body = "提交时旧正文：这份才是本轮依据"
    new_body = "当前板面新正文：提交后又被修改"
    old_card = _text_card(old_body, card_id="c_text")
    state = _save(db_conn, [old_card])
    old_version = int(state["cards"][0]["version"])
    _record_submission(db_conn, state, submission_id=SUB)
    new_card = _text_card(new_body, card_id="c_text")
    new_card["version"] = old_version + 1
    saved_new = _save(db_conn, [new_card])
    new_version = int(saved_new["cards"][0]["version"])

    tools = _tools(db_conn, svc)
    with _bound_submission(SUB):
        bound = await tools["board_read_cards"].run(card_ids=["c_text"])
        bound_explicit = await tools["board_read_cards"].run(
            card_ids=["c_text"], source="submission"
        )
    with _bound():
        current = await tools["board_read_cards"].run(card_ids=["c_text"])
        unbound_explicit = await tools["board_read_cards"].run(
            card_ids=["c_text"], source="submission"
        )

    assert bound.ok is True, bound.error
    assert bound.data["basis"]["source"] == "submission"
    assert bound.data["cards"][0]["content"] == old_body
    assert bound.data["cards"][0]["version"] == old_version
    assert bound_explicit.ok is True, bound_explicit.error
    assert bound_explicit.data["basis"]["source"] == "submission"
    assert bound_explicit.data["cards"][0]["content"] == old_body

    assert current.ok is True, current.error
    assert current.data["basis"]["source"] == "current"
    assert current.data["cards"][0]["content"] == new_body
    assert current.data["cards"][0]["version"] == new_version
    assert unbound_explicit.ok is False
    assert unbound_explicit.code == "submission_unavailable"

    # 实际工具说明与参数说明都必须讲清 latest 的双重依据。
    description = prompts.TOOL_DESCRIPTIONS["board_read_cards"]
    assert "basis.source=submission" in description
    assert "basis.source=current" in description
    assert "本轮绑定提交" in description
    source_desc = tools["board_read_cards"].parameters["properties"]["source"][
        "description"
    ]
    assert "latest" in source_desc
    assert "basis.source" in source_desc


# ---------------------------------------------------------------------------
# 6) 理解上下文（模型可见 JSON）：事件名 + 对象标签
# ---------------------------------------------------------------------------


def test_understanding_context_labels_objects_without_renaming_events(
    db_conn: sqlite3.Connection, svc: AttachmentService
) -> None:
    state = _save(db_conn, [_text_card()])
    expressions = submission.diff_states({"cards": []}, state)
    _record_submission(db_conn, state, expressions=expressions, note=SUBMISSION_NOTE, svc=svc)

    context = understanding.build_context(db_conn, board_id=BOARD, submission_id=SUB)
    requirement = context["requirement"]
    assert requirement["text"] == TEXT_CARD_BODY
    assert requirement["text_scope"] == "文字卡正文"
    assert requirement["note"] == SUBMISSION_NOTE
    assert requirement["note_scope"] == "提交备注"

    change = context["changes"][0]
    assert change["kind"] == "note_added", "事件名不改（程序词汇保留）"
    assert "文字卡" in change["kind_label"], "模型可读的对象含义必须补上"
    assert "note_added" not in change["kind_label"]

    material = [item for item in context["materials"] if item["cardId"] == "c_text"][0]
    assert material["text"] == TEXT_CARD_BODY
    assert material["content_scope"] == "文字卡正文"


def test_understanding_material_labels_pass_through_only_when_present() -> None:
    """上游给了对象标签就原样透传；旧条目没有标签时不编造。"""
    labeled = understanding._normalize_material(
        {
            "cardId": "c_file",
            "source": "attachment_text",
            "text": SOURCE_BODY,
            "content_scope": "源文件正文",
            "user_note": FILE_USER_NOTE,
            "user_note_scope": "文件卡用户说明",
            "user_note_state": "provided",
        },
        0,
    )
    assert labeled["content_scope"] == "源文件正文"
    assert labeled["user_note"] == FILE_USER_NOTE
    assert labeled["user_note_scope"] == "文件卡用户说明"
    assert labeled["user_note_state"] == "provided"

    legacy = understanding._normalize_material({"source": "inline", "text": "旧条目"}, 0)
    assert "content_scope" not in legacy
    assert "user_note" not in legacy


def test_file_material_missing_attachment_and_truncated_facts_are_honest(
    db_conn: sqlite3.Connection, svc: AttachmentService, tmp_path: Path
) -> None:
    """文件名、源文件预览和用户说明各归其位：不可读/截断不得说成整份已读。

    未来错误：附件记录不存在仍交付文件名/用户说明冒充正文或谎称用户没写说明；
    截断替身只给 read=True 却丢 truncated / 交付字符数 / 原始字符数 / 真实字节数，
    或多交付伪造字符。允许相邻实现改 reason/notes 的措辞、截断阈值或附加诊断字段。
    未覆盖真实模型回答、解析器内部分页（既有 parser_window_limit 用例）及历史权限。
    """
    ghost = _file_card("att_missing_for_terminology", card_id="c_ghost", name="幽灵.pdf")
    full_body = "整份可读正文：" + "甲" * 40
    full, _ = _source_attachment(
        svc, tmp_path, name="完整.txt", body=full_body, user_note=FILE_USER_NOTE
    )
    readable_card = _file_card(
        full.id, card_id="c_full", name="完整.txt", size=full.size_bytes
    )
    state = {"cards": [ghost, readable_card], "groups": [], "links": [], "selection": []}
    missing = materials.resolve_materials(
        db_conn, state=state, cards=[ghost], attachments=svc
    )[0]
    assert missing["read"] is False
    assert missing["text"] == "" and missing["deliveredCharacters"] == 0
    assert missing["attachmentId"] == "att_missing_for_terminology"
    assert missing["reason"], "不存在也要给出原因，不能把文件名当正文"
    assert "幽灵.pdf" not in missing["text"]
    assert missing["content_scope"] == "源文件正文"
    assert missing["user_note_state"] == "unavailable", "附件记录不存在无法确认用户说明"
    cut = materials.resolve_materials(
        db_conn, state=state, cards=[readable_card], attachments=svc, max_chars=7
    )[0]
    assert cut["source"] == "attachment_text" and cut["read"] is True
    assert cut["text"] == full_body[:7], "只交付实际给出的前 7 个字符，不添字"
    assert cut["truncated"] is True
    assert cut["deliveredCharacters"] == len(cut["text"]) == 7
    assert cut["characters"] == len(full_body), "characters 是截断前已解析到的真实长度"
    assert any("截断" in note for note in cut["notes"])
    assert cut["bytes"] == len(full_body.encode("utf-8")), "bytes 是真实源字节数"
    assert cut["user_note"] == FILE_USER_NOTE, "用户说明随附件记录独立交付"
