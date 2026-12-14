# -*- coding: utf-8 -*-
"""Phase 2 独立验收（Agent E）：互动意图执行记录的既有派生行为。

契约来源：interactive/records.py 的 build_record_key / build_version_sig /
decorate_messages / _RecordContext（读实现 + 既有 R2/R2B 定向测试）。

覆盖验收表：record_key（含授权版本段 / 旧格式）、record_head（页内最早，不是全话题）、
attempts 完整（失败失败成功仍报 3 次）、不同授权版本不混合、跨话题移动不遗漏、
历史标题快照优先、无执行记录时不多查、旧格式记录、读取失败降级 unknown。
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from agent.interactive import records, submission

from test_release_step2_d import (
    BOARD,
    SUBMISSION,
    _append_record_message,
    _get_messages,
    _journal,
    _make_app,
    _record_of,
    _seed_approved_intents,
    _set_intent,
    _topic,
)


@pytest.fixture()
def record_env(db_conn, settings):
    """真实 HTTP 读取通道（/api/session/messages）返回派生对象。"""
    app = _make_app(db_conn, settings)
    with TestClient(app) as client:
        yield client, app.state.ctx


@pytest.fixture()
def ctx(db_conn, settings):
    """不需要 HTTP 的纯读取用例：同一份 AppContext。"""
    return _make_app(db_conn, settings).state.ctx


def _append(
    ctx,
    topic,
    *,
    intent_ids,
    turn_id,
    versions=None,
    titles=None,
    attempt=1,
    source="confirm",
    created_at=None,
):
    """按新写侧落一条续作消息：带确认版本段的 record_key + 名称快照。"""
    vs = dict(versions or {str(item): 1 for item in intent_ids})
    key = records.build_record_key(SUBMISSION, intent_ids, vs)
    snapshot = None
    if titles is not None:
        snapshot = [
            {"id": str(intent_id), "title": str(titles.get(str(intent_id), ""))}
            for intent_id in intent_ids
        ]
    return _append_record_message(
        ctx,
        topic,
        intent_ids=intent_ids,
        turn_id=turn_id,
        attempt=attempt,
        source=source,
        record_key=key,
        versions=vs,
        intent_titles=snapshot,
        created_at=created_at,
    )


# --- record_key -------------------------------------------------------------


def test_record_key_uses_sorted_ids_and_only_authorized_versions():
    assert records.build_version_sig({"i2": 3, "i1": 2}) == "i1=v2,i2=v3"
    assert (
        records.build_record_key("sub1", ["i2", "i1"], {"i1": 2, "i2": 3})
        == "ie:sub1:i1=v2,i2=v3:i1,i2"
    )
    # 版本段只包含本次意图集里的意图
    assert records.build_record_key("sub1", ["i1"], {"i1": 2, "i9": 9}) == "ie:sub1:i1=v2:i1"
    # 没有版本事实 → 旧格式（旧调用方 / 旧记录兼容）
    assert records.build_record_key("sub1", ["i2", "i1"]) == "ie:sub1:i1,i2"
    # 缺提交身份 / 空意图集 → 空串（调用方按「无法核对」处理）
    assert records.build_record_key("", ["i1"]) == ""
    assert records.build_record_key("sub1", []) == ""


# --- attempts / head --------------------------------------------------------


def test_failed_failed_success_reports_three_complete_attempts(record_env):
    client, ctx = record_env
    ids = _seed_approved_intents(ctx.conn, titles=("整理这组资料",))
    intent_id = ids[0]
    topic, _fragment = _topic(ctx)
    _set_intent(ctx.conn, intent_id, status="completed")
    key_versions = {intent_id: 1}
    titles = {intent_id: "整理这组资料"}

    message_ids = []
    for number, (source, status) in enumerate(
        [("confirm", "failed"), ("retry", "failed"), ("retry", "completed")], start=1
    ):
        message_ids.append(
            _append(
                ctx,
                topic,
                intent_ids=ids,
                turn_id=f"turn_accept_{number}",
                versions=key_versions,
                titles=titles,
                attempt=number,
                source=source,
                created_at=f"2026-10-30T0{number}:00:00+00:00",
            )
        )
        _journal(ctx.conn, f"turn_accept_{number}", status)
        # 真实轮次绑定会触发「按 submission 补全历史」的第二条查询路径：
        # 同一条消息不能被数成两次 attempt。
        submission.bind_submission_turn(
            ctx.conn, submission_id=SUBMISSION, turn_id=f"turn_accept_{number}"
        )

    messages = _get_messages(client, topic)
    first = _record_of(messages, message_ids[0])
    second = _record_of(messages, message_ids[1])
    third = _record_of(messages, message_ids[2])

    assert first["record_head"] is True
    assert second["record_head"] is False and third["record_head"] is False
    assert [item["attempt"] for item in third["attempts"]] == [1, 2, 3], (
        "失败两次后成功仍要完整报告三次尝试"
    )
    assert [item["status"] for item in third["attempts"]] == [
        "failed",
        "failed",
        "completed",
    ]
    # 状态 / attempts 按整个话题派生，不因 head 合并而丢历史
    assert third["status"] == "completed"
    assert third["verified"] is True
    assert third["intents"][0]["attempts"] == 3


def test_record_head_is_computed_within_returned_page(record_env):
    client, ctx = record_env
    ids = _seed_approved_intents(ctx.conn, titles=("整理这组资料",))
    intent_id = ids[0]
    topic, _fragment = _topic(ctx)
    titles = {intent_id: "整理这组资料"}
    version = {intent_id: 1}

    newest = _append(
        ctx,
        topic,
        intent_ids=ids,
        turn_id="turn_page_2",
        versions=version,
        titles=titles,
        attempt=2,
        source="retry",
        created_at="2026-10-31T00:01:00+00:00",
    )
    oldest = _append(
        ctx,
        topic,
        intent_ids=ids,
        turn_id="turn_page_1",
        versions=version,
        titles=titles,
        attempt=1,
        created_at="2026-10-31T00:00:00+00:00",
    )

    latest_page = _get_messages(client, topic, limit=1)
    assert [item["id"] for item in latest_page] == [newest]
    latest_record = _record_of(latest_page, newest)
    assert latest_record["record_head"] is True, "页内只有这一条时它就是 head（与全话题无关）"
    assert [item["attempt"] for item in latest_record["attempts"]] == [1, 2]

    cursor = latest_page[0]["created_at"] + "|" + latest_page[0]["id"]
    older_page = _get_messages(client, topic, limit=1, before=cursor)
    assert [item["id"] for item in older_page] == [oldest]
    older_record = _record_of(older_page, oldest)
    assert older_record["record_head"] is True
    assert [item["attempt"] for item in older_record["attempts"]] == [1, 2]

    full_page = _get_messages(client, topic)
    full_records = [_record_of(full_page, mid) for mid in (oldest, newest)]
    assert [item["record_head"] for item in full_records] == [True, False]


def test_two_records_on_one_page_each_have_exactly_one_head(record_env):
    client, ctx = record_env
    ids = _seed_approved_intents(ctx.conn, titles=("整理这组资料",))
    intent_id = ids[0]
    topic, _fragment = _topic(ctx)

    a1 = _append(
        ctx,
        topic,
        intent_ids=ids,
        turn_id="turn_two_a1",
        versions={intent_id: 1},
        titles={intent_id: "整理这组资料"},
        attempt=1,
        created_at="2026-11-01T00:00:00+00:00",
    )
    b1 = _append(
        ctx,
        topic,
        intent_ids=ids,
        turn_id="turn_two_b1",
        versions={intent_id: 2},
        titles={intent_id: "整理这组资料（新）"},
        attempt=1,
        created_at="2026-11-01T00:01:00+00:00",
    )
    a2 = _append(
        ctx,
        topic,
        intent_ids=ids,
        turn_id="turn_two_a2",
        versions={intent_id: 1},
        titles={intent_id: "整理这组资料"},
        attempt=2,
        source="retry",
        created_at="2026-11-01T00:02:00+00:00",
    )

    page = _get_messages(client, topic)
    a_first = _record_of(page, a1)
    b_only = _record_of(page, b1)
    a_second = _record_of(page, a2)
    assert a_first["record_key"] != b_only["record_key"]
    assert a_first["record_head"] is True
    assert a_second["record_head"] is False
    assert b_only["record_head"] is True
    assert [item["attempt"] for item in a_second["attempts"]] == [1, 2]
    assert len(b_only["attempts"]) == 1


# --- 授权版本 / 跨话题 / 名称快照 -------------------------------------------


def test_different_authorization_versions_are_never_merged(record_env):
    client, ctx = record_env
    ids = _seed_approved_intents(ctx.conn, titles=("整理这组资料",))
    intent_id = ids[0]
    topic, _fragment = _topic(ctx)

    old_id = _append(
        ctx,
        topic,
        intent_ids=ids,
        turn_id="turn_ver_1",
        versions={intent_id: 1},
        titles={intent_id: "整理这组资料"},
        created_at="2026-11-02T00:00:00+00:00",
    )
    new_id = _append(
        ctx,
        topic,
        intent_ids=ids,
        turn_id="turn_ver_2",
        versions={intent_id: 2},
        titles={intent_id: "整理这组资料（新）"},
        created_at="2026-11-02T00:01:00+00:00",
    )

    page = _get_messages(client, topic)
    old = _record_of(page, old_id)
    new = _record_of(page, new_id)
    assert old["record_key"] == "ie:" + SUBMISSION + ":" + intent_id + "=v1:" + intent_id
    assert new["record_key"] == "ie:" + SUBMISSION + ":" + intent_id + "=v2:" + intent_id
    assert len(old["attempts"]) == 1 and len(new["attempts"]) == 1, "不同授权版本不合并时间线"
    assert old["title"] == "整理这组资料"
    assert new["title"] == "整理这组资料（新）"


def test_cross_topic_move_does_not_lose_attempts(record_env):
    client, ctx = record_env
    ids = _seed_approved_intents(ctx.conn, titles=("整理这组资料",))
    intent_id = ids[0]
    titles = {intent_id: "整理这组资料"}
    versions = {intent_id: 1}
    topic_a, _fragment_a = _topic(ctx, "原话题")
    topic_b, _fragment_b = _topic(ctx, "新话题")

    first_id = _append(
        ctx,
        topic_a,
        intent_ids=ids,
        turn_id="turn_cross_1",
        versions=versions,
        titles=titles,
        attempt=1,
        created_at="2026-11-03T00:00:00+00:00",
    )
    submission.bind_submission_turn(
        ctx.conn, submission_id=SUBMISSION, turn_id="turn_cross_1"
    )
    # 第二轮在另一个话题里发生（工具换话题时整轮跟着走）

    second_id = _append(
        ctx,
        topic_b,
        intent_ids=ids,
        turn_id="turn_cross_2",
        versions=versions,
        titles=titles,
        attempt=2,
        source="retry",
        created_at="2026-11-03T00:01:00+00:00",
    )
    submission.bind_submission_turn(
        ctx.conn, submission_id=SUBMISSION, turn_id="turn_cross_2"
    )

    page_b = _get_messages(client, topic_b)
    record_b = _record_of(page_b, second_id)
    assert [item["attempt"] for item in record_b["attempts"]] == [1, 2], (
        "更早的尝试在别的话题里也必须由提交轮次绑定补全"
    )
    assert record_b["record_head"] is True

    page_a = _get_messages(client, topic_a)
    assert [item["id"] for item in page_a] == [first_id], "页面仍只含本话题消息"
    first_record = _record_of(page_a, first_id)
    assert [item["attempt"] for item in first_record["attempts"]] == [1, 2]
    assert first_record["record_head"] is True


def test_title_snapshot_beats_current_intent_title(record_env):
    client, ctx = record_env
    ids = _seed_approved_intents(ctx.conn, titles=("整理这组资料",))
    intent_id = ids[0]
    topic, _fragment = _topic(ctx)
    message_id = _append(
        ctx,
        topic,
        intent_ids=ids,
        turn_id="turn_title",
        versions={intent_id: 1},
        titles={intent_id: "确认时的名称"},
    )
    ctx.conn.execute(
        "UPDATE board_intents SET title = ? WHERE id = ?", ("后来改过的名称", intent_id)
    )
    ctx.conn.commit()

    record = _record_of(_get_messages(client, topic), message_id)
    assert record["title"] == "确认时的名称"
    assert record["intents"][0]["title"] == "确认时的名称"
    assert record["scope"]["intent_titles"] == ["确认时的名称"]


# --- 旧格式 / 查询成本 / 读取失败 --------------------------------------------


def test_legacy_key_without_snapshot_is_kept_and_title_falls_back(record_env):
    client, ctx = record_env
    ids = _seed_approved_intents(ctx.conn, titles=("整理这组资料",))
    intent_id = ids[0]
    topic, _fragment = _topic(ctx)
    legacy_id = _append_record_message(
        ctx,
        topic,
        intent_ids=ids,
        turn_id="turn_legacy_accept",
        created_at="2026-11-04T00:00:00+00:00",
    )
    ctx.conn.execute(
        "UPDATE board_intents SET title = ? WHERE id = ?", ("现在的名称", intent_id)
    )
    ctx.conn.commit()

    record = _record_of(_get_messages(client, topic), legacy_id)
    assert record["record_key"] == "ie:" + SUBMISSION + ":" + intent_id, "旧 key 原样保留"
    assert record["title"] == "现在的名称", "没有快照时退回当前名称（不编造）"
    assert len(record["attempts"]) == 1
    row = ctx.conn.execute("SELECT raw FROM messages WHERE id = ?", (legacy_id,)).fetchone()
    raw_facts = json.loads(row["raw"])[records.RAW_KEY]
    assert raw_facts["record_key"] == record["record_key"], "旧消息 raw 不被改写"


def test_messages_without_execution_metadata_issue_no_queries(ctx):
    topic, _fragment = _topic(ctx)
    ctx.memory.append_message(topic_id=topic, role="user", content="普通消息")
    rows = ctx.conn.execute(
        "SELECT id, role, content, content_type, created_at, raw, turn_id"
        " FROM messages ORDER BY created_at, id"
    ).fetchall()
    messages = [dict(row) for row in rows]

    statements: list[str] = []
    ctx.conn.set_trace_callback(lambda sql: statements.append(sql))
    try:
        decorated = records.decorate_messages(ctx.conn, messages)
    finally:
        ctx.conn.set_trace_callback(None)

    assert statements == [], "没有执行记录时不得为派生再查数据库"
    assert all("intent_execution" not in message for message in decorated)


def test_read_failure_degrades_to_unknown_without_dropping_message(ctx):
    import sqlite3

    topic, _fragment = _topic(ctx)
    message_id = _append_record_message(
        ctx,
        topic,
        intent_ids=["i_missing"],
        turn_id="turn_broken",
    )
    row = ctx.conn.execute(
        "SELECT id, role, content, content_type, created_at, raw, turn_id"
        " FROM messages WHERE id = ?",
        (message_id,),
    ).fetchone()

    broken = sqlite3.connect(":memory:")
    broken.close()  # 任何查询都失败：必须降级而不是吞掉消息

    decorated = records.decorate_messages(broken, [dict(row)], topic_id=topic)
    assert len(decorated) == 1
    assert decorated[0]["id"] == message_id
    execution = decorated[0]["intent_execution"]
    assert execution["status"] == records.STATUS_UNKNOWN
    assert execution["verified"] is False
    assert execution["record_head"] is True
    assert execution["record_key"].startswith("ie:")


def test_decoration_query_count_does_not_grow_with_message_count(record_env):
    """同一 record 的页内消息变多，派生查询次数不应跟着增长（不是逐条查）。"""
    client, ctx = record_env
    ids = _seed_approved_intents(ctx.conn, titles=("整理这组资料",))
    intent_id = ids[0]
    topic, _fragment = _topic(ctx)
    versions = {intent_id: 1}
    titles = {intent_id: "整理这组资料"}

    def rows_for_page():
        return [
            dict(row)
            for row in ctx.conn.execute(
                "SELECT id, role, content, content_type, created_at, raw, turn_id"
                " FROM messages WHERE content_type = ? ORDER BY created_at, id",
                (records.CONTENT_TYPE,),
            )
        ]

    def query_count():
        statements: list[str] = []
        ctx.conn.set_trace_callback(lambda sql: statements.append(sql))
        try:
            records.decorate_messages(ctx.conn, rows_for_page(), topic_id=topic)
        finally:
            ctx.conn.set_trace_callback(None)
        return len(statements)

    _append(
        ctx,
        topic,
        intent_ids=ids,
        turn_id="turn_count_1",
        versions=versions,
        titles=titles,
        attempt=1,
        created_at="2026-12-01T00:00:00+00:00",
    )
    one = query_count()
    for number in range(2, 60):
        _append(
            ctx,
            topic,
            intent_ids=ids,
            turn_id="turn_count_" + str(number),
            versions=versions,
            titles=titles,
            attempt=number,
            source="retry",
            created_at="2026-12-01T00:{:02d}:00+00:00".format(number),
        )
    many = query_count()

    assert one >= 1 and one <= 12
    assert many <= one + 2, "派生查询次数不能随页内消息数增长（N+1）"
