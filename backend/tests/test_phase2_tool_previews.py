# -*- coding: utf-8 -*-
"""Phase 2 优化 C5/C6/C7：工具输出预览只取必要内容。

被测：agent.storage.tool_records.previews_for_turns / _preview_from_row / get_record。

现状（优化前）：预览查询 SELECT ... output ... 把每条最多 40,000 字的输出全文搬进
Python，再 len() / 切片；100 条 × 4 万字就是 400 万字符的无谓传输。

优化后：SQL 只返回 substr(..., 1, 400)、length(...) 与「是否含 U+0000」标记；
全文只在 get_record()（用户展开某张卡片）时读。

钉住的事：
1. 返回字段与顺序完全不变，ORDER BY created_at ASC, seq ASC，按 turn_id 归属；
2. 0/20/100 条 × 400/4,000/40,000 字的输出与原实现逐条一致；
3. 中文 / Emoji / 组合字符 / 换行 / 制表符 / 空串 / NULL / 文本中间 U+0000 /
   400 字边界前后 / >40,000 字带现有截断说明：全部与 Python len()/切片逐字节一致；
4. SQLite length()/substr() 在 U+0000 处提前截断 → 识别这类记录，**批量**取回全文
   回退处理（不是每条一次查询），不改变原始输出、不做有损编码转换；
5. 常规预览路径不再向 Python 返回长输出：传输字符数 / 峰值内存 / 耗时实测。

优化前的查询与派生原样保存在 _legacy_previews()，作为等价性对照。

运行：cd backend
  uv run --frozen --extra dev pytest tests/test_phase2_tool_previews.py -q -s
"""

from __future__ import annotations

import gc
import re
import sqlite3
import statistics
import time
import tracemalloc
from datetime import datetime, timedelta, timezone

import pytest

from agent.storage import tool_records
from agent.storage.tool_records import (
    MAX_TEXT_CHARS,
    PREVIEW_CHARS,
    get_record,
    previews_for_turns,
    prune_outputs,
    record_tool_call,
)

EXPECTED_FIELDS = [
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
]


# ---------------------------------------------------------------------------
# 优化前的实现（逐字保留，作为等价性对照；只供本测试使用）
# ---------------------------------------------------------------------------


def _legacy_item(row: dict) -> dict:
    output = row.get("output") or ""
    return {
        "id": row["id"],
        "turn_id": row["turn_id"],
        "call_id": row["call_id"],
        "seq": row["seq"],
        "tool_name": row["tool_name"],
        "title": tool_records._tool_title(row["tool_name"]),
        "status": row["status"],
        "error": row["error"],
        "duration_ms": row["duration_ms"],
        "truncated": bool(row["truncated"]),
        "output_missing": bool(row["output_missing"]),
        "missing_reason": row["missing_reason"],
        "output_chars": len(output),
        "preview": output[:PREVIEW_CHARS],
        "created_at": row["created_at"],
        "code": row.get("code"),
        "category": row.get("category"),
        "recoverable": (
            None if row.get("recoverable") is None else bool(row["recoverable"])
        ),
        "result_status": row.get("result_status"),
    }


def _legacy_previews(conn, turn_ids: list[str]) -> list[dict]:
    ids = [str(t) for t in turn_ids if str(t or "")]
    if not ids:
        return []
    placeholders = ",".join("?" for _ in ids)
    rows = conn.execute(
        "SELECT id, turn_id, call_id, seq, tool_name, output, status, error, duration_ms, "
        "truncated, output_missing, missing_reason, created_at, code, category, "
        "recoverable, result_status FROM tool_records "
        f"WHERE turn_id IN ({placeholders}) ORDER BY created_at ASC, seq ASC",
        ids,
    ).fetchall()
    return [_legacy_item(dict(row)) for row in rows]


# ---------------------------------------------------------------------------
# 计数连接
# ---------------------------------------------------------------------------


class _Counter:
    def __init__(self) -> None:
        self.calls = 0
        self.rows = 0
        self.chars = 0
        self.sql: list[str] = []


