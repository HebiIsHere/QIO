# -*- coding: utf-8 -*-
"""R29-E 独立验收：历史引用版进入上下文（服务端真实装配）。

只覆盖既有 r29 定向用例没有覆盖的一条：context.py 的 card_references 块。
* 真实归档 + 真实引用（card_references 服务）；
* 第 7 版被引用 -> 上下文块里能读到第 7 版正文与版本号（记忆里可读）；
* 当前卡第 8 版不参与 -> 它的正文不进任何上下文块（模型读不到）；
* 删除当前卡后，历史引用仍可读（归档不随卡删除）；
* 同名不同副本各自只带自己的版本内容。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent.api.bus import EventBus
from agent.config import Settings
from agent.credentials.store import MemoryKeyring
from agent.interactive import board_store, card_references, models
from agent.services.app import AppContext
from agent.storage.db import connect
from agent.storage.migrate import apply_migrations

pytestmark = pytest.mark.real_migrations


@pytest.fixture()
def app_ctx(tmp_path: Path):
    conn = connect(tmp_path / "r29_e_context.db")
    apply_migrations(conn)
    ctx = AppContext(Settings(data_dir=tmp_path), conn, EventBus())
    ctx.credentials._kr = MemoryKeyring()
    yield ctx


def _topic(ctx: AppContext, name: str) -> str:
    return ctx.topics.nodes.create_topic(name).id


def _say(ctx: AppContext, topic: str, role: str, content: str) -> str:
    message_id, _closed = ctx.memory.append_message(topic_id=topic, role=role, content=content)
    return message_id


def _save(ctx: AppContext, board_id: str, cards: list[dict]) -> dict:
    state = models.empty_state(board_id)
    state["cards"] = cards
    return board_store.save_board(ctx.conn, board_id, state, reason="r29-e")["state"]


def _text_card(card_id: str, title: str, content: str, *, participation: str = "included") -> dict:
    card = models.new_card("text", content, id=card_id, participation=participation)
    card["meta"] = {"title": title}
    return card


def _blocks(ctx: AppContext, topic: str, query: str):
    fragment = ctx.fragments.open_fragment(topic)
    return ctx.context_assembler.build_context_blocks(
        query,
        topic_id=topic,
        fragment_id=fragment.id if fragment is not None else None,
        user_node_id=ctx._user_root_id(),
        model="unknown",
    )


def _card_ref_entries(blocks) -> list[dict]:
    out: list[dict] = []
    for block in blocks:
        if block.key == "card_references":
            out.extend(block.data.get("entries") or [])
    return out


def test_context_history_versions_and_participation(app_ctx: AppContext) -> None:
    ctx = app_ctx
    topic = _topic(ctx, "验收：历史引用")
    board_id = board_store.ensure_topic_board(ctx.conn, topic)["boardId"]
    message_id = _say(ctx, topic, "user", "请读历史说明卡第 7 版")

    versions: list[dict] = []
    for version in range(1, 9):
        content = "历史说明卡：第%d版正文" % version
        state = _save(ctx, board_id, [
            _text_card("c_history", "历史说明卡", content,
                       participation="excluded" if version == 8 else "included")
        ])
        archived = card_references.archive_card(
            ctx.conn, board_id=board_id, topic_id=topic, card_id="c_history",
            state=state,
        )
        versions.append({"version": archived["version"], "archiveId": archived["archiveId"],
                         "content": content})
    assert [item["version"] for item in versions] == list(range(1, 9))

    # 只把第 7 版挂到真实消息上
    card_references.attach_to_message(
        ctx.conn, message_id=message_id, board_id=board_id, topic_id=topic,
        archives=[versions[6]["archiveId"]],
    )

    blocks = _blocks(ctx, topic, "第 7 版说了什么")
    entries = _card_ref_entries(blocks)
    assert entries, "第 7 版已被真实引用，上下文必须能读到它"
    assert {entry["version"] for entry in entries} == {7}
    assert versions[6]["content"] in json.dumps(entries, ensure_ascii=False)
    # 第 8 版没有参与本轮、也没有被引用：它的正文不得进入任何上下文块
    rendered = json.dumps([block.data for block in blocks], ensure_ascii=False)
    assert versions[7]["content"] not in rendered
    assert "第8版正文" not in rendered

    # 删除当前卡不删归档：历史引用仍然可读（内容与版本不变）
    _save(ctx, board_id, [])
    after_delete = _card_ref_entries(_blocks(ctx, topic, "再看第 7 版"))
    assert {entry["version"] for entry in after_delete} == {7}
    assert versions[6]["content"] in json.dumps(after_delete, ensure_ascii=False)

    # 同名不同副本：各自引用自己的版本，互不串内容
    copy_msgs = []
    for card_id, content in (("c_copy_a", "同名副本 A 的月相内容"),
                             ("c_copy_b", "同名副本 B 的潮汐内容")):
        state = _save(ctx, board_id, [_text_card(card_id, "同名观测卡", content)])
        archived = card_references.archive_card(
            ctx.conn, board_id=board_id, topic_id=topic, card_id=card_id,
            state=state,
        )
        target = _say(ctx, topic, "assistant", "讨论到了 " + content)
        card_references.attach_to_message(
            ctx.conn, message_id=target, board_id=board_id, topic_id=topic,
            archives=[archived["archiveId"]],
        )
        copy_msgs.append(content)
    copy_entries = [entry for entry in _card_ref_entries(_blocks(ctx, topic, "同名观测卡有哪些副本"))
                    if entry["title"] == "同名观测卡"]
    rendered = json.dumps(copy_entries, ensure_ascii=False)
    assert "同名副本 A 的月相内容" in rendered
    assert "同名副本 B 的潮汐内容" in rendered
    assert len(copy_entries) == 2