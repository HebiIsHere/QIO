# -*- coding: utf-8 -*-
"""Phase 2 独立验收（Agent E）：会话历史分页的既有正确行为。

契约来源：services/app.py 的 session_messages_page / _format_history_cursor /
_parse_history_cursor 与 api/server.py 的历史路由；只断言外部可观察结果
（消息 id 序列 / has_more / next_before / 顺序 / 不丢不重 / 不跨话题）。

覆盖验收表：空话题、1/199/200/201/400/401 条、大量相同时间戳、同时间戳跨分页边界、
多片段交错、片段话题迁移、连续翻完、读取期间新增、删除后消息、无效游标、不同 limit、
含卡片引用/执行记录（以及该页的工具记录）、多小话题并存。
"""

from __future__ import annotations

import json

import pytest

from agent.api.bus import EventBus
from agent.api.server import create_app
from agent.config import Settings
from agent.credentials.store import MemoryKeyring
from agent.interactive import board, board_store, card_references, models, records
from agent.services.app import AppContext, SESSION_PAGE_MAX_LIMIT
from agent.storage.db import transaction
from agent.storage.tool_records import record_tool_call


@pytest.fixture()
def ctx(db_conn, settings: Settings) -> AppContext:
    app_ctx = AppContext(settings, db_conn, EventBus())
    app_ctx.credentials._kr = MemoryKeyring()
    return app_ctx


@pytest.fixture()
def client(db_conn, settings: Settings):
    from fastapi.testclient import TestClient

    app = create_app(settings, db_conn)
    app.state.ctx.credentials._kr = MemoryKeyring()
    with TestClient(app) as c:
        yield c


# --- 造数据 -----------------------------------------------------------------


def _topic(ctx: AppContext, name: str) -> str:
    return ctx.topics.nodes.create_topic(name).id


def _open_fragment(ctx: AppContext, topic: str) -> str:
    return ctx.fragments.get_or_create_open(topic).id


def _closed_fragment(ctx: AppContext, topic: str, fragment_id: str) -> str:
    """同话题下的历史片段（closed_at 非空；同话题只允许一个 open 片段）。"""
    ctx.conn.execute(
        "INSERT INTO fragments (id, topic_id, created_at, closed_at) VALUES (?,?,?,?)",
        (fragment_id, topic, models.now_iso(), models.now_iso()),
    )
    return fragment_id


def _insert(
    ctx: AppContext,
    *,
    message_id: str,
    fragment_id: str,
    created_at: str,
    content: str = "",
    role: str = "user",
    content_type: str = "text",
    raw: dict | None = None,
    turn_id: str | None = None,
) -> str:
    ctx.conn.execute(
        "INSERT INTO messages (id, fragment_id, role, content, content_type, raw, created_at,"
        " turn_id) VALUES (?,?,?,?,?,?,?,?)",
        (
            message_id,
            fragment_id,
            role,
            content or message_id,
            content_type,
            json.dumps(raw or {}, ensure_ascii=False),
            created_at,
            turn_id,
        ),
    )
    ctx.conn.commit()
    return message_id


def _seed(
    ctx: AppContext,
    topic: str,
    count: int,
    *,
    prefix: str = "m",
    fragment_id: str | None = None,
    stamp=None,
) -> list[str]:
    """按时间递增写 count 条消息，返回按 (created_at, id) 升序的 id 列表。"""
    frag = fragment_id or _open_fragment(ctx, topic)
    stamp = stamp or (
        lambda i: f"2026-01-01T00:{i // 60 % 60:02d}:{i % 60:02d}+00:00"
    )
    ids = [f"{prefix}{i:04d}" for i in range(count)]
    # connect() 是 autocommit（isolation_level=None）：裸 executemany 会按行提交，
    # 数百行种子在 Windows CI 上就是数十秒。整批种子同属一个夹具、只供本用例读取，
    # 包进一个事务不改变行数、顺序或任何断言，只把提交次数降为 1。
    with transaction(ctx.conn):
        ctx.conn.executemany(
            "INSERT INTO messages (id, fragment_id, role, content, content_type, raw, created_at)"
            " VALUES (?,?,?,?,?,?,?)",
            [(mid, frag, "user", mid, "text", "{}", stamp(i)) for i, mid in enumerate(ids)],
        )
    return ids


def _expected_sorted(ctx: AppContext, ids: list[str]) -> list[str]:
    rows = ctx.conn.execute(
        "SELECT id, created_at FROM messages WHERE id IN ({}) ORDER BY created_at, id".format(
            ",".join("?" for _ in ids)
        ),
        ids,
    ).fetchall()
    return [row["id"] for row in rows]


