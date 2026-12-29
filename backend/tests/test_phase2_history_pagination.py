"""阶段二 B3：历史消息分页（候选集先筛、再回表取正文）的行为等价与边界。

背景：\`AppContext.session_messages_page\` 从「一条 SQL 直接 SELECT 全部列再排序」
改成「先用 MATERIALIZED CTE 只筛 (id, created_at) 候选集，再按 id 回表取正文」，
游标条件由 \`created_at < ? OR (created_at = ? AND id < ?)\` 改成等价的行值比较
\`(created_at, id) < (?, ?)\`（后者才能让 idx_messages_fragment_created_id 收成一段
索引范围）。

本文件钉住两件事：

1. **行为等价**：把改动前的实现原样复制成 \`_legacy_page\`（同一条 SQL、同一套
   limit 归一化 / limit+1 / reverse / next_before 规则、同一套游标解析），
   在同一份库上逐页比对 \`messages / tool_records / has_more / next_before\`；
2. **边界正确**：空话题 / 1 / 199 / 200 / 201 / 400 / 401 条、大量相同时间戳且跨越
   页边界、多片段交错、片段换话题、翻页途中新增或删除、无效游标、各种 limit、
   附件/卡片/工具记录、多个小话题并存 —— 拼起来不丢、不重、顺序一致、不跨话题。
"""

from __future__ import annotations

import sqlite3

import pytest

from agent.api.bus import EventBus
from agent.config import Settings
from agent.credentials.store import MemoryKeyring
from agent.services.app import (
    SESSION_PAGE_DEFAULT_LIMIT,
    SESSION_PAGE_MAX_LIMIT,
    AppContext,
)
from agent.storage.db import connect, transaction
from agent.storage.migrate import apply_migrations
from agent.storage.tool_records import previews_for_turns

PAGE_KEYS = {"messages", "tool_records", "has_more", "next_before"}


# ---------------------------------------------------------------------------
# 库 / 种子
# ---------------------------------------------------------------------------


@pytest.fixture()
def ctx(app_ctx):
    return app_ctx


def _topic(ctx: AppContext, name: str) -> str:
    return ctx.topics.nodes.create_topic(name).id


def _fragment(ctx: AppContext, topic_id: str, name: str) -> str:
    fragment_id = f"frag-{name}"
    ctx.conn.execute(
        "INSERT INTO fragments (id, topic_id, summary, created_at, closed_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (fragment_id, topic_id, "摘要", "2026-01-01T00:00:00+00:00", "2026-01-01T01:00:00+00:00"),
    )
    return fragment_id


def _stamp(second: int) -> str:
    """单调递增、定宽的 created_at（同格式下字典序 = 时间序）。"""
    day = 1 + second // 86400
    rem = second % 86400
    return f"2026-01-{day:02d}T{rem // 3600:02d}:{(rem // 60) % 60:02d}:{rem % 60:02d}+00:00"


def _message(
    ctx: AppContext,
    *,
    message_id: str,
    fragment_id: str,
    created_at: str,
    role: str = "user",
    content: str | None = None,
    content_type: str = "text",
    raw: str = '{"k": 1}',
    turn_id: str | None = None,
) -> str:
    ctx.conn.execute(
        "INSERT INTO messages (id, fragment_id, role, content, content_type, created_at, raw, turn_id) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            message_id,
            fragment_id,
            role,
            content if content is not None else f"正文 {message_id}",
            content_type,
            created_at,
            raw,
            turn_id,
        ),
    )
    return message_id


def _seed(
    ctx: AppContext,
    topic_id: str,
    count: int,
    *,
    fragments: int = 1,
    per_stamp: int = 1,
    prefix: str = "m",
    content_type: str = "text",
    with_turn_ids: bool = False,
) -> list[str]:
    """写 count 条消息，按时间升序返回 id。

    per_stamp > 1：每 per_stamp 条共用一个 created_at（游标稳定性压力）。
    """
    fragment_ids = [_fragment(ctx, topic_id, f"{prefix}-{i}") for i in range(fragments)]
    ids: list[str] = []
    # connect() 是 autocommit：逐行 _message 会把每条种子都落盘，Windows CI 上
    # 数百行就是数十秒。种子只供本用例读取，整批包进一个事务不改变行数、顺序或断言。
    with transaction(ctx.conn):
        for i in range(count):
            message_id = f"{prefix}{i:05d}"
            _message(
                ctx,
                message_id=message_id,
                fragment_id=fragment_ids[i % fragments],
                created_at=_stamp(i // max(1, per_stamp)),
                role="user" if i % 2 == 0 else "assistant",
                content_type=content_type,
                turn_id=f"turn{i // 3:04d}" if with_turn_ids else None,
            )
            ids.append(message_id)
    return ids


def _expected_ascending(ctx: AppContext, topic_id: str) -> list[str]:
    rows = ctx.conn.execute(
        "SELECT m.id FROM messages m JOIN fragments f ON f.id = m.fragment_id "
        "WHERE f.topic_id = ? ORDER BY m.created_at ASC, m.id ASC",
        (topic_id,),
    ).fetchall()
    return [str(row["id"]) for row in rows]


# ---------------------------------------------------------------------------
# 改动前的实现（原样复制：同 SQL、同归一化、同游标规则）
# ---------------------------------------------------------------------------


def _legacy_parse_cursor(cursor: str | None):
    """改动前 \`_parse_history_cursor\` 的行为：无 | 或空 id 都按「从最新开始」。"""
    if not cursor or "|" not in cursor:
        return None
    created_at, _, message_id = cursor.rpartition("|")
    if not message_id:
        return None
    return created_at, message_id


def _legacy_format_cursor(created_at, message_id: str) -> str:
    return f"{created_at or ''}|{message_id}"


def _legacy_page(
    ctx: AppContext,
    topic_id: str,
    *,
    limit: int = SESSION_PAGE_DEFAULT_LIMIT,
    before: str | None = None,
) -> dict:
    limit = max(1, min(int(limit or SESSION_PAGE_DEFAULT_LIMIT), SESSION_PAGE_MAX_LIMIT))
    params: list = [topic_id]
    where = "fragment_id IN (SELECT id FROM fragments WHERE topic_id = ?)"
    cursor = _legacy_parse_cursor(before)
    if cursor is not None:
        created_at, message_id = cursor
        where += " AND (created_at < ? OR (created_at = ? AND id < ?))"
        params.extend([created_at, created_at, message_id])
    params.append(limit + 1)
    rows = ctx.conn.execute(
        "SELECT id, role, content, content_type, created_at, raw, turn_id FROM messages "
        f"WHERE {where} ORDER BY created_at DESC, id DESC LIMIT ?",
        params,
    ).fetchall()
    page = [dict(r) for r in rows]
    has_more = len(page) > limit
    page = page[:limit]
    page.reverse()
    next_before = _legacy_format_cursor(page[0]["created_at"], page[0]["id"]) if has_more and page else None
    turn_ids = sorted({str(m.get("turn_id") or "") for m in page} - {""})
    return {
        "messages": page,
        "tool_records": previews_for_turns(ctx.conn, turn_ids),
        "has_more": has_more,
        "next_before": next_before,
    }


# ---------------------------------------------------------------------------
# 逐页比对 / 覆盖性断言
# ---------------------------------------------------------------------------


def _clone_ctx(ctx: AppContext, tmp_path, name: str) -> AppContext:
    """把当前库整份克隆出一个独立 AppContext（两次遍历必须从同一份数据开始）。"""
    path = tmp_path / name
    raw = sqlite3.connect(str(path))
    try:
        ctx.conn.backup(raw)
    finally:
        raw.close()
    conn = connect(path)
    clone = AppContext(Settings(data_dir=path.parent), conn, EventBus())
    clone.credentials._kr = MemoryKeyring()
    return clone


def _read_page(
    ctx: AppContext, topic_id: str, *, limit: int, before: str | None, legacy: bool
) -> dict:
    if legacy:
        return _legacy_page(ctx, topic_id, limit=limit, before=before)
    return ctx.session_messages_page(topic_id, limit=limit, before=before)


def _walk(ctx: AppContext, topic_id: str, *, limit: int, legacy: bool = False,
          between=None, start: str | None = None) -> list[dict]:
    """从最新一页往前翻完；between(page_no) 在读完第 page_no 页后调用。"""
    pages: list[dict] = []
    page = _read_page(ctx, topic_id, limit=limit, before=start, legacy=legacy)
    pages.append(page)
    guard = 0
    while page["has_more"]:
        guard += 1
        assert guard < 2000, "分页没有终止（has_more 永远为真）"
        if between is not None:
            between(ctx, len(pages))
        page = _read_page(ctx, topic_id, limit=limit, before=page["next_before"], legacy=legacy)
        pages.append(page)
    if between is not None:
        between(ctx, len(pages))
    return pages


def _assert_same_as_legacy(new_pages: list[dict], legacy_pages: list[dict]) -> None:
    assert len(new_pages) == len(legacy_pages), (len(new_pages), len(legacy_pages))
    for index, (new, old) in enumerate(zip(new_pages, legacy_pages)):
        assert new.keys() == old.keys() == PAGE_KEYS
        assert new["has_more"] == old["has_more"], f"第 {index} 页 has_more 不同"
        assert new["next_before"] == old["next_before"], f"第 {index} 页 next_before 不同"
        assert new["messages"] == old["messages"], f"第 {index} 页 messages 不同"
        assert new["tool_records"] == old["tool_records"], f"第 {index} 页 tool_records 不同"


def _assert_equivalent(ctx: AppContext, topic_id: str, *, limit: int, between=None,
                       start: str | None = None) -> list[dict]:
    new_pages = _walk(ctx, topic_id, limit=limit, between=between, start=start)
    legacy_pages = _walk(ctx, topic_id, limit=limit, legacy=True, between=between, start=start)
    _assert_same_as_legacy(new_pages, legacy_pages)
    return new_pages


def _assert_full_coverage(pages: list[dict], expected_ascending: list[str]) -> None:
    """页内升序、页间从新到旧；按页倒过来拼必须与期望完全一致（不丢、不重、顺序正确）。"""
    ascending = [m["id"] for page in reversed(pages) for m in page["messages"]]
    assert ascending == expected_ascending
    assert len(ascending) == len(set(ascending)), "同一页集里出现重复消息"


# ---------------------------------------------------------------------------
# 1. 规模边界：空 / 1 / 199 / 200 / 201 / 400 / 401
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("count", [0, 1, 199, 200, 201, 400, 401])
def test_page_matches_legacy_across_sizes(ctx, count):
    topic = _topic(ctx, f"规模{count}")
    expected = _seed(ctx, topic, count)

    pages = _assert_equivalent(ctx, topic, limit=200)
    _assert_full_coverage(pages, expected)

    # 首屏规则：最多 200 条；不足一页时没有下一页游标
    first = pages[0]
    assert len(first["messages"]) == min(200, count)
    assert first["has_more"] is (count > 200)
    if count == 0:
        assert first["messages"] == [] and first["next_before"] is None


# ---------------------------------------------------------------------------
# 2. 大量完全相同的时间戳（且必然跨越页边界）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("limit", [1, 3, 7, 50, 137, 200])
def test_identical_timestamps_across_page_boundaries(ctx, limit):
    topic = _topic(ctx, f"同秒-{limit}")
    # 每 7 条共用一个 created_at；137 条 = 20 个时间戳，页大小与「同秒组」互不整除
    expected = _seed(ctx, topic, 137, fragments=2, per_stamp=7)

    pages = _assert_equivalent(ctx, topic, limit=limit)
    _assert_full_coverage(pages, expected)

    # 页边界必须钉在消息的 (created_at, id) 上：next_before 恰好是本页第一条
    for page in pages:
        if page["has_more"]:
            head = page["messages"][0]
            assert page["next_before"] == _legacy_format_cursor(head["created_at"], head["id"])


# ---------------------------------------------------------------------------
# 3. 多片段交错 + 其它话题并存：不跨话题
# ---------------------------------------------------------------------------


def test_multi_fragment_interleaved_with_other_topics(ctx):
    topic = _topic(ctx, "多片段")
    other = _topic(ctx, "别的话题")
    fragment_ids = [_fragment(ctx, topic, f"inter-{i}") for i in range(3)]
    other_fragment = _fragment(ctx, other, "other")

    expected: list[str] = []
    other_ids: list[str] = []
    for i in range(150):
        message_id = _message(
            ctx,
            message_id=f"mine{i:05d}",
            fragment_id=fragment_ids[i % 3],
            created_at=_stamp(i),
            turn_id=f"turn{i // 4:04d}",
        )
        expected.append(message_id)
        # 别的话题在同一条时间线上交错写入（分页不能读到它）
        other_id = _message(
            ctx, message_id=f"other{i:05d}", fragment_id=other_fragment, created_at=_stamp(i)
        )
        other_ids.append(other_id)

    pages = _assert_equivalent(ctx, topic, limit=40)
    _assert_full_coverage(pages, expected)
    assert not (set(m["id"] for p in pages for m in p["messages"]) & set(other_ids))

    other_pages = _walk(ctx, other, limit=40)
    _assert_full_coverage(other_pages, other_ids)


# ---------------------------------------------------------------------------
# 4. 片段改挂到别的话题（话题迁移）后，两边都自洽
# ---------------------------------------------------------------------------


def test_fragment_moved_to_another_topic(ctx):
    topic_a = _topic(ctx, "A 话题")
    topic_b = _topic(ctx, "B 话题")
    frag_a1 = _fragment(ctx, topic_a, "a1")
    frag_a2 = _fragment(ctx, topic_a, "a2")
    frag_b = _fragment(ctx, topic_b, "b1")

    ids_a1 = [
        _message(ctx, message_id=f"a1-{i:03d}", fragment_id=frag_a1, created_at=_stamp(i))
        for i in range(60)
    ]
    ids_a2 = [
        _message(ctx, message_id=f"a2-{i:03d}", fragment_id=frag_a2, created_at=_stamp(60 + i))
        for i in range(40)
    ]
    ids_b = [
        _message(ctx, message_id=f"b-{i:03d}", fragment_id=frag_b, created_at=_stamp(200 + i))
        for i in range(15)
    ]

    _assert_full_coverage(_assert_equivalent(ctx, topic_a, limit=13), ids_a1 + ids_a2)

    # 片段 a2 整段改挂到 B 话题
    ctx.conn.execute("UPDATE fragments SET topic_id = ? WHERE id = ?", (topic_b, frag_a2))

    pages_a = _assert_equivalent(ctx, topic_a, limit=13)
    _assert_full_coverage(pages_a, ids_a1)
    pages_b = _assert_equivalent(ctx, topic_b, limit=13)
    # B 话题的时间升序是 a2（更早）在 b 之前
    _assert_full_coverage(pages_b, ids_a2 + ids_b)


# ---------------------------------------------------------------------------
# 5. 读取期间新增消息（比游标新 / 比游标旧各一条）
# ---------------------------------------------------------------------------


def test_new_messages_arriving_while_paging(ctx, tmp_path):
    topic = _topic(ctx, "边翻边写")
    expected = _seed(ctx, topic, 120)
    legacy_ctx = _clone_ctx(ctx, tmp_path, "legacy-new.db")

    def between(target: AppContext, page_no: int) -> None:
        if page_no == 1:
            # 比已读范围更新：后续页只往更早翻，任何实现都不该再看到它
            target.conn.execute(
                "INSERT OR IGNORE INTO messages "
                "(id, fragment_id, role, content, content_type, created_at, raw, turn_id) "
                "VALUES ('late-newest', 'frag-m-0', 'user', '新消息', 'text', "
                "'2030-01-01T00:00:00+00:00', '{}', NULL)"
            )
        elif page_no == 2:
            # 比游标更旧、但翻页开始时还不存在：语义上属于「更早的历史」，
            # 只要两边都在同一时刻写入，就必须给出同样的结果。
            target.conn.execute(
                "INSERT OR IGNORE INTO messages "
                "(id, fragment_id, role, content, content_type, created_at, raw, turn_id) "
                "VALUES ('late-older', 'frag-m-0', 'user', '补写更早的消息', 'text', "
                "'2025-12-31T23:59:59+00:00', '{}', NULL)"
            )

    new_pages = _walk(ctx, topic, limit=25, between=between)
    legacy_pages = _walk(legacy_ctx, topic, limit=25, legacy=True, between=between)
    _assert_same_as_legacy(new_pages, legacy_pages)

    ascending = [m["id"] for p in reversed(new_pages) for m in p["messages"]]
    assert len(ascending) == len(set(ascending)), "翻页途中新增消息导致重复"
    assert "late-newest" not in ascending
    # 首屏之后补写的「更早」消息会出现在最后一页（与旧实现一致）
    assert "late-older" in ascending
    assert ascending == [i for i in _expected_ascending(ctx, topic) if i != "late-newest"]
    assert set(expected) <= set(ascending)


# ---------------------------------------------------------------------------
# 6. 读取期间删除消息
# ---------------------------------------------------------------------------


def test_deleted_messages_between_pages(ctx, tmp_path):
    topic = _topic(ctx, "边翻边删")
    ids = _seed(ctx, topic, 90, fragments=3)
    legacy_ctx = _clone_ctx(ctx, tmp_path, "legacy-del.db")

    def between(target: AppContext, page_no: int) -> None:
        if page_no == 1:
            # 删掉一条尚未读到的消息（更早的页里）与一条已读过的消息
            target.conn.execute("DELETE FROM messages WHERE id IN (?, ?)", (ids[5], ids[-3]))

    new_pages = _walk(ctx, topic, limit=10, between=between)
    legacy_pages = _walk(legacy_ctx, topic, limit=10, legacy=True, between=between)
    _assert_same_as_legacy(new_pages, legacy_pages)

    flattened = [m["id"] for p in new_pages for m in p["messages"]]
    assert len(flattened) == len(set(flattened))
    # 已读过的页是快照：删掉 ids[-3] 时它已经在第 1 页里了，翻页不会把它追回；
    # 尚未读到的 ids[5] 则必须消失。
    assert set(flattened) == set(ids) - {ids[5]}
    _assert_full_coverage(new_pages, [i for i in ids if i != ids[5]])


# ---------------------------------------------------------------------------
# 7. 无效游标：按「从最新开始」，不崩
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "cursor",
    [
        None,
        "",
        "no-pipe-at-all",
        "|",
        "abc|",
        "||",
        "2026-01-01T00:00:00+00:00|",
        "not-a-cursor",
        "a|b|",
    ],
)
def test_invalid_cursor_falls_back_to_newest(ctx, cursor):
    topic = _topic(ctx, "坏游标")
    _seed(ctx, topic, 12)

    new_page = ctx.session_messages_page(topic, limit=5, before=cursor)
    legacy_page = _legacy_page(ctx, topic, limit=5, before=cursor)
    assert new_page["messages"] == legacy_page["messages"]
    assert new_page["has_more"] == legacy_page["has_more"] is True
    assert new_page["next_before"] == legacy_page["next_before"]
    assert new_page["messages"][-1]["id"] == "m00011"