class _CountingCursor:
    def __init__(self, cursor: sqlite3.Cursor, counter: _Counter) -> None:
        self._cursor = cursor
        self._counter = counter

    def fetchall(self):
        rows = self._cursor.fetchall()
        self._counter.rows += len(rows)
        for row in rows:
            for value in tuple(row):
                if isinstance(value, str):
                    self._counter.chars += len(value)
        return rows

    def fetchone(self):
        return self._cursor.fetchone()

    def __getattr__(self, name):  # pragma: no cover - 透传
        return getattr(self._cursor, name)


class _CountingConnection:
    def __init__(self, conn: sqlite3.Connection, counter: _Counter) -> None:
        self._conn = conn
        self._counter = counter

    def execute(self, sql, parameters=()):  # noqa: ANN001
        self._counter.calls += 1
        self._counter.sql.append(str(sql))
        return _CountingCursor(self._conn.execute(sql, parameters), self._counter)

    def __getattr__(self, name):  # pragma: no cover - 透传
        return getattr(self._conn, name)


# ---------------------------------------------------------------------------
# 装置
# ---------------------------------------------------------------------------


def _stamp(offset: int) -> str:
    base = datetime(2026, 11, 1, tzinfo=timezone.utc)
    return (base + timedelta(seconds=offset)).isoformat()


_INSERT_SQL = (
    "INSERT INTO tool_records (id, turn_id, topic_id, call_id, seq, tool_name,"
    " arguments, output, status, error, duration_ms, truncated, output_missing,"
    " missing_reason, created_at, code, category, recoverable, result_status)"
    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)


def _insert_raw(
    conn,
    *,
    record_id: str,
    turn_id: str,
    seq: int,
    output,
    created_at: str | None = None,
    tool_name: str = "fs_list",
    status: str = "success",
    error: str = "",
    truncated: int = 0,
    output_missing: int = 0,
    missing_reason: str = "",
    code=None,
    category=None,
    recoverable=None,
    result_status=None,
) -> None:
    conn.execute(
        _INSERT_SQL,
        (
            record_id,
            turn_id,
            "topic_p2c",
            f"call_{record_id}",
            seq,
            tool_name,
            "{}",
            output,
            status,
            error,
            12,
            truncated,
            output_missing,
            missing_reason,
            created_at or _stamp(seq),
            code,
            category,
            recoverable,
            result_status,
        ),
    )


def _timed(fn, repeats: int = 3) -> tuple[object, float]:
    fn()
    samples: list[float] = []
    result = None
    for _ in range(repeats):
        start = time.perf_counter()
        result = fn()
        samples.append(time.perf_counter() - start)
    return result, statistics.median(samples)


def _peak(fn) -> int:
    gc.collect()
    tracemalloc.start()
    try:
        tracemalloc.reset_peak()
        fn()
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    return int(peak)


def _counted_previews(conn, turn_ids: list[str]):
    counter = _Counter()
    items = previews_for_turns(_CountingConnection(conn, counter), turn_ids)
    return items, counter


def _counted_legacy(conn, turn_ids: list[str]):
    counter = _Counter()
    items = _legacy_previews(_CountingConnection(conn, counter), turn_ids)
    return items, counter


