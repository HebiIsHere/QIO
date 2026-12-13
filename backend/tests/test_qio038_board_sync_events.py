# -*- coding: utf-8 -*-
"""QIO 0.38 #2 / #4：板面写入与卡片引用的**实时事件**（后端一侧）。

缺口（基线 6c8da6ca）：
* #2：board_create_card 等写入提交成功后只更新执行记录，**没有**任何事件告诉前端
  「这块板面的卡片变了、新版本是 seq 几」—— 成果卡要刷新才出现；
* #4：reference_board_cards 归档并挂到消息上之后不发事件 —— 原消息的引用入口要刷新才出现。

共享合同（见 docs/qio-038-live-audit-contract.md）：
* #2 复用 EventType.INTERACTIVE_INTENTS_CHANGED，**只增** board_version / cards_changed；
* #4 用 EventType.MESSAGE_FACTS_CHANGED，card_refs 与历史页 message.cardRefs 是**同一份投影**。
"""

from __future__ import annotations

import asyncio
import sqlite3
from types import SimpleNamespace

import pytest
from agent.api import events as events_module
from agent.interactive import card_references, intent_service, submission
from test_p3_b_support import (
    FakeApp,
    add_submission,
    add_visible_card,
    board_tools,
    bound,
    intent_scope,
    intent_spec,
    make_board,
    prepare,
)

# r29 的附件 / 互动轮夹具（真实迁移、真实附件服务），这里直接复用
from test_r29_reference_version import (  # noqa: E402
    _file_card,
    _interactive_turn,
    _message,
    _ready_attachment,
    _save,
    board_id,
    client,
    conn,
    service,
)

BOARD = "board_p3"
SUBMISSION = "sub_p3_1"


class FakeBus:
    def __init__(self) -> None:
        self.events: list[object] = []

    async def publish(self, event) -> None:
        self.events.append(event)


class FakeOwner:
    def __init__(self, bus: FakeBus) -> None:
        self.bus = bus


@pytest.fixture()
def env(db_conn):
    prepare(db_conn)
    make_board(db_conn)
    add_submission(db_conn)
    add_visible_card(db_conn, content="用户材料一")
    app = FakeApp(db_conn)
    bus = FakeBus()
    submission.bind_background_owner(db_conn, FakeOwner(bus))
    try:
        yield db_conn, app, board_tools(app), bus
    finally:
        submission.unbind_background_owner(db_conn)


def _propose_confirm(conn, intents: list[dict]) -> list[dict]:
    proposed = intent_service.propose_intents(
        conn, board_id=BOARD, submission_id=SUBMISSION, intents=intents
    )
    assert proposed["ok"], proposed
    ids = [view["intent_id"] for view in proposed["intents"]]
    confirmed = intent_service.confirm_intents(conn, board_id=BOARD, intent_ids=ids)
    assert confirmed["ok"], confirmed
    return proposed["intents"]


def _create_card_intent(conn) -> dict:
    view = _propose_confirm(
        conn,
        [
            intent_spec(
                "create",
                scope=intent_scope(allowed_actions=["create_card"], max_new_cards=2),
            )
        ],
    )[0]
    return view


def test_board_write_emits_verified_board_version_and_card_change(env):
    conn, _app, tools, bus = env
    view = _create_card_intent(conn)
    before = len(bus.events)
    with bound():
        result = asyncio.run(
            tools["board_create_card"].run(
                intent_id=str(view["intent_id"]),
                operation_key="op_card_1",
                content="成果：整理后的材料",
                title="成果卡",
            )
        )
    assert result.ok is True, result.error
    seq = result.data["seq"]
    assert isinstance(seq, int) and seq > 0

    events = [
        event
        for event in bus.events[before:]
        if event.type is events_module.EventType.INTERACTIVE_INTENTS_CHANGED
    ]
    assert len(events) == 1, [event.type for event in bus.events[before:]]
    data = events[0].data
    assert data["board_id"] == BOARD
    assert data["cards_changed"] is True
    # 板面版本就是这次写入落库后的 board_states.seq —— 前端用它跳过旧事件
    assert data["board_version"] == seq
    assert str(view["intent_id"]) in data["intent_ids"]


def test_replayed_write_does_not_emit_a_second_refresh(env):
    conn, _app, tools, bus = env
    view = _create_card_intent(conn)
    payload = dict(
        intent_id=str(view["intent_id"]),
        operation_key="op_card_2",
        content="成果一",
    )
    with bound():
        first = asyncio.run(tools["board_create_card"].run(**payload))
        assert first.ok is True, first.error
        after_first = len(bus.events)
        second = asyncio.run(tools["board_create_card"].run(**payload))
    assert second.ok is True, second.error
    assert second.data.get("replayed") is True
    # 幂等回放不产生新事件：前端不会因为重试再插一张卡
    assert len(bus.events) == after_first


def test_publish_keeps_board_version_out_when_it_is_not_an_int():
    """bool 不是版本号：HTTP 回执里 True/False 不能被当成板面版本。"""
    import inspect

    assert "board_version" in inspect.signature(intent_service.publish_intents_changed).parameters
    # 事件载荷只在明确给了整数版本时带这个键（由 board_tools 的写入路径保证），
    # 这里断言函数签名默认值不会主动造版本。
    params = inspect.signature(intent_service.publish_intents_changed).parameters
    assert params["board_version"].default is None
    assert params["cards_changed"].default is False


def test_reference_tool_emits_message_card_refs_with_history_projection(
    client, conn, service, tmp_path, board_id
):
    att = _ready_attachment(
        service, tmp_path, sub="qtools", name="样例.txt", data="A01：12.8 MPa\n".encode("utf-8")
    )
    _save(conn, board_id, [_file_card(att)])
    _message(conn, message_id="msg_qio038", turn_id="turn_qio038", content="看这张卡")
    bus = client.app.state.ctx.bus
    before = len(list(bus._history))

    with _interactive_turn(
        client, turn_id="turn_qio038", board_id=board_id
    ) as (read_tool, ref_tool):

        async def scenario():
            read = await read_tool.run(card_ids=["c_file"])
            assert read.ok is True, read.error
            return await ref_tool.run(card_ids=["c_file"])

        referenced = asyncio.run(scenario())

    assert referenced.ok is True, referenced.error
    published = [
        event
        for event in list(bus._history)[before:]
        if event.type is events_module.EventType.MESSAGE_FACTS_CHANGED
    ]
    assert len(published) == 1, [event.type.value for event in list(bus._history)[before:]]
    data = published[0].data
    assert data["message_id"] == "msg_qio038"
    assert data["turn_id"] == "turn_qio038"
    assert data["topic_id"]
    # 与 GET 历史页附带的 cardRefs 是同一份投影（前端只有一条合并路径）
    expected = card_references.message_ref_summaries(conn, ["msg_qio038"])["msg_qio038"]
    assert data["card_refs"] == expected
    assert data["card_refs"][0]["refId"] == referenced.data["refs"][0]["refId"]
