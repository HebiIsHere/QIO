# -*- coding: utf-8 -*-
"""QIO 0.38 #3：重启后，已读过的板面文件卡正文仍然读得到（且反例给出具体原因）。

缺口（基线 6c8da6ca）：普通互动轮开始时，本轮的 READ 授权只含「这一条消息的附件」；
板面文件卡的附件不在其中。于是 board_read_cards 能看到卡片，紧接着 read_attachment
却被前置授权拦掉（重启后 / 任何新轮次都成立），只能重发同一个文件当附件才读得到。

口径（本文件锁死）：
* 本轮**确实读过**这张文件卡（读取账本里有 本轮 + 板面 + 卡片版本 + 附件身份）时，
  读它的正文必须成功，并返回 'A01：12.8 MPa' 这样的真实内容；
* 没有读过 / 不在本轮范围时，read_attachment 拒绝并给出**具体原因**与下一步
  （code = not_in_board_read_scope），不拿当前源文件冒充、也不静默放行；
* 重启等价：内存态（读取账本 / 本轮授权）全部重建后，新轮次重新读卡即可读正文。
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
from agent.interactive import board_store, models, runtime
from agent.interactive.board_tools import build_board_tools
from agent.storage.migration_r29_card_refs import apply as apply_card_refs_migration
from agent.tools.attachment_tools import ReadAttachmentTool

pytestmark = pytest.mark.real_migrations

TOPIC_ID = "topic_qio038_03"
SAMPLE = "A01：12.8 MPa\n第二行：别的数据\n"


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
    return "board_qio038_" + uuid.uuid4().hex[:8]


def _ready(service, tmp_path: Path, *, name: str = "fixture.txt", data: bytes = None):
    folder = tmp_path / "src"
    folder.mkdir(parents=True, exist_ok=True)
    source = folder / name
    source.write_bytes(data if data is not None else SAMPLE.encode("utf-8"))
    prepared = service.prepare(str(source), topic_id=TOPIC_ID)
    ready = service.run_prepare(prepared.id)
    assert ready.state == "ready", ready.state
    return ready


def _file_card(att, *, card_id: str = "c_file", title: str = "样例材料") -> dict:
    card = models.new_card("file", "这张材料用于核对正文读取", id=card_id, participation="included")
    card["meta"] = {
        "title": title,
        "file": {"name": att.original_name, "size": int(att.size_bytes), "attachmentId": att.id},
    }
    return card


def _save(conn, board_id: str, cards: list[dict]) -> dict:
    state = {"boardId": board_id, "cards": cards, "groups": [], "links": [], "selection": []}
    return board_store.save_board(conn, board_id, state)["state"]


@contextmanager
def _board_turn(client, *, turn_id: str, board_id: str):
    """绑定一次互动轮（普通轮：没有提交绑定）。"""
    token = runtime.set_board_turn(
        runtime.BoardTurnContext(
            turn_id=turn_id,
            mode=runtime.MODE_INTERACTIVE,
            board_id=board_id,
            topic_id=TOPIC_ID,
        )
    )
    try:
        tools = {tool.name: tool for tool in build_board_tools(client.app.state.ctx)}
        yield tools["board_read_cards"]
    finally:
        runtime.reset_board_turn(token)


def _reader(client, *, turn_id: str) -> ReadAttachmentTool:
    return ReadAttachmentTool(client.app.state.ctx.attachments, active_turn_id=lambda: turn_id)


def test_board_file_card_content_reading_survives_restart(client, conn, service, tmp_path, board_id):
    att = _ready(service, tmp_path)
    _save(conn, board_id, [_file_card(att)])

    # 第一次轮次：读卡 → 读正文
    with _board_turn(client, turn_id="turn_a", board_id=board_id) as read_tool:
        read = asyncio.run(read_tool.run(card_ids=["c_file"]))
        assert read.ok is True, read.error
        facts = read.data["file_reads"]
        assert facts and facts[0]["attachment_id"] == att.id
        assert facts[0]["source_available"] is True
        assert facts[0]["turn_permission"] == "allowed", facts
        body = asyncio.run(_reader(client, turn_id="turn_a").run(attachment_id=att.id))
    assert body.ok is True, body.error
    assert "A01：12.8 MPa" in body.content

    # 重启等价：把运行态全部丢掉（新的轮次 / 新的工具实例），卡片仍在板上。
    with _board_turn(client, turn_id="turn_b", board_id=board_id) as read_tool:
        read = asyncio.run(read_tool.run(card_ids=["c_file"]))
        assert read.ok is True, read.error
        assert read.data["file_reads"][0]["turn_permission"] == "allowed"
        body = asyncio.run(_reader(client, turn_id="turn_b").run(attachment_id=att.id))
    assert body.ok is True, body.error
    assert "A01：12.8 MPa" in body.content


def test_without_reading_the_card_the_reason_is_specific(client, conn, service, tmp_path, board_id):
    att = _ready(service, tmp_path, name="未读.txt")
    _save(conn, board_id, [_file_card(att)])

    with _board_turn(client, turn_id="turn_c", board_id=board_id):
        # 这一轮没有 board_read_cards：拒绝，并说清「先读卡」而不是「没有权限」。
        denied = asyncio.run(_reader(client, turn_id="turn_c").run(attachment_id=att.id))
    assert denied.ok is False
    assert denied.code == "not_in_board_read_scope"
    assert "board_read_cards" in denied.error
    assert "A01" not in (denied.content or "")  # 半个字都没读出来


def test_excluded_card_is_not_readable(client, conn, service, tmp_path, board_id):
    att = _ready(service, tmp_path, name="未纳入.txt")
    card = _file_card(att)
    card["participation"] = "excluded"
    _save(conn, board_id, [card])

    with _board_turn(client, turn_id="turn_d", board_id=board_id) as read_tool:
        asyncio.run(read_tool.run(card_ids=["c_file"]))
        body = asyncio.run(_reader(client, turn_id="turn_d").run(attachment_id=att.id))
    assert body.ok is False
    assert body.code in {"not_in_board_read_scope", "not_in_submission_scope"}
    assert "A01" not in (body.content or "")

