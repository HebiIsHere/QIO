"""R29 修复轮 B：引用锁定 QIO 实际读到的版本（定向用例）。

覆盖（与任务清单逐项对应）：

* 读第 8 版 → 保存第 9 版 → 只给 card ID 引用 → 详情正文是第 8 版、version=8；
  归档来源事实里 cardVersion=8（读取当时模型看到的版本）；
* 提交轮（A 版快照）读到第 8 版、用户随后保存第 9 版 → 引用仍是 A 版第 8 版；
* 同一轮读到第 7/8 版 → references 明确 version 后可分别引用；只给 card_ids 时
  多个版本 → reference_version_ambiguous，整体零写入；
* 本轮没读到卡 / 没读到的版本 → reference_not_read / reference_version_not_read，
  零写入；上一轮的读取事实不会泄漏到下一轮；
* 文件附件身份在读取时冻结：读 v1（附件 A）后保存 v2（附件 B），引用仍用 A，
  不读当前卡片路径；附件行被清理时按既有 cleaned 规则，不伪造可读；
* 重试幂等（同一引用重复调用返回同一 refId，不重复归档 / 关联）。

模型一律用 fake（工具直接调用，不经过真实模型 provider）。
"""

from __future__ import annotations

import asyncio
import uuid
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from agent.api.server import create_app
from agent.config import Settings
from agent.credentials.store import MemoryKeyring
from agent.interactive import board_store, card_references, models, runtime
from agent.interactive.board_tools import build_board_tools
from agent.storage.migration_r29_card_refs import apply as apply_card_refs_migration

pytestmark = pytest.mark.real_migrations

TOPIC_ID = "topic_rv"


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


@pytest.fixture()
def board_id():
    """每个用例独立板面 id：避免进程内对象版本基线跨用例串味。"""
    return "board_rv_" + uuid.uuid4().hex[:8]


# ---------------------------------------------------------------------------
# 构造器 / 小工具
# ---------------------------------------------------------------------------


def _text_card(*, content: str, card_id: str = "c_text", title: str = "说明卡") -> dict:
    card = models.new_card("text", content, id=card_id, participation="included")
    card["meta"] = {**card.get("meta", {}), "title": title}
    return card


def _file_card(att, *, card_id: str = "c_file", title: str = "材料卡", content: str = "这张材料用于核对归档") -> dict:
    card = models.new_card("file", content, id=card_id, participation="included")
    card["meta"] = {
        "title": title,
        "file": {
            "name": att.original_name,
            "size": int(att.size_bytes),
            "attachmentId": att.id,
        },
    }
    return card


def _save(conn, board_id: str, cards: list[dict]) -> dict:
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


def _message(conn, *, message_id: str, turn_id: str, content: str = "请看这张卡") -> str:
    conn.execute(
        "INSERT INTO messages (id, fragment_id, role, content, content_type, model, raw, "
        "created_at, storage_tier, turn_id) "
        "VALUES (?, NULL, 'user', ?, 'text', NULL, '{}', ?, 'hot', ?)",
        (message_id, content, "2026-12-07T00:00:00+00:00", turn_id),
    )
    return message_id


def _seed_text_versions(
    conn,
    service,
    board_id: str,
    *,
    up_to: int,
    archive_through: int = 0,
    card_id: str = "c_text",
) -> dict:
    """保存第 1..up_to 版内容；前 archive_through 版各归档一次（content_version=版号）。"""
    state: dict = {}
    for index in range(1, up_to + 1):
        state = _save(
            conn,
            board_id,
            [_text_card(content=f"第{index}版内容", card_id=card_id)],
        )
        if index <= archive_through:
            archived = card_references.archive_card(
                conn,
                board_id=board_id,
                topic_id=TOPIC_ID,
                card_id=card_id,
                state=state,
                attachments=service,
            )
            assert archived["version"] == index, archived
    return state


def _submission(conn, *, board_id: str, submission_id: str, cards: list[dict]) -> str:
    """插一条提交记录：visible 是提交当时的可见范围投影（A 版快照）。"""
    import json

    snapshot = {
        "cards": [dict(card) for card in cards],
        "groups": [],
        "links": [],
        "selection": [],
    }
    conn.execute(
        "INSERT INTO board_submissions "
        "(id, board_id, seq, status, before_state, after_state, visible, expressions, "
        " baseline, delivery, content_hash, error, created_at) "
        "VALUES (?, ?, 1, 'received', '{}', ?, ?, '[]', '{}', '{}', '', NULL, ?)",
        (
            submission_id,
            board_id,
            json.dumps(snapshot, ensure_ascii=False),
            json.dumps(snapshot, ensure_ascii=False),
            "2026-12-07T00:00:00+00:00",
        ),
    )
    return submission_id



def _archive_rows(conn, board_id: str, card_id: str = "c_text") -> list[dict]:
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


def _tools(client):
    tools = {tool.name: tool for tool in build_board_tools(client.app.state.ctx)}
    return tools["board_read_cards"], tools["reference_board_cards"]


@contextmanager
def _interactive_turn(client, *, turn_id: str, board_id: str, topic_id: str = TOPIC_ID):
    token = runtime.set_board_turn(
        runtime.BoardTurnContext(
            turn_id=turn_id,
            mode=runtime.MODE_INTERACTIVE,
            board_id=board_id,
            topic_id=topic_id,
        )
    )
    try:
        yield _tools(client)
    finally:
        runtime.reset_board_turn(token)


def _ready_attachment(service, tmp_path: Path, *, sub: str, name: str, data: bytes):
    folder = tmp_path / sub
    folder.mkdir(parents=True, exist_ok=True)
    source = folder / name
    source.write_bytes(data)
    prepared = service.prepare(str(source), topic_id=TOPIC_ID)
    ready = service.run_prepare(prepared.id)
    assert ready.state == "ready", ready.state
    return ready


def _source_facts(conn, archive_id: str) -> dict:
    row = conn.execute(
        "SELECT source_json FROM interactive_card_archives WHERE id = ?", (archive_id,)
    ).fetchone()
    assert row is not None
    import json

    return json.loads(row["source_json"] or "{}")


# ---------------------------------------------------------------------------
# 1. 复现：读第 8 版 → 保存第 9 版 → 只给卡 ID 引用，最终打开第 8 版
# ---------------------------------------------------------------------------


def test_read_v8_save_v9_reference_keeps_read_version(client, conn, service, board_id):
    _seed_text_versions(conn, service, board_id, up_to=8, archive_through=7)
    message_id = _message(conn, message_id="msg_rv_v8", turn_id="turn_rv_v8")

    with _interactive_turn(client, turn_id="turn_rv_v8", board_id=board_id) as (read_tool, ref_tool):
        async def scenario():
            read = await read_tool.run(card_ids=["c_text"])
            assert read.ok is True, read.error
            assert read.data["cards"][0]["version"] == 8
            assert read.data["cards"][0]["content"] == "第8版内容"

            # 用户保存第 9 版（QIO 这一轮仍只读到第 8 版）
            _save(conn, board_id, [_text_card(content="第9版内容")])

            # 复现路径：只传 card ID，不重新读当前板面
            referenced = await ref_tool.run(card_ids=["c_text"])
            return read, referenced

        read, referenced = asyncio.run(scenario())

    assert referenced.ok is True, referenced.error
    assert referenced.code == "card_references_attached"
    assert referenced.data["message_id"] == message_id
    assert referenced.data["count"] == 1
    item = referenced.data["items"][0]
    assert item["cardVersion"] == 8
    assert item["versionSource"] == runtime.CARD_READ_VERSION_OBJECT
    assert item["version"] == 8  # 归档内容版本（前面已归档 1..7）
    assert item["archiveId"]

    detail = card_references.reference_detail(
        conn, referenced.data["refs"][0]["refId"], attachments=service
    )
    assert detail is not None
    assert detail["content"] == "第8版内容"
    assert detail["version"] == 8
    # 归档来源事实钉在读取当时看到的版本，而不是保存后的第 9 版
    archive_detail = card_references.archive_detail(
        conn, detail["archiveId"], attachments=service
    )
    assert archive_detail["source"]["cardVersion"] == 8
    facts = _source_facts(conn, detail["archiveId"])
    assert facts["cardVersion"] == 8
    assert facts["read"]["cardVersion"] == 8
    assert facts["read"]["versionSource"] == runtime.CARD_READ_VERSION_OBJECT

    rows = _archive_rows(conn, board_id)
    assert [int(row["content_version"]) for row in rows] == list(range(1, 9))
    assert all("第9版内容" not in row["content"] for row in rows)