def _collect(ctx: AppContext, topic: str, *, limit: int) -> tuple[list[str], list[dict]]:
    """从最近往前翻到没有更早的页；返回拼接后的 id（时间升序）与每页事实。"""
    pages: list[dict] = []
    collected: list[str] = []
    page = ctx.session_messages_page(topic, limit=limit)
    guard = 0
    while True:
        pages.append(page)
        collected[:0] = [message["id"] for message in page["messages"]]
        if not page["has_more"]:
            break
        guard += 1
        assert guard < 50, "翻页没有收敛：has_more 一直为真"
        page = ctx.session_messages_page(topic, limit=limit, before=page["next_before"])
    return collected, pages


# --- 基本页形状 -------------------------------------------------------------


def test_empty_topic_returns_empty_page(ctx):
    topic = _topic(ctx, "空话题")
    page = ctx.session_messages_page(topic, limit=50)
    assert page["messages"] == []
    assert page["tool_records"] == []
    assert page["has_more"] is False
    assert page["next_before"] is None


@pytest.mark.parametrize("count", [1, 199, 200, 201, 400, 401])
def test_counts_collect_exactly_with_default_limit(ctx, count):
    topic = _topic(ctx, f"计数 {count}")
    ids = _seed(ctx, topic, count)

    collected, pages = _collect(ctx, topic, limit=200)
    assert collected == ids, "分页拼接必须不丢、不重、顺序正确"
    assert len(pages[0]["messages"]) == min(count, 200)
    if count <= 200:
        assert len(pages) == 1 and pages[0]["has_more"] is False
        assert pages[0]["next_before"] is None
    else:
        assert pages[0]["has_more"] is True
        assert pages[0]["next_before"]
        assert pages[-1]["has_more"] is False
        assert pages[-1]["next_before"] is None


# --- 同时间戳 / 片段交错 / 片段迁移 -----------------------------------------


def test_many_identical_timestamps_never_lose_or_duplicate(ctx):
    topic = _topic(ctx, "大量相同时间戳")
    # 每 150 条共用一个时间戳：只按 created_at 分页会整段跳过或重复
    ids = _seed(
        ctx,
        topic,
        450,
        stamp=lambda i: f"2026-02-01T00:0{i // 150}:00:00+00:00",
    )
    expected = _expected_sorted(ctx, ids)
    collected, _pages = _collect(ctx, topic, limit=37)
    assert collected == expected
    assert len(collected) == len(set(collected)) == 450


def test_same_timestamp_across_page_boundary(ctx):
    topic = _topic(ctx, "同时间戳跨页")
    ids = _seed(ctx, topic, 210, stamp=lambda i: "2026-03-01T00:00:00+00:00")
    assert ids == sorted(ids), "构造前提：同一时间戳下 id 升序"

    page1 = ctx.session_messages_page(topic, limit=64)
    assert [m["id"] for m in page1["messages"]] == ids[146:210]
    assert page1["has_more"] is True

    collected, _pages = _collect(ctx, topic, limit=64)
    assert collected == ids
    # 边界两侧都恰好出现一次
    assert collected.count(ids[145]) == 1 and collected.count(ids[146]) == 1


def test_multiple_fragments_in_one_topic_interleave_in_time_order(ctx):
    topic = _topic(ctx, "多片段")
    open_frag = _open_fragment(ctx, topic)
    closed_frag = _closed_fragment(ctx, topic, "frag_hist_closed")
    expected: list[str] = []
    for i in range(20):
        mid = f"x{i:03d}"
        _insert(
            ctx,
            message_id=mid,
            fragment_id=open_frag if i % 2 == 0 else closed_frag,
            created_at=f"2026-04-01T00:00:{i:02d}+00:00",
            content=f"msg {i}",
        )
        expected.append(mid)

    collected, _pages = _collect(ctx, topic, limit=3)
    assert collected == expected


def test_fragment_moved_to_another_topic_follows_its_new_topic(ctx):
    old_topic = _topic(ctx, "迁移前")
    new_topic = _topic(ctx, "迁移后")
    frag = _closed_fragment(ctx, old_topic, "frag_hist_moving")
    _open_fragment(ctx, old_topic)
    moving = [
        _insert(
            ctx,
            message_id=f"mv{i}",
            fragment_id=frag,
            created_at=f"2026-05-01T00:00:0{i}+00:00",
        )
        for i in range(3)
    ]

    ctx.conn.execute("UPDATE fragments SET topic_id = ? WHERE id = ?", (new_topic, frag))
    ctx.conn.commit()

    assert [m["id"] for m in ctx.session_messages_page(new_topic, limit=10)["messages"]] == moving
    assert ctx.session_messages_page(old_topic, limit=10)["messages"] == []