# ---------------------------------------------------------------------------
# 矩阵：20/100 条 × 400/4,000/40,000 字
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("count", "chars"),
    [(20, 400), (20, 4000), (20, 40000), (100, 4000), (100, 40000)],
)
def test_preview_matrix_equivalence_and_transfer(db_conn, count, chars):
    turn_id = f"turn_p2c_preview_{count}_{chars}"
    for index in range(count):
        prefix = f"{index:04d}:"
        output = prefix + "x" * (chars - len(prefix))
        _insert_raw(
            db_conn,
            record_id=f"tr_{count}_{chars}_{index}",
            turn_id=turn_id,
            seq=index + 1,
            output=output,
        )
    db_conn.commit()

    legacy_items, legacy_counter = _counted_legacy(db_conn, [turn_id])
    new_items, new_counter = _counted_previews(db_conn, [turn_id])

    # 1) 字段与顺序完全一致，逐条内容完全一致。
    assert [list(item) for item in new_items] == [EXPECTED_FIELDS] * count
    assert new_items == legacy_items
    assert [item["seq"] for item in new_items] == list(range(1, count + 1))
    for item, index in zip(new_items, range(count)):
        assert item["output_chars"] == chars
        assert len(item["preview"]) == min(PREVIEW_CHARS, chars)
        assert item["preview"] == (f"{index:04d}:" + "x" * (chars - 5))[:PREVIEW_CHARS]

    # 2) 常规路径一条 SQL、返回行数不变，但传输量不再随输出长度增长。
    assert new_counter.calls == 1, new_counter.sql
    assert new_counter.rows == count
    assert legacy_counter.calls == 1
    if chars >= 4000:
        assert new_counter.chars * 2 < legacy_counter.chars
    else:
        assert new_counter.chars <= legacy_counter.chars + count * 200

    # 3) 实测：耗时 / 峰值内存（打印给报告，断言只钉结构性事实）。
    legacy_median = _timed(lambda: _counted_legacy(db_conn, [turn_id]))[1]
    new_median = _timed(lambda: _counted_previews(db_conn, [turn_id]))[1]
    legacy_peak = _peak(lambda: _counted_legacy(db_conn, [turn_id]))
    new_peak = _peak(lambda: _counted_previews(db_conn, [turn_id]))
    if chars == 40000:
        assert new_peak < legacy_peak
        assert new_counter.chars < legacy_counter.chars / 20

    print(
        f"\nP2C-PREVIEW rows={count} chars={chars} "
        f"new_ms={new_median * 1000:.3f} legacy_ms={legacy_median * 1000:.3f} "
        f"new_transfer={new_counter.chars} legacy_transfer={legacy_counter.chars} "
        f"new_peak={new_peak / 1024:.0f}KiB legacy_peak={legacy_peak / 1024:.0f}KiB"
    )


# ---------------------------------------------------------------------------
# 边界：特殊字符 / 截断 / 已清理 / 缺失 / 失败 / U+0000
# ---------------------------------------------------------------------------