def test_submission_read_v8_then_save_v9_keeps_submission_version(client, conn, service, board_id):
    """提交轮读的是提交当时的 A 版：之后用户保存 B 版，引用仍打开 A 版第 8 版正文。"""
    state_v8 = _seed_text_versions(conn, service, board_id, up_to=8, archive_through=0)
    assert int(_card_in(state_v8, "c_text")["version"]) == 8
    # 用户随后保存第 9 版（B 版）
    saved_v9 = _save(conn, board_id, [_text_card(content="第9版内容")])
    assert int(_card_in(saved_v9, "c_text")["version"]) == 9
    _submission(conn, board_id=board_id, submission_id="sub_rv_8", cards=[_card_in(state_v8, "c_text")])
    message_id = _message(conn, message_id="msg_rv_sub", turn_id="turn_rv_sub")

    token = runtime.set_board_turn(
        runtime.BoardTurnContext(
            turn_id="turn_rv_sub",
            mode=runtime.MODE_INTERACTIVE,
            board_id=board_id,
            submission_id="sub_rv_8",
            topic_id=TOPIC_ID,
        )
    )
    try:
        read_tool, ref_tool = _tools(client)

        async def scenario():
            read = await read_tool.run(card_ids=["c_text"])
            assert read.ok is True, read.error
            assert read.data["basis"]["source"] == "submission"
            assert read.data["cards"][0]["version"] == 8
            assert read.data["cards"][0]["content"] == "第8版内容"
            return await ref_tool.run(card_ids=["c_text"])

        referenced = asyncio.run(scenario())
    finally:
        runtime.reset_board_turn(token)

    assert referenced.ok is True, referenced.error
    assert referenced.data["items"][0]["cardVersion"] == 8
    assert referenced.data["items"][0]["readBasis"] == "submission"
    detail = card_references.reference_detail(
        conn, referenced.data["refs"][0]["refId"], attachments=service
    )
    assert detail["content"] == "第8版内容"
    assert detail["version"] == 1  # 首次归档这份 A 版内容
    facts = _source_facts(conn, detail["archiveId"])
    assert facts["read"]["readBasis"] == "submission"
    assert len(_ref_rows(conn, message_id)) == 1



# ---------------------------------------------------------------------------
# 2. 同一轮读到第 7/8 版：可分别引用；只给 card_ids 时明确失败
# ---------------------------------------------------------------------------