# --- 翻页过程里的写入 / 删除 / 游标 / limit -----------------------------------


def test_continuous_paging_no_gap_no_duplicate(ctx):
    topic = _topic(ctx, "连续翻完")
    ids = _seed(ctx, topic, 401)
    collected, pages = _collect(ctx, topic, limit=13)
    assert collected == ids
    assert sum(len(page["messages"]) for page in pages) == 401
    assert all(page["has_more"] is (index < len(pages) - 1) for index, page in enumerate(pages))


def test_message_added_newer_during_paging_is_not_duplicated(ctx):
    topic = _topic(ctx, "翻页新增")
    ids = _seed(ctx, topic, 401)
    page1 = ctx.session_messages_page(topic, limit=200)
    first_page = [m["id"] for m in page1["messages"]]
    assert first_page == ids[201:]

    frag = _open_fragment(ctx, topic)
    _insert(
        ctx,
        message_id="newest",
        fragment_id=frag,
        created_at="2026-09-01T00:00:00+00:00",
    )
    page2 = ctx.session_messages_page(topic, limit=200, before=page1["next_before"])
    page3 = ctx.session_messages_page(topic, limit=200, before=page2["next_before"])
    combined = [m["id"] for m in page3["messages"]] + [m["id"] for m in page2["messages"]]
    assert combined == ids[:201]
    assert "newest" not in combined
    assert len(combined) == len(set(combined)) == 201


def test_message_added_older_during_paging_appears_once_in_order(ctx):
    topic = _topic(ctx, "翻页插入旧消息")
    ids = _seed(ctx, topic, 120)
    page1 = ctx.session_messages_page(topic, limit=50)
    first_page = [m["id"] for m in page1["messages"]]

    _insert(
        ctx,
        message_id="older_between",
        fragment_id=_open_fragment(ctx, topic),
        created_at="2025-12-31T00:00:00+00:00",
    )
    collected, _pages = _collect(ctx, topic, limit=50)
    assert collected == ["older_between"] + ids
    assert collected[-len(first_page):] == first_page


def test_deleting_messages_during_paging_returns_only_remaining(ctx):
    topic = _topic(ctx, "翻页删除")
    ids = _seed(ctx, topic, 120)
    page1 = ctx.session_messages_page(topic, limit=50)
    first_page = [m["id"] for m in page1["messages"]]

    removed = ids[10:12]
    ctx.conn.execute(
        "DELETE FROM messages WHERE id IN ({})".format(",".join("?" for _ in removed)), removed
    )
    ctx.conn.commit()

    collected, _pages = _collect(ctx, topic, limit=50)
    assert collected == [mid for mid in ids if mid not in removed]
    assert collected[-len(first_page):] == first_page


@pytest.mark.parametrize(
    "before",
    ["not-a-cursor", "", "|", "abc|", "2026-01-01T00:00:00+00:00|"],
)
def test_invalid_cursors_fall_back_to_newest_page_without_crash(ctx, before):
    topic = _topic(ctx, "坏游标")
    ids = _seed(ctx, topic, 10)
    page = ctx.session_messages_page(topic, limit=5, before=before)
    assert [m["id"] for m in page["messages"]] == ids[5:]
    assert page["has_more"] is True


def test_limit_is_clamped_and_respected(ctx):
    topic = _topic(ctx, "limit")
    ids = _seed(ctx, topic, 401)

    assert len(ctx.session_messages_page(topic, limit=-7)["messages"]) == 1
    assert len(ctx.session_messages_page(topic, limit=1)["messages"]) == 1
    assert len(ctx.session_messages_page(topic, limit=37)["messages"]) == 37
    assert len(ctx.session_messages_page(topic, limit=200)["messages"]) == 200
    assert len(ctx.session_messages_page(topic, limit=500)["messages"]) == 401
    # 超过上限按上限截断（不超过 500）
    huge = ctx.session_messages_page(topic, limit=10000)
    assert len(huge["messages"]) <= SESSION_PAGE_MAX_LIMIT
    assert huge["has_more"] is False


def test_multiple_small_topics_do_not_mix(ctx):
    topics = {}
    for index in range(3):
        topic = _topic(ctx, f"小话题 {index}")
        topics[topic] = _seed(ctx, topic, 5, prefix=f"t{index}_")
    for topic, ids in topics.items():
        collected, _pages = _collect(ctx, topic, limit=2)
        assert collected == ids
        assert all(mid.startswith(ids[0][0:3]) for mid in collected)


