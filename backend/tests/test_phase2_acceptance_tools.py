# -*- coding: utf-8 -*-
"""Phase 2 独立验收（Agent E）：工具调用预览 / 全文接口的既有契约。

契约来源：storage/tool_records.py 的 _preview / previews_for_turns / get_record /
prune_outputs，以及 api/server.py 的 /api/tool-records/{id}。

覆盖验收表：全字段（含 output_chars 是完整长度而不是 400）、特殊字符（中文、Emoji、
组合字符、换行、制表符、空串、U+0000、400 边界）、>40,000 截断、已清理与缺失输出、
详情接口、顺序与 turn 归属、预览查询不随 turn 数增长。
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from agent.api.server import create_app
from agent.credentials.store import MemoryKeyring
from agent.storage.tool_records import (
    MAX_TEXT_CHARS,
    PREVIEW_CHARS,
    get_record,
    prune_outputs,
    previews_for_turns,
    record_tool_call,
)


@pytest.fixture()
def client(db_conn, settings):
    app = create_app(settings, db_conn)
    app.state.ctx.credentials._kr = MemoryKeyring()
    with TestClient(app) as c:
        yield c


def _record(conn, **over) -> str:
    payload = dict(
        turn_id="turn_tool",
        topic_id="topic_tool",
        call_id="call_1",
        seq=1,
        tool_name="fs_read",
        arguments={"path": "材料.txt"},
        output="默认输出",
        status="success",
        error="",
        duration_ms=12,
    )
    payload.update(over)
    record_id = record_tool_call(conn, **payload)
    assert record_id
    return record_id


def _preview(conn, call_id: str) -> dict:
    return next(
        item for item in previews_for_turns(conn, ["turn_tool"]) if item["call_id"] == call_id
    )


REQUIRED_PREVIEW_KEYS = {
    "id",
    "turn_id",
    "call_id",
    "seq",
    "tool_name",
    "title",
    "status",
    "error",
    "duration_ms",
    "truncated",
    "output_missing",
    "missing_reason",
    "output_chars",
    "preview",
    "created_at",
    "code",
    "category",
    "recoverable",
    "result_status",
}


# --- 全字段 -----------------------------------------------------------------


def test_preview_has_all_contract_fields_and_matches_detail(db_conn):
    record_id = _record(
        db_conn,
        output="完整输出正文",
        code="exit_code=0",
        category="ok",
        recoverable=True,
        result_status="success",
    )
    preview = _preview(db_conn, "call_1")
    detail = get_record(db_conn, record_id)

    assert REQUIRED_PREVIEW_KEYS <= set(preview)
    assert preview["id"] == record_id
    assert preview["turn_id"] == "turn_tool"
    assert preview["call_id"] == "call_1"
    assert preview["seq"] == 1
    assert preview["tool_name"] == "fs_read"
    assert preview["status"] == "success"
    assert preview["error"] == ""
    assert preview["duration_ms"] == 12
    assert preview["truncated"] is False
    assert preview["output_missing"] is False
    assert preview["missing_reason"] == ""
    assert preview["code"] == "exit_code=0"
    assert preview["category"] == "ok"
    assert preview["recoverable"] is True
    assert preview["result_status"] == "success"
    assert preview["title"] and isinstance(preview["title"], str)

    # 预览对象与详情对象对同一字段给同一事实
    for key in REQUIRED_PREVIEW_KEYS - {"preview"}:
        assert detail[key] == preview[key], "字段 " + key + " 在预览与详情中不一致"


def test_output_chars_is_full_length_not_preview_length(db_conn):
    output = "A" * 5000
    _record(db_conn, output=output)
    preview = _preview(db_conn, "call_1")
    assert len(preview["preview"]) == PREVIEW_CHARS
    assert preview["output_chars"] == len(output), "output_chars 必须是完整输出长度"
    assert preview["truncated"] is False


# --- 特殊字符 ---------------------------------------------------------------


@pytest.mark.parametrize(
    "output",
    [
        "中文输出：材料与结论",
        "😀🎉👍",
        "e\u0301a\u0308o\u0302",          # 组合字符
        "第一行\n第二行\t结束\r\n",
        "",                               # 空串
        "a\x00b😀\x00",                    # U+0000（SQLite length()/substr() 会截断）
        "x" * 399,
        "x" * 400,                        # 预览边界
        "x" * 401,
    ],
    ids=["chinese", "emoji", "combining", "newline-tab", "empty", "nul", "399", "400", "401"],
)
def test_preview_preserves_special_characters(db_conn, output):
    _record(db_conn, output=output)
    preview = _preview(db_conn, "call_1")
    assert preview["output_chars"] == len(output)
    assert preview["preview"] == output[:PREVIEW_CHARS]
    assert preview["truncated"] is False
    assert get_record(db_conn, preview["id"])["output"] == output


# --- 40,000 截断 ------------------------------------------------------------


def test_output_over_max_is_truncated_with_marker_and_full_length_counts(db_conn):
    original = "B" * (MAX_TEXT_CHARS + 100)
    _record(db_conn, output=original)
    preview = _preview(db_conn, "call_1")
    detail = get_record(db_conn, preview["id"])

    assert preview["truncated"] is True
    assert preview["output_chars"] == len(detail["output"]), "计数以真实存储的全文为准"
    assert preview["output_chars"] > MAX_TEXT_CHARS
    assert preview["preview"] == detail["output"][:PREVIEW_CHARS]
    assert detail["output"].startswith("B" * MAX_TEXT_CHARS)
    assert "已截断" in detail["output"]
    assert str(len(original)) in detail["output"], "截断标记要说出原文长度"


def test_redaction_then_count_uses_stored_text(db_conn):
    secret = "sk-live-abcdef123456"
    _record(db_conn, output="token=" + secret + " 正文")
    preview = _preview(db_conn, "call_1")
    detail = get_record(db_conn, preview["id"])
    assert secret not in preview["preview"]
    assert secret not in detail["output"]
    assert preview["output_chars"] == len(detail["output"])


# --- 已清理 / 缺失输出 -------------------------------------------------------


def test_pruned_output_reports_missing_without_losing_record(db_conn):
    record_id = _record(db_conn, output="将被保留期清理的输出")
    db_conn.execute(
        "UPDATE tool_records SET created_at = '2000-01-01T00:00:00+00:00' WHERE id = ?",
        (record_id,),
    )
    db_conn.commit()
    assert prune_outputs(db_conn, 1) == 1

    preview = _preview(db_conn, "call_1")
    assert preview["output_missing"] is True
    assert preview["missing_reason"] == "retention"
    assert preview["output_chars"] == 0
    assert preview["preview"] == ""
    detail = get_record(db_conn, record_id)
    assert detail is not None, "只清输出，记录本身仍在"
    assert detail["output"] == ""
    assert detail["output_missing"] is True


def test_save_output_false_marks_missing_with_setting_reason(db_conn):
    _record(db_conn, output="用户关掉了输出保存", save_output=False)
    preview = _preview(db_conn, "call_1")
    assert preview["output_missing"] is True
    assert preview["missing_reason"] == "setting"
    assert preview["output_chars"] == 0
    assert preview["preview"] == ""
    assert preview["status"] == "success", "参数与状态照旧保留"


# --- 详情接口 ---------------------------------------------------------------


def test_detail_endpoint_returns_parsed_arguments_and_full_output(client):
    conn = client.app.state.ctx.conn
    record_id = _record(conn, output="c" * 900, arguments={"path": "a/b.txt", "line": 3})
    response = client.get("/api/tool-records/" + record_id)
    assert response.status_code == 200
    body = response.json()
    assert body["id"] == record_id
    assert body["arguments"] == {"path": "a/b.txt", "line": 3}
    assert body["output"] == "c" * 900
    assert body["output_chars"] == 900
    assert len(body["preview"]) == PREVIEW_CHARS
    assert body["truncated"] is False

    missing = client.get("/api/tool-records/does-not-exist")
    assert missing.status_code == 404


# --- 顺序 / turn 归属 / 查询成本 ---------------------------------------------


def test_previews_are_turn_scoped_deduped_and_time_ordered(db_conn):
    first = _record(db_conn, turn_id="tA", call_id="a1", seq=1, output="A1")
    second = _record(db_conn, turn_id="tA", call_id="a2", seq=2, output="A2")
    other = _record(db_conn, turn_id="tB", call_id="b1", seq=1, output="B1")
    db_conn.execute(
        "UPDATE tool_records SET created_at = '2026-01-01T00:00:03+00:00' WHERE id = ?", (first,)
    )
    db_conn.execute(
        "UPDATE tool_records SET created_at = '2026-01-01T00:00:01+00:00' WHERE id = ?", (second,)
    )
    db_conn.execute(
        "UPDATE tool_records SET created_at = '2026-01-01T00:00:02+00:00' WHERE id = ?", (other,)
    )
    db_conn.commit()

    only_a = previews_for_turns(db_conn, ["tA"])
    assert [item["call_id"] for item in only_a] == ["a2", "a1"], "按 created_at, seq 升序"
    both = previews_for_turns(db_conn, ["tA", "tB", "tA"])
    assert [item["call_id"] for item in both] == ["a2", "b1", "a1"]
    assert {item["turn_id"] for item in both} == {"tA", "tB"}
    assert previews_for_turns(db_conn, []) == []


def test_same_call_id_in_different_turns_is_distinct(db_conn):
    one = _record(db_conn, turn_id="t1", call_id="same", output="one")
    two = _record(db_conn, turn_id="t2", call_id="same", output="two")
    assert one != two
    rows = previews_for_turns(db_conn, ["t1", "t2"])
    assert {(row["turn_id"], row["call_id"]) for row in rows} == {("t1", "same"), ("t2", "same")}


def test_preview_query_count_does_not_grow_with_turns(db_conn):
    for index in range(3):
        _record(db_conn, turn_id="t" + str(index), call_id="c" + str(index), seq=index, output="o")

    statements: list[str] = []
    db_conn.set_trace_callback(lambda sql: statements.append(sql))
    try:
        previews_for_turns(db_conn, ["t0"])
        one = len(statements)
        statements.clear()
        previews_for_turns(db_conn, ["t" + str(index) for index in range(100)])
        many = len(statements)
    finally:
        db_conn.set_trace_callback(None)

    assert one <= 3, "单 turn 预览只允许常数条查询"
    assert many <= one, "预览查询次数不随 turn 数增长（不是 N+1）"