def test_well_formed_cursor_before_first_message_returns_empty(ctx):
    topic = _topic(ctx, "游标早于全部")
    _seed(ctx, topic, 5)
    cursor = "2000-01-01T00:00:00+00:00|m00000"
    page = ctx.session_messages_page(topic, limit=5, before=cursor)
    assert page["messages"] == []
    assert page["has_more"] is False
    assert page["next_before"] is None
    assert page == _legacy_page(ctx, topic, limit=5, before=cursor)


# ---------------------------------------------------------------------------
# 8. limit 归一化：0 / 负数 / 超上限 / None
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "limit,expected_size",
    [
        (0, SESSION_PAGE_DEFAULT_LIMIT),   # 0 是假值 -> 退回默认值（既有行为）
        (-5, 1),                           # 负数 -> 夹到 1
        (1, 1),
        (200, 200),
        (500, 500),
        (501, SESSION_PAGE_MAX_LIMIT),     # 超上限 -> 夹到 500
        (10**6, SESSION_PAGE_MAX_LIMIT),
        (None, SESSION_PAGE_DEFAULT_LIMIT),
    ],
)
def test_limit_normalization_matches_legacy(ctx, limit, expected_size):
    topic = _topic(ctx, f"limit-{limit}")
    _seed(ctx, topic, 520)

    new_page = ctx.session_messages_page(topic, limit=limit)
    legacy_page = _legacy_page(ctx, topic, limit=limit)
    assert len(new_page["messages"]) == expected_size
    assert new_page == legacy_page

    # 用归一化后的页大小翻完，仍不丢不重
    pages = _assert_equivalent(ctx, topic, limit=limit)
    _assert_full_coverage(pages, _expected_ascending(ctx, topic))


# ---------------------------------------------------------------------------
# 9. 附件 / 卡片引用 / 工具执行记录
# ---------------------------------------------------------------------------


def test_attachments_cards_and_tool_records_are_paged_identically(ctx):
    topic = _topic(ctx, "附件与卡片")
    fragment = _fragment(ctx, topic, "att")
    ids: list[str] = []
    for i in range(30):
        if i % 5 == 0:
            content_type, raw = "attachment", '{"attachment_id": "att-%02d", "kind": "copy"}' % i
        elif i % 5 == 1:
            content_type, raw = "card", '{"card_id": "card-%02d", "version": 3}' % i
        else:
            content_type, raw = "text", '{"usage": {"prompt": %d}}' % i
        ids.append(
            _message(
                ctx,
                message_id=f"mix{i:03d}",
                fragment_id=fragment,
                created_at=_stamp(i),
                content_type=content_type,
                raw=raw,
                turn_id=f"turn{i // 2:03d}",
            )
        )

    # 每个 turn 一条工具执行记录（预览随消息返回）
    for turn in range(15):
        ctx.conn.execute(
            "INSERT INTO tool_records (id, turn_id, topic_id, call_id, seq, tool_name, arguments, "
            "output, status, error, duration_ms, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (f"tr{turn:03d}", f"turn{turn:03d}", topic, f"call{turn}", 0, "read_file",
             '{"path": "a.py"}', "输出", "success", "", 12, _stamp(turn)),
        )

    pages = _assert_equivalent(ctx, topic, limit=7)
    _assert_full_coverage(pages, ids)

    seen = [record for page in pages for record in page["tool_records"]]
    assert seen, "工具预览应当随消息一起返回"
    assert {record["turn_id"] for record in seen} == {f"turn{t:03d}" for t in range(15)}
    # 逐条内容也要与旧实现一致（按 turn 聚合，不带输出全文）
    legacy_pages = _walk(ctx, topic, limit=7, legacy=True)
    assert seen == [record for page in legacy_pages for record in page["tool_records"]]
    assert all("arguments" not in record for record in seen)