def test_preview_edge_cases_are_byte_identical(db_conn):
    turn_id = "turn_p2c_edge"
    seq = 0
    expected: dict[str, str] = {}

    def add(record_id: str, output, **kwargs) -> None:
        nonlocal seq
        seq += 1
        _insert_raw(
            db_conn,
            record_id=record_id,
            turn_id=turn_id,
            seq=seq,
            output=output,
            created_at=_stamp(seq),
            **kwargs,
        )

    add("tr_ascii", "plain english output")
    add("tr_chinese", "中文输出：整理这组资料，结果是一张卡片。")
    add("tr_emoji", "🙂😀🎉👨‍👩‍👧‍👦" * 120)
    add("tr_multibyte", "ßüñîçødé—«»“”…" * 60)
    add("tr_combining", "e\u0301a\u0308o\u0308" * 200)
    add("tr_newline", "第一行\n第二行\r\n第三行\n" * 80)
    add("tr_tab", "列一\t列二\t列三" * 80)
    add("tr_empty", "")
    add("tr_nul_middle", "A" * 100 + "\x00" + "B" * 500)
    add("tr_nul_boundary", "A" * 399 + "\x00" + "B" * 10)
    add("tr_nul_after400", "A" * 400 + "\x00" + "B" * 100)
    add("tr_nul_first", "\x00" + "剩余正文" * 100)
    for record_id in (
        "tr_nul_middle",
        "tr_nul_boundary",
        "tr_nul_after400",
        "tr_nul_first",
    ):
        raw = db_conn.execute(
            "SELECT output FROM tool_records WHERE id = ?", (record_id,)
        ).fetchone()["output"]
        expected[record_id] = raw

    # 真实写入路径：超过 40,000 字 → 现有截断规则 + 截断说明。
    long_id = record_tool_call(
        db_conn,
        turn_id=turn_id,
        call_id="call_long",
        seq=200,
        tool_name="web_fetch",
        arguments={},
        output="A" * (MAX_TEXT_CHARS + 500),
        status="success",
    )
    # 已清理输出（retention）。
    pruned_id = record_tool_call(
        db_conn,
        turn_id=turn_id,
        call_id="call_pruned",
        seq=201,
        tool_name="fs_list",
        arguments={},
        output="会被清理的输出",
        status="success",
    )
    db_conn.execute(
        "UPDATE tool_records SET created_at = '2020-01-01T00:00:00+00:00' WHERE id = ?",
        (pruned_id,),
    )
    assert prune_outputs(db_conn, 90) >= 1
    # 用户关掉「保存输出全文」。
    missing_id = record_tool_call(
        db_conn,
        turn_id=turn_id,
        call_id="call_missing",
        seq=202,
        tool_name="fs_read",
        arguments={},
        output="不会保存",
        status="success",
        save_output=False,
    )
    # 失败记录（错误原因照常保留）。
    failed_id = record_tool_call(
        db_conn,
        turn_id=turn_id,
        call_id="call_failed",
        seq=203,
        tool_name="fs_read",
        arguments={},
        output="",
        status="failed",
        error="读取失败：路径不存在",
        code="not_found",
        category="input",
        recoverable=False,
        result_status="failed",
    )
    db_conn.commit()

    legacy_items, legacy_counter = _counted_legacy(db_conn, [turn_id])
    new_items, new_counter = _counted_previews(db_conn, [turn_id])
    assert new_items == legacy_items
    assert [list(item) for item in new_items] == [EXPECTED_FIELDS] * len(new_items)

    by_id = {item["id"]: item for item in new_items}
    # U+0000：SQLite 的 length()/substr() 会在 NUL 处提前截断；必须回退成 Python 语义。
    for record_id, raw in expected.items():
        item = by_id[record_id]
        assert item["output_chars"] == len(raw)
        assert item["preview"] == raw[:PREVIEW_CHARS]
    assert by_id["tr_nul_middle"]["output_chars"] == 601
    assert by_id["tr_nul_middle"]["preview"] == "A" * 100 + "\x00" + "B" * 299
    assert by_id["tr_nul_boundary"]["output_chars"] == 410
    assert by_id["tr_nul_boundary"]["preview"].endswith("\x00")

    # 常规英文 / 中文 / Emoji / 组合字符 / 换行 / 制表符 / 空串：逐字节一致。
    assert by_id["tr_chinese"]["preview"] == "中文输出：整理这组资料，结果是一张卡片。"
    emoji_text = "🙂😀🎉👨‍👩‍👧‍👦" * 120
    assert by_id["tr_emoji"]["output_chars"] == len(emoji_text)
    assert by_id["tr_emoji"]["preview"] == emoji_text[:PREVIEW_CHARS]
    assert by_id["tr_combining"]["preview"] == ("e\u0301a\u0308o\u0308" * 200)[:PREVIEW_CHARS]
    assert by_id["tr_newline"]["preview"] == (
        "第一行\n第二行\r\n第三行\n" * 80
    )[:PREVIEW_CHARS]
    assert by_id["tr_tab"]["preview"] == ("列一\t列二\t列三" * 80)[:PREVIEW_CHARS]
    assert by_id["tr_empty"]["preview"] == ""
    assert by_id["tr_empty"]["output_chars"] == 0

    # 现有截断规则不变：正文 + 说明，且 output_chars 是实际保存后的长度。
    stored_long = db_conn.execute(
        "SELECT output, truncated FROM tool_records WHERE id = ?", (long_id,)
    ).fetchone()
    assert stored_long["truncated"] == 1
    assert "已截断" in stored_long["output"]
    assert by_id[long_id]["output_chars"] == len(stored_long["output"])
    assert by_id[long_id]["preview"] == stored_long["output"][:PREVIEW_CHARS]
    assert by_id[long_id]["truncated"] is True

    # 已清理 / 缺失 / 失败状态不变。
    assert by_id[pruned_id]["output_missing"] is True
    assert by_id[pruned_id]["missing_reason"] == "retention"
    assert by_id[pruned_id]["preview"] == "" and by_id[pruned_id]["output_chars"] == 0
    assert by_id[missing_id]["output_missing"] is True
    assert by_id[missing_id]["missing_reason"] == "setting"
    assert by_id[failed_id]["status"] == "failed"
    assert by_id[failed_id]["error"] == "读取失败：路径不存在"
    assert by_id[failed_id]["code"] == "not_found"
    assert by_id[failed_id]["category"] == "input"
    assert by_id[failed_id]["recoverable"] is False
    assert by_id[failed_id]["result_status"] == "failed"

    # U+0000 记录只触发**一次批量**全文回退（不是每条一次查询）。
    nul_ids = [record_id for record_id in expected]
    fallback_queries = [
        sql for sql in new_counter.sql if re.search(r"SELECT id, output FROM tool_records", sql)
    ]
    assert len(fallback_queries) == 1, new_counter.sql
    assert "WHERE id IN" in fallback_queries[0]
    assert len(nul_ids) > 1
    # 全长输出只在 get_record() 的完整读取里出现。
    for record_id, raw in expected.items():
        full = get_record(db_conn, record_id)
        assert full["output"] == raw
        assert full["preview"] == raw[:PREVIEW_CHARS]
        assert full["output_chars"] == len(raw)