def test_same_turn_two_versions_reference_separately(client, conn, service, board_id):
    _seed_text_versions(conn, service, board_id, up_to=6, archive_through=6)
    message_id = _message(conn, message_id="msg_rv_two", turn_id="turn_rv_two")
    baseline_archive = len(_archive_rows(conn, board_id))

    with _interactive_turn(client, turn_id="turn_rv_two", board_id=board_id) as (read_tool, ref_tool):
        async def scenario():
            # 同一轮先后读到第 7 版、第 8 版
            state = _save(conn, board_id, [_text_card(content="第7版内容")])
            assert int(_card_in(state, "c_text")["version"]) == 7
            first = await read_tool.run(card_ids=["c_text"])
            assert first.ok is True and first.data["cards"][0]["version"] == 7
            state = _save(conn, board_id, [_text_card(content="第8版内容")])
            assert int(_card_in(state, "c_text")["version"]) == 8
            second = await read_tool.run(card_ids=["c_text"])
            assert second.ok is True and second.data["cards"][0]["version"] == 8

            # 两个版本分别引用（同一条消息、两次归档）
            referenced = await ref_tool.run(
                references=[
                    {"card_id": "c_text", "version": 7},
                    {"card_id": "c_text", "version": 8},
                ]
            )
            # 只给 card_ids：同一张卡读到了两个版本 → 明确失败，不猜当前版本
            ambiguous = await ref_tool.run(card_ids=["c_text"])
            return referenced, ambiguous

        referenced, ambiguous = asyncio.run(scenario())

    assert referenced.ok is True, referenced.error
    assert referenced.data["count"] == 2
    items = referenced.data["items"]
    assert [item["cardVersion"] for item in items] == [7, 8]
    assert [item["version"] for item in items] == [7, 8]
    assert len({item["archiveId"] for item in items}) == 2

    details = [
        card_references.reference_detail(conn, ref["refId"], attachments=service)
        for ref in referenced.data["refs"]
    ]
    by_version = {detail["version"]: detail for detail in details}
    assert by_version[7]["content"] == "第7版内容"
    assert by_version[8]["content"] == "第8版内容"

    assert ambiguous.ok is False
    assert ambiguous.code == "reference_version_ambiguous"
    assert ambiguous.data["zero_writes"] is True
    assert len(_ref_rows(conn, message_id)) == 2
    assert len(_archive_rows(conn, board_id)) == baseline_archive + 2

    # 重试同一请求幂等：同两个 refId，不重复归档 / 关联
    _message(conn, message_id="msg_rv_two_retry", turn_id="turn_rv_two_retry")
    with _interactive_turn(client, turn_id="turn_rv_two_retry", board_id=board_id) as (read_tool, ref_tool):
        async def retry_same_turn():
            await read_tool.run(card_ids=["c_text"])  # 只有一个当前版本 8
            return await ref_tool.run(references=[{"card_id": "c_text", "version": 8}])

        again = asyncio.run(retry_same_turn())
    assert again.ok is True, again.error
    assert again.data["archived_only"] == [items[1]["archiveId"]]
    assert len(_ref_rows(conn, message_id)) == 2
    assert len(_archive_rows(conn, board_id)) == baseline_archive + 2


# ---------------------------------------------------------------------------
# 3. 没读过 / 上一轮的读取都不算候选（零写入）
# ---------------------------------------------------------------------------


def test_reference_requires_read_in_same_turn(client, conn, service, board_id):
    _seed_text_versions(conn, service, board_id, up_to=1, archive_through=0)
    message_id = _message(conn, message_id="msg_rv_unread", turn_id="turn_rv_a")

    with _interactive_turn(client, turn_id="turn_rv_a", board_id=board_id) as (_read_tool, ref_tool):
        unread = asyncio.run(ref_tool.run(card_ids=["c_text"]))
        unread_version = asyncio.run(
            ref_tool.run(references=[{"card_id": "c_text", "version": 1}])
        )
    assert unread.ok is False and unread.code == "reference_not_read"
    assert unread.data["zero_writes"] is True
    assert unread_version.ok is False and unread_version.code == "reference_not_read"
    assert _archive_rows(conn, board_id) == []
    assert _ref_rows(conn, message_id) == []

    # 上一轮读到了，但读取事实不跨轮：新 turn 没有读取记录
    _message(conn, message_id="msg_rv_second", turn_id="turn_rv_b")
    with _interactive_turn(client, turn_id="turn_rv_a2", board_id=board_id) as (read_tool, _ref_tool):
        read = asyncio.run(read_tool.run(card_ids=["c_text"]))
        assert read.ok is True
    with _interactive_turn(client, turn_id="turn_rv_b", board_id=board_id) as (_read_tool, ref_tool):
        leaked = asyncio.run(ref_tool.run(card_ids=["c_text"]))
    assert leaked.ok is False and leaked.code == "reference_not_read"
    assert _ref_rows(conn, "msg_rv_second") == []