# ---------------------------------------------------------------------------
# 10. 大量小话题并存
# ---------------------------------------------------------------------------


def test_many_small_topics_are_isolated(ctx):
    topics: dict[str, list[str]] = {}
    for t in range(30):
        topic_id = _topic(ctx, f"小话题{t:02d}")
        topics[topic_id] = _seed(ctx, topic_id, 12, fragments=2, prefix=f"t{t:02d}m")

    for topic_id, expected in topics.items():
        pages = _assert_equivalent(ctx, topic_id, limit=5)
        _assert_full_coverage(pages, expected)
        assert {m["id"][:2] for p in pages for m in p["messages"]} == {expected[0][:2]}


# ---------------------------------------------------------------------------
# 11. 大杂烩：连续翻完全部历史，页边界一致
# ---------------------------------------------------------------------------


def test_full_history_walk_is_exact_with_mixed_shapes(ctx):
    topic = _topic(ctx, "大杂烩")
    expected = _seed(ctx, topic, 500, fragments=6, per_stamp=4, with_turn_ids=True)

    pages = _assert_equivalent(ctx, topic, limit=37)
    _assert_full_coverage(pages, expected)

    # 页边界：除最后一页外每页都满 37，且 has_more / next_before 与页头严格对应
    for index, page in enumerate(pages):
        if index < len(pages) - 1:
            assert len(page["messages"]) == 37
            assert page["has_more"] is True
            head = page["messages"][0]
            assert page["next_before"] == _legacy_format_cursor(head["created_at"], head["id"])
        else:
            assert page["has_more"] is False
            assert page["next_before"] is None
    assert sum(len(p["messages"]) for p in pages) == 500