def test_preview_query_does_not_project_full_output(db_conn):
    turn_id = "turn_p2c_shape"
    _insert_raw(
        db_conn,
        record_id="tr_shape",
        turn_id=turn_id,
        seq=1,
        output="y" * 5000,
    )
    db_conn.commit()
    _items, counter = _counted_previews(db_conn, [turn_id])
    preview_sql = [sql for sql in counter.sql if "FROM tool_records" in sql][0]
    assert "substr(COALESCE(output, ''), 1, ?)" in preview_sql
    assert "length(COALESCE(output, ''))" in preview_sql
    assert re.search(r",\s*output\s*,", preview_sql) is None
    assert "instr(CAST(output AS BLOB), X'00')" in preview_sql


def test_null_output_is_treated_as_empty():
    """旧库 / 外部写入可能留下 NULL output：COALESCE 与旧实现 or '' 同义。"""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE tool_records (id TEXT PRIMARY KEY, turn_id TEXT NOT NULL,"
        " call_id TEXT NOT NULL DEFAULT '', seq INTEGER NOT NULL DEFAULT 0,"
        " tool_name TEXT NOT NULL, arguments TEXT NOT NULL DEFAULT '{}', output TEXT,"
        " status TEXT NOT NULL DEFAULT 'success', error TEXT NOT NULL DEFAULT '',"
        " duration_ms INTEGER, truncated INTEGER NOT NULL DEFAULT 0,"
        " output_missing INTEGER NOT NULL DEFAULT 0,"
        " missing_reason TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL,"
        " code TEXT, category TEXT, recoverable INTEGER, result_status TEXT)"
    )
    conn.execute(
        "INSERT INTO tool_records (id, turn_id, call_id, seq, tool_name, output,"
        " status, error, created_at) VALUES ('tr_null', 'turn_null', 'c1', 1,"
        " 'fs_list', NULL, 'success', '', '2026-11-01T00:00:00+00:00')"
    )
    new_items = previews_for_turns(conn, ["turn_null"])
    legacy_items = _legacy_previews(conn, ["turn_null"])
    assert new_items == legacy_items
    assert new_items[0]["preview"] == ""
    assert new_items[0]["output_chars"] == 0
    assert new_items[0]["output_missing"] is False


def test_empty_turn_list_returns_empty_without_query(db_conn):
    counter = _Counter()
    assert previews_for_turns(_CountingConnection(db_conn, counter), []) == []
    assert counter.calls == 0


def test_full_record_read_keeps_full_output(db_conn):
    turn_id = "turn_p2c_full"
    record_id = record_tool_call(
        db_conn,
        turn_id=turn_id,
        call_id="c_full",
        seq=1,
        tool_name="fs_read",
        arguments={"path": "C:/x.txt"},
        output="正文" * 3000,
        status="success",
    )
    full = get_record(db_conn, record_id)
    assert full["output"] == "正文" * 3000
    assert full["arguments"] == {"path": "C:/x.txt"}
    assert full["output_chars"] == len("正文" * 3000)
    assert full["preview"] == ("正文" * 3000)[:PREVIEW_CHARS]