def test_reference_version_not_read_is_rejected_without_writes(client, conn, service, board_id):
    state = _seed_text_versions(conn, service, board_id, up_to=1, archive_through=0)
    assert int(_card_in(state, "c_text")["version"]) == 1
    message_id = _message(conn, message_id="msg_rv_wrong_version", turn_id="turn_rv_ver")

    with _interactive_turn(client, turn_id="turn_rv_ver", board_id=board_id) as (read_tool, ref_tool):
        async def scenario():
            _save(conn, board_id, [_text_card(content="第1版内容")])
            read = await read_tool.run(card_ids=["c_text"])
            assert read.ok is True and read.data["cards"][0]["version"] == 1
            return await ref_tool.run(references=[{"card_id": "c_text", "version": 2}])

        rejected = asyncio.run(scenario())

    assert rejected.ok is False
    assert rejected.code == "reference_version_not_read"
    assert rejected.data["zero_writes"] is True
    assert _archive_rows(conn, board_id) == []
    assert _ref_rows(conn, message_id) == []


def test_excluded_and_hidden_cards_are_not_recorded_as_read(client, conn, service, board_id):
    included = _text_card(content="可见正文", card_id="c_ok", title="可见卡")
    excluded = _text_card(content="未参与正文", card_id="c_excluded", title="未参与卡")
    excluded["participation"] = "excluded"
    hidden = _text_card(content="隐藏正文", card_id="c_hidden", title="隐藏卡")
    hidden["hidden"] = True
    _save(conn, board_id, [included, excluded, hidden])
    message_id = _message(conn, message_id="msg_rv_scope", turn_id="turn_rv_scope")

    with _interactive_turn(client, turn_id="turn_rv_scope", board_id=board_id) as (read_tool, ref_tool):
        async def scenario():
            read = await read_tool.run()
            assert read.ok is True
            assert [card["id"] for card in read.data["cards"]] == ["c_ok"]
            denied = await read_tool.run(card_ids=["c_excluded"])
            assert denied.ok is False and denied.code == "not_readable"
            excluded_ref = await ref_tool.run(card_ids=["c_excluded"])
            hidden_ref = await ref_tool.run(card_ids=["c_hidden"])
            return read, excluded_ref, hidden_ref

        read, excluded_ref, hidden_ref = asyncio.run(scenario())

    assert excluded_ref.ok is False and excluded_ref.code == "reference_not_read"
    assert hidden_ref.ok is False and hidden_ref.code == "reference_not_read"
    assert _ref_rows(conn, message_id) == []
    assert _archive_rows(conn, board_id, "c_ok") == []


# ---------------------------------------------------------------------------
# 4. 文件附件身份在读取时冻结；旧字节不可核对时按既有规则
# ---------------------------------------------------------------------------