# --- 含卡片引用 / 执行记录 / 工具记录的页 ------------------------------------


def test_history_page_carries_card_refs_and_intent_execution_and_tool_records(client):
    app_ctx = client.app.state.ctx
    conn = app_ctx.conn
    topic = _topic(app_ctx, "组合页")
    frag = _open_fragment(app_ctx, topic)

    board_id = "board_hist_accept"
    board_store.ensure_board(conn, board_id=board_id)
    card = models.new_card("text", "被引用的材料", checked=True)
    card["id"] = "hist_card"
    board_store.save_board(
        conn,
        board_id,
        {
            "boardId": board_id,
            "seq": 0,
            "cards": [card],
            "groups": [],
            "links": [],
            "selection": [],
        },
    )
    message_id = _insert(
        app_ctx,
        message_id="combo_msg",
        fragment_id=frag,
        created_at="2026-06-01T00:00:00+00:00",
        content="带引用与执行记录的消息",
        content_type=records.CONTENT_TYPE,
        raw={
            records.RAW_KEY: {
                "board_id": board_id,
                "submission_id": "sub_hist",
                "topic_id": topic,
                "intent_ids": ["i_hist"],
                "source": "confirm",
                "turn_id": "turn_hist",
                "attempt": 1,
                "authorization_versions": {"i_hist": 1},
                "record_key": records.build_record_key("sub_hist", ["i_hist"], {"i_hist": 1}),
            }
        },
        turn_id="turn_hist",
    )
    current_card = next(
        item
        for item in board_store.load_board(conn, board_id)["state"]["cards"]
        if item["id"] == "hist_card"
    )
    refs = card_references.archive_and_attach(
        conn,
        board_id=board_id,
        topic_id=topic,
        message_id=message_id,
        cards=[current_card],
    )
    assert refs and refs[0]["cardId"] == "hist_card"

    attachment = app_ctx.attachments.register_upload(
        b"attachment body", name="历史附件.txt", topic_id=topic
    )
    conn.execute(
        "UPDATE attachments SET message_id = ?, turn_id = ? WHERE id = ?",
        (message_id, "turn_hist", attachment.id),
    )
    conn.commit()

    record_tool_call(
        conn,
        turn_id="turn_hist",
        topic_id=topic,
        call_id="call_hist",
        seq=1,
        tool_name="fs_read",
        arguments={"path": "材料.txt"},
        output="完整输出" * 200,
        status="success",
    )

    page = client.get(
        "/api/session/messages", params={"topic_id": topic, "limit": 10}
    ).json()
    assert page["has_more"] is False and page["next_before"] is None
    message = next(item for item in page["messages"] if item["id"] == message_id)
    assert message["cardRefs"][0]["cardId"] == "hist_card"
    assert [item["id"] for item in message["attachments"]] == [attachment.id]
    assert message["attachments"][0]["state"] in {"ready", "missing", "changed", "failed"}
    execution = message["intent_execution"]
    assert execution["record_key"] == records.build_record_key(
        "sub_hist", ["i_hist"], {"i_hist": 1}
    )
    assert execution["record_head"] is True
    assert isinstance(execution["verified"], bool)

    tool_record = page["tool_records"][0]
    assert tool_record["call_id"] == "call_hist"
    assert tool_record["output_chars"] == len("完整输出" * 200)
    assert len(tool_record["preview"]) == 400


def test_history_page_queries_do_not_grow_with_page_size(ctx):
    topic = _topic(ctx, "查询计数")
    ids = _seed(ctx, topic, 200)
    frag = _open_fragment(ctx, topic)
    record_tool_call(
        ctx.conn,
        turn_id="turn_q",
        call_id="c1",
        seq=1,
        tool_name="echo",
        output="x" * 500,
        status="success",
    )

    statements: list[str] = []

    def _trace(sql: str) -> None:  # pragma: no cover - 只计数
        statements.append(sql)

    ctx.conn.set_trace_callback(_trace)
    try:
        ctx.session_messages_page(topic, limit=2)
        small = len(statements)
        statements.clear()
        ctx.session_messages_page(topic, limit=200)
        large = len(statements)
    finally:
        ctx.conn.set_trace_callback(None)

    assert small >= 1
    assert large <= small + 1, "一页的查询次数不能随消息条数增长（N+1）"
    assert len(ids) == 200