def test_file_attachment_identity_is_frozen_at_read(client, conn, service, tmp_path, board_id):
    att_a = _ready_attachment(service, tmp_path, sub="freeze-a", name="材料A.txt", data=b"AAAA")
    att_b = _ready_attachment(service, tmp_path, sub="freeze-b", name="材料B.txt", data=b"BBBB")
    state = _save(conn, board_id, [_file_card(att_a, content="第1版材料")])
    assert int(_card_in(state, "c_file")["version"]) == 1
    message_id = _message(conn, message_id="msg_rv_file", turn_id="turn_rv_file")

    with _interactive_turn(client, turn_id="turn_rv_file", board_id=board_id) as (read_tool, ref_tool):
        async def scenario():
            read = await read_tool.run(card_ids=["c_file"])
            assert read.ok is True and read.data["cards"][0]["version"] == 1
            # 用户保存第 2 版：换成另一份附件 B
            _save(conn, board_id, [_file_card(att_b, content="第2版材料")])
            return await ref_tool.run(card_ids=["c_file"])

        referenced = asyncio.run(scenario())

    assert referenced.ok is True, referenced.error
    item = referenced.data["items"][0]
    assert item["cardVersion"] == 1
    detail = card_references.reference_detail(
        conn, referenced.data["refs"][0]["refId"], attachments=service
    )
    assert detail["content"] == "第1版材料"
    assert detail["file"]["available"] is True
    # 引用的是读取当时登记附件 A 的真实托管副本，而不是保存后的 B
    assert detail["file"]["attachmentId"] == att_a.id
    assert detail["file"]["downloadUrl"] == "/api/attachments/" + att_a.id + "/content"
    facts = _source_facts(conn, detail["archiveId"])
    assert facts["file"]["declaredAttachmentId"] == att_a.id
    row = conn.execute(
        "SELECT attachment_id FROM interactive_card_archives WHERE id = ?",
        (detail["archiveId"],),
    ).fetchone()
    assert row["attachment_id"] == att_a.id
    assert att_b.id not in (facts["file"].get("copyAttachmentId") or "")

    # 替换后的第 2 版内容没有被写进第 1 版的归档
    assert "第2版材料" not in detail["content"]


def test_unverifiable_file_bytes_are_not_fabricated(client, conn, service, tmp_path, board_id):
    # 场景 1：读取后附件行被既有清理流程移除 → 按 cleaned 保留历史标题，不伪造可读
    att_cleaned = _ready_attachment(
        service, tmp_path, sub="cleaned", name="会被清理.txt", data=b"cleaned-bytes"
    )
    _save(conn, board_id, [_file_card(att_cleaned, card_id="c_cleaned", title="清理卡")])
    message_id = _message(conn, message_id="msg_rv_cleaned", turn_id="turn_rv_cleaned")

    with _interactive_turn(client, turn_id="turn_rv_cleaned", board_id=board_id) as (read_tool, ref_tool):
        async def scenario_cleaned():
            read = await read_tool.run(card_ids=["c_cleaned"])
            assert read.ok is True
            service.delete(att_cleaned.id)
            # 换成新附件保存第 2 版（引用仍必须来自读取时的冻结快照）
            att_new = _ready_attachment(
                service, tmp_path, sub="cleaned-new", name="新附件.txt", data=b"new-bytes"
            )
            _save(conn, board_id, [_file_card(att_new, card_id="c_cleaned", title="清理卡")])
            return await ref_tool.run(card_ids=["c_cleaned"])

        referenced = asyncio.run(scenario_cleaned())

    assert referenced.ok is True, referenced.error
    detail = card_references.reference_detail(
        conn, referenced.data["refs"][0]["refId"], attachments=service
    )
    assert detail["availability"] == "cleaned"
    assert detail["file"]["available"] is False
    assert "downloadUrl" not in detail["file"]
    assert detail["title"] == "清理卡"
    assert detail["content"] == "这张材料用于核对归档"

    # 场景 2：文件卡读取时就没有登记任何附件身份 → retryable（不谎报清理）
    card = models.new_card("file", "没有登记附件", id="c_no_att", participation="included")
    card["meta"] = {"title": "无附件卡", "file": {"name": "未知.txt", "size": 3}}
    _save(conn, board_id, [card])
    message_two = _message(conn, message_id="msg_rv_noatt", turn_id="turn_rv_noatt")
    with _interactive_turn(client, turn_id="turn_rv_noatt", board_id=board_id) as (read_tool, ref_tool):
        async def scenario_no_att():
            read = await read_tool.run(card_ids=["c_no_att"])
            assert read.ok is True
            return await ref_tool.run(card_ids=["c_no_att"])

        referenced_no_att = asyncio.run(scenario_no_att())
    assert referenced_no_att.ok is True, referenced_no_att.error
    no_att_detail = card_references.reference_detail(
        conn, referenced_no_att.data["refs"][0]["refId"], attachments=service
    )
    assert no_att_detail["availability"] == "retryable"
    assert no_att_detail["file"]["available"] is False
    assert len(_ref_rows(conn, message_id)) == 1
    assert len(_ref_rows(conn, message_two)) == 1


# ---------------------------------------------------------------------------
# 5. 整体零写入与重试幂等
# ---------------------------------------------------------------------------


def test_failure_is_zero_write_and_retry_is_idempotent(client, conn, service, board_id):
    _seed_text_versions(conn, service, board_id, up_to=1, archive_through=0)
    # 另一张从未读过的可见卡：和合法请求混在一起时，整体失败、零写入
    _save(
        conn,
        board_id,
        [_text_card(content="第1版内容"), _text_card(content="另一张卡", card_id="c_other")],
    )
    message_id = _message(conn, message_id="msg_rv_mixed", turn_id="turn_rv_mixed", content="原消息内容保持不变")

    with _interactive_turn(client, turn_id="turn_rv_mixed", board_id=board_id) as (read_tool, ref_tool):
        async def scenario():
            read = await read_tool.run(card_ids=["c_text"])
            assert read.ok is True
            mixed = await ref_tool.run(
                references=[
                    {"card_id": "c_text", "version": 1},
                    {"card_id": "c_other", "version": 1},
                ]
            )
            # 混合请求整体失败后：归档 / 关联都必须是 0（合法那一条也没有写）
            after_failure = (_archive_rows(conn, board_id), _ref_rows(conn, message_id))
            first = await ref_tool.run(references=[{"card_id": "c_text", "version": 1}])
            repeated = await ref_tool.run(references=[{"card_id": "c_text", "version": 1}])
            return mixed, after_failure, first, repeated

        mixed, after_failure, first, repeated = asyncio.run(scenario())

    assert mixed.ok is False and mixed.code == "reference_not_read"
    assert mixed.data["zero_writes"] is True
    assert after_failure == ([], [])

    assert first.ok is True, first.error
    assert repeated.ok is True, repeated.error
    assert repeated.data["refs"][0]["refId"] == first.data["refs"][0]["refId"]
    assert len(_ref_rows(conn, message_id)) == 1
    assert len(_archive_rows(conn, board_id)) == 1
    # 引用不会改动原消息正文
    assert (
        conn.execute("SELECT content FROM messages WHERE id = ?", (message_id,)).fetchone()["content"]
        == "原消息内容保持不变"
    )


def test_reference_argument_model_shape():
    from agent.interactive import tool_models

    model = tool_models.TOOL_ARG_MODELS["reference_board_cards"]
    schema = tool_models.tool_argument_schemas()["reference_board_cards"]
    assert set(schema["properties"]) >= {"references", "card_ids", "note"}

    args = model(card_ids=["c1"])
    assert args.references == [] and args.card_ids == ["c1"]
    args = model(references=[{"card_id": "c1", "version": 3, "note": "讨论过"}])
    assert args.references[0].card_id == "c1"
    assert args.references[0].version == 3

    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        model()
    with pytest.raises(ValidationError):
        model(references=[{"card_id": "c1", "version": 0}])
    with pytest.raises(ValidationError):
        model(references=[{"card_id": "c1", "unknown": 1}])
    with pytest.raises(ValidationError):
        model(card_ids=["c1"], note="x" * (tool_models.MAX_NOTE_CHARS + 1))
