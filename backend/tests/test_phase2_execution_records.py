# -*- coding: utf-8 -*-
"""Phase 2 优化 C1/C2/C3：历史执行记录按本页范围读取（不再扫全话题）。

被测：agent.interactive.records._RecordContext._load_groups / decorate_messages。

钉住的事：
1. 读取范围 = 本页记录 + 这些提交登记的历次轮次（board_submission_turns）+ 本页
   消息自己的轮次；话题里无关的历史执行消息不参与读取（行数 / 传输量 / 耗时与
   话题累计量脱钩）。
2. 完整语义不变：record_head 仍是页内最早；attempts 是记录的完整时间线；不同授权
   版本不混；跨话题移动不漏；历史标题快照优先；旧 record_key 原样保留。
3. 提交绑定不完整（旧数据 / 绑定丢失）时走**本页记录受限补读**（raw 里的
   submission_id / record_key 精确匹配），不是把全话题消息读回 Python 过滤。
4. 任何读取失败不削弱 decorate_messages 的降级：消息照常返回，记录 unknown +
   verified=false。

优化前的实现原样保存在 _legacy_load_groups()，作为逐条输出等价性的对照。

运行：cd backend
  uv run --frozen --extra dev pytest tests/test_phase2_execution_records.py -q -s
"""

from __future__ import annotations

import gc
import json
import statistics
import sqlite3
import time
import tracemalloc
from datetime import datetime, timedelta, timezone

import pytest

from agent.api.bus import EventBus
from agent.config import Settings
from agent.interactive import intent_service, records
from agent.services.app import AppContext
from agent.storage.db import transaction

from test_p3_b_support import add_submission, intent_scope, intent_spec, make_board

BOARD = "board_p2c"
RECORD_NAMES = ("A", "B", "C", "D", "E")


# ---------------------------------------------------------------------------
# 优化前的实现（逐字保留，作为等价性对照；只供本测试使用）
# ---------------------------------------------------------------------------


def _legacy_load_groups(self, messages, metas):  # noqa: ANN001
    groups: dict[str, list[dict]] = {}
    seen: set[str] = set()
    if self.topic_id:
        for row in records._query(
            self.conn,
            "SELECT id, created_at, content_type, raw, turn_id FROM messages"
            " WHERE content_type = ? AND fragment_id IN"
            " (SELECT id FROM fragments WHERE topic_id = ?)"
            " ORDER BY created_at, id",
            (records.CONTENT_TYPE, self.topic_id),
        ):
            record = dict(row)
            meta = records._metadata_of(record) or {}
            entry = {
                "id": str(record["id"]),
                "created_at": str(record.get("created_at") or ""),
                "turn_id": str(record.get("turn_id") or ""),
                "meta": meta,
            }
            groups.setdefault(records._key_for(meta, entry["id"]), []).append(entry)
            seen.add(entry["id"])
    submission_ids: list[str] = []
    for meta in list(metas) + [
        entry["meta"] for entries in groups.values() for entry in entries
    ]:
        value = str((meta or {}).get("submission_id") or "").strip()
        if value and value not in submission_ids:
            submission_ids.append(value)
    if submission_ids:
        for row in records._query(
            self.conn,
            "SELECT m.id, m.created_at, m.content_type, m.raw, m.turn_id FROM messages m"
            " WHERE m.content_type = ? AND m.turn_id IN"
            " (SELECT turn_id FROM board_submission_turns WHERE submission_id IN ({}))"
            " ORDER BY m.created_at, m.id".format(
                records._placeholders(submission_ids)
            ),
            (records.CONTENT_TYPE, *submission_ids),
        ):
            record = dict(row)
            message_id = str(record["id"])
            if message_id in seen:
                continue
            meta = records._metadata_of(record) or {}
            entry = {
                "id": message_id,
                "created_at": str(record.get("created_at") or ""),
                "turn_id": str(record.get("turn_id") or ""),
                "meta": meta,
            }
            groups.setdefault(records._key_for(meta, message_id), []).append(entry)
            seen.add(message_id)
    for message, meta in zip(messages, metas):
        if meta is None:
            continue
        message_id = str(message.get("id") or "")
        if not message_id or message_id in seen:
            continue
        entry = {
            "id": message_id,
            "created_at": str(message.get("created_at") or ""),
            "turn_id": str(message.get("turn_id") or ""),
            "meta": meta,
        }
        groups.setdefault(records._key_for(meta, message_id), []).append(entry)
    for entries in groups.values():
        entries.sort(key=lambda entry: (entry["created_at"], entry["id"]))
    return groups


# ---------------------------------------------------------------------------
# 计数连接：记录实际取回的行数 / 字符数 / SQL 次数
# （区分「数据库内部扫描」与「真正传到 Python 的数据量」）
# ---------------------------------------------------------------------------


def _sql_kind(sql: str) -> str:
    """按表名分类，把「消息 / 提交轮次 / 意图台账」的读取行数分开记录。"""
    text = str(sql)
    if "FROM messages" in text:
        return "messages"
    if "FROM board_submission_turns" in text:
        return "submission_turns"
    if "FROM board_intent_turns" in text:
        return "claims"
    if "FROM board_intent_retries" in text:
        return "retries"
    if "FROM board_executions" in text:
        return "executions"
    if "FROM board_intents" in text:
        return "intents"
    if "FROM board_submissions" in text:
        return "submissions"
    if "FROM boards" in text:
        return "boards"
    if "FROM turn_journal" in text:
        return "journal"
    if "FROM board_operations" in text:
        return "operations"
    return "other"


class _Counter:
    def __init__(self) -> None:
        self.calls = 0
        self.rows = 0
        self.chars = 0
        self.sql: list[str] = []
        self.by_kind: dict[str, int] = {}

    def kinds(self, *names: str) -> int:
        return sum(self.by_kind.get(name, 0) for name in names)


class _CountingCursor:
    def __init__(self, cursor: sqlite3.Cursor, counter: _Counter, kind: str) -> None:
        self._cursor = cursor
        self._counter = counter
        self._kind = kind

    def fetchall(self):
        rows = self._cursor.fetchall()
        self._counter.rows += len(rows)
        self._counter.by_kind[self._kind] = (
            self._counter.by_kind.get(self._kind, 0) + len(rows)
        )
        for row in rows:
            for value in tuple(row):
                if isinstance(value, str):
                    self._counter.chars += len(value)
        return rows

    def fetchone(self):
        return self._cursor.fetchone()

    def __getattr__(self, name):  # pragma: no cover - 透传
        return getattr(self._cursor, name)

    def __iter__(self):
        return iter(self.fetchall())


class _CountingConnection:
    def __init__(self, conn: sqlite3.Connection, counter: _Counter) -> None:
        self._conn = conn
        self._counter = counter

    def execute(self, sql, parameters=()):  # noqa: ANN001
        self._counter.calls += 1
        self._counter.sql.append(str(sql))
        return _CountingCursor(
            self._conn.execute(sql, parameters), self._counter, _sql_kind(str(sql))
        )

    def __getattr__(self, name):  # pragma: no cover - 透传
        return getattr(self._conn, name)


# ---------------------------------------------------------------------------
# 数据装置：5 条本页记录 + N 条无关历史
# ---------------------------------------------------------------------------


def _stamp(offset: int) -> str:
    base = datetime(2026, 11, 1, tzinfo=timezone.utc)
    return (base + timedelta(seconds=offset)).isoformat()


def _insert_message(
    conn,
    *,
    message_id: str,
    fragment_id: str,
    created_at: str,
    turn_id: str,
    raw: dict,
    content: str = "【互动意图续作】程序生成的续作",
    content_type: str = records.CONTENT_TYPE,
) -> None:
    conn.execute(
        "INSERT INTO messages (id, fragment_id, role, content, content_type, model,"
        " raw, created_at, storage_tier, turn_id)"
        " VALUES (?, ?, 'user', ?, ?, NULL, ?, ?, 'hot', ?)",
        (
            message_id,
            fragment_id,
            content,
            content_type,
            json.dumps(raw, ensure_ascii=False),
            created_at,
            turn_id,
        ),
    )


def _record_raw(
    *,
    topic_id: str,
    submission_id: str,
    intent_id: str,
    turn_id: str,
    attempt: int,
    source: str,
    record_key: str | None,
    version: int | None,
    title: str | None,
    retry_attempt: int | None = None,
    retry_limit: int | None = None,
) -> dict:
    versions = {intent_id: version} if version is not None else {}
    meta: dict = {
        "board_id": BOARD,
        "submission_id": submission_id,
        "topic_id": topic_id,
        "intent_ids": [intent_id],
        "source": source,
        "turn_id": turn_id,
        "attempt": attempt,
        "authorization_versions": versions,
    }
    if record_key is not None:
        meta["record_key"] = record_key
    if title is not None:
        meta["intent_titles"] = [{"id": intent_id, "title": title}]
    if retry_attempt is not None:
        meta["retry_attempt"] = retry_attempt
    if retry_limit is not None:
        meta["retry_limit"] = retry_limit
    return {records.RAW_KEY: meta}


def _bind(conn, submission_id: str, turn_id: str, stamp: str) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO board_submission_turns"
        " (submission_id, turn_id, resume_state, created_at) VALUES (?, ?, '{}', ?)",
        (submission_id, turn_id, stamp),
    )


def _journal(conn, turn_id: str, status: str, reason: str = "") -> None:
    conn.execute(
        "INSERT OR REPLACE INTO turn_journal"
        " (turn_id, message, topic_id, notify, status, created_at, updated_at, reason)"
        " VALUES (?, '', NULL, 0, ?, ?, ?, ?)",
        (turn_id, status, _stamp(0), _stamp(0), reason),
    )


def _claim(conn, intent_id: str, submission_id: str, turn_id: str, status: str) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO board_intent_turns"
        " (intent_id, board_id, submission_id, turn_id, attempt, source, status,"
        "  reason, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, 1, 'confirm', ?, '', ?, ?)",
        (intent_id, BOARD, submission_id, turn_id, status, _stamp(0), _stamp(0)),
    )


def _build_scenario(conn: sqlite3.Connection, tmp_path, history_count: int) -> dict:
    ctx = AppContext(Settings(data_dir=tmp_path), conn, EventBus())
    topic = ctx.topics.nodes.create_topic("P2C 执行记录").id
    fragment = ctx.fragments.get_or_create_open(topic).id
    other_topic = ctx.topics.nodes.create_topic("P2C 另一话题").id
    other_fragment = ctx.fragments.get_or_create_open(other_topic).id

    make_board(conn, board_id=BOARD)
    intents: dict[str, str] = {}
    submissions: dict[str, str] = {}
    for name in RECORD_NAMES:
        submission_id = f"sub_p2c_{name}"
        add_submission(conn, board_id=BOARD, submission_id=submission_id)
        proposed = intent_service.propose_intents(
            conn,
            board_id=BOARD,
            submission_id=submission_id,
            intents=[
                intent_spec(
                    f"r_{name.lower()}",
                    title=f"{name} 初始标题",
                    scope=intent_scope(allowed_actions=["create_card"]),
                )
            ],
        )
        assert proposed.get("ok") is True, proposed
        intent_id = str(proposed["intents"][0]["intent_id"])
        confirmed = intent_service.confirm_intents(
            conn, board_id=BOARD, intent_ids=[intent_id]
        )
        assert confirmed.get("ok") is True, confirmed
        intents[name] = intent_id
        submissions[name] = submission_id

    # 无关历史：N 条执行消息，各自的提交 / record_key / 轮次都与本页无关。
    history_rows = []
    for index in range(history_count):
        turn_id = f"turn_hist_{history_count}_{index}"
        meta = {
            "board_id": BOARD,
            "submission_id": f"hist_sub_{index}",
            "topic_id": topic,
            "intent_ids": [],
            "source": "confirm",
            "turn_id": turn_id,
            "attempt": 1,
            "record_key": f"ie:hist_sub_{index}:",
            "authorization_versions": {},
        }
        history_rows.append(
            (
                f"m_hist_{history_count}_{index}",
                fragment,
                "历史执行消息",
                records.CONTENT_TYPE,
                json.dumps({records.RAW_KEY: meta}, ensure_ascii=False),
                _stamp(index),
                turn_id,
            )
        )
    # connect() 是 autocommit（isolation_level=None）：裸 executemany 会把 1 万行拆成
    # 1 万次 WAL 提交/fsync，在 Windows CI 上单是造数据就要 200s+（Linux 仅数秒）。
    # 这批行属于同一个测试夹具，包进一个事务不改变数据、规模或任何断言，只把提交
    # 次数降为 1。decorate_messages 的计时/峰值/等价性断言都在事务提交之后测量。
    with transaction(conn):
        conn.executemany(
            "INSERT INTO messages (id, fragment_id, role, content, content_type, model,"
            " raw, created_at, storage_tier, turn_id)"
            " VALUES (?, ?, 'user', ?, ?, NULL, ?, ?, 'hot', ?)",
            history_rows,
        )

    keys = {
        "A": records.build_record_key(submissions["A"], [intents["A"]]),
        "B": records.build_record_key(
            submissions["B"], [intents["B"]], {intents["B"]: 1}
        ),
        "C": records.build_record_key(
            submissions["C"], [intents["C"]], {intents["C"]: 1}
        ),
        "D": records.build_record_key(
            submissions["D"], [intents["D"]], {intents["D"]: 1}
        ),
        "E1": records.build_record_key(
            submissions["E"], [intents["E"]], {intents["E"]: 1}
        ),
        "E2": records.build_record_key(
            submissions["E"], [intents["E"]], {intents["E"]: 2}
        ),
    }

    turns = {
        "A1": "turn_p2c_A1",
        "B1": "turn_p2c_B1",
        "B2": "turn_p2c_B2",
        "C1": "turn_p2c_C1",
        "C2": "turn_p2c_C2",
        "D1": "turn_p2c_D1",
        "D2": "turn_p2c_D2",
        "D3": "turn_p2c_D3",
        "E1": "turn_p2c_E1",
        "E2": "turn_p2c_E2",
        "E3": "turn_p2c_E3",
    }
    for name, turn_id in turns.items():
        record = name[0]
        _bind(conn, submissions[record], turn_id, _stamp(0))

    message_ids: dict[str, str] = {}

    # 更早的尝试：先落（B1 落在另一个话题，模拟工具换话题把整轮搬走）。
    older = [
        ("B1", other_fragment, other_topic, "B", 1, "confirm", 1, None),
        ("C1", fragment, topic, "C", 1, "confirm", 1, None),
        ("D1", fragment, topic, "D", 1, "confirm", 1, None),
        ("D2", fragment, topic, "D", 2, "retry", 1, 1),
        ("E1", fragment, topic, "E", 1, "confirm", 1, None),
        ("E2", fragment, topic, "E", 2, "retry", 1, 2),
    ]
    for offset, (name, frag, topic_id, record, attempt, source, version, retry) in enumerate(
        older, start=1
    ):
        message_id = f"m_p2c_{name}"
        message_ids[name] = message_id
        _insert_message(
            conn,
            message_id=message_id,
            fragment_id=frag,
            created_at=_stamp(history_count + offset),
            turn_id=turns[name],
            raw=_record_raw(
                topic_id=topic_id,
                submission_id=submissions[record],
                intent_id=intents[record],
                turn_id=turns[name],
                attempt=attempt,
                source=source,
                record_key=keys["E1"] if record == "E" else keys[record],
                version=version,
                title=f"{record} 确认时标题",
                retry_attempt=retry,
                retry_limit=3 if retry is not None else None,
            ),
        )

    # 本页的 5 条（各记录的最新一次尝试，按 created_at 升序即页面顺序）。
    page_spec = [
        ("A1", "A", 1, "confirm", None, None),
        ("B2", "B", 2, "retry", 1, 1),
        ("C2", "C", 2, "manual_retry", 1, 1),
        ("D3", "D", 3, "manual_retry", 1, 2),
        ("E3", "E", 3, "confirm", 2, None),
    ]
    for offset, (name, record, attempt, source, version, retry) in enumerate(
        page_spec, start=10
    ):
        message_id = f"m_p2c_{name}"
        message_ids[name] = message_id
        _insert_message(
            conn,
            message_id=message_id,
            fragment_id=fragment,
            created_at=_stamp(history_count + offset),
            turn_id=turns[name],
            raw=_record_raw(
                topic_id=topic,
                submission_id=submissions[record],
                intent_id=intents[record],
                turn_id=turns[name],
                attempt=attempt,
                source=source,
                record_key=keys[record] if record != "E" else keys["E2"],
                version=version,
                # A 是升级前写的旧记录：没有名称快照（标题退回当前 board_intents.title）。
                title=None if record == "A" else f"{record} 确认时标题",
                retry_attempt=retry,
                retry_limit=3 if retry is not None else None,
            ),
        )

    # 真实台账：意图状态 / 认领 / 各轮结束状态。
    statuses = {
        "A": "approved",
        "B": "completed",
        "C": "completed",
        "D": "completed",
        "E": "completed",
    }
    for name, status in statuses.items():
        conn.execute(
            "UPDATE board_intents SET status = ?, applied = '{}' WHERE id = ?",
            (status, intents[name]),
        )
    for name, turn_key in (
        ("B", "B2"),
        ("C", "C2"),
        ("D", "D3"),
        ("E", "E3"),
    ):
        _claim(conn, intents[name], submissions[name], turns[turn_key], "done")
    _claim(conn, intents["A"], submissions["A"], turns["A1"], "claiming")
    _journal(conn, turns["A1"], "queued")
    _journal(conn, turns["B1"], "failed", "turn_failed")
    _journal(conn, turns["B2"], "completed")
    _journal(conn, turns["C1"], "failed", "turn_failed")
    _journal(conn, turns["C2"], "completed")
    _journal(conn, turns["D1"], "failed", "turn_failed")
    _journal(conn, turns["D2"], "cancelled", "user_stopped")
    _journal(conn, turns["D3"], "completed")
    _journal(conn, turns["E1"], "failed", "turn_failed")
    _journal(conn, turns["E2"], "cancelled", "user_stopped")
    _journal(conn, turns["E3"], "completed")

    # E 的授权版本：数据库里也更新成 v2（raw 里两个版本各自独立）。
    conn.execute(
        "UPDATE board_intents SET authorization = ?, title = ? WHERE id = ?",
        (
            json.dumps({"version": 2, "scope": {}, "confirmed_by": "user"}),
            "E 改名后",
            intents["E"],
        ),
    )
    for name in ("B", "C", "D"):
        conn.execute(
            "UPDATE board_intents SET title = ? WHERE id = ?",
            (f"{name} 改名后", intents[name]),
        )
    conn.execute(
        "UPDATE board_intents SET title = ? WHERE id = ?",
        ("A 改名后（无快照）", intents["A"]),
    )
    conn.commit()

    page = ctx.session_messages_page(topic, limit=5)["messages"]
    assert [item["id"] for item in page] == [
        message_ids["A1"],
        message_ids["B2"],
        message_ids["C2"],
        message_ids["D3"],
        message_ids["E3"],
    ], [item["id"] for item in page]

    all_ids = list(message_ids.values())
    placeholders = ",".join("?" for _ in all_ids)
    all_messages = [
        dict(row)
        for row in conn.execute(
            "SELECT id, role, content, content_type, created_at, raw, turn_id"
            f" FROM messages WHERE id IN ({placeholders}) ORDER BY created_at, id",
            all_ids,
        ).fetchall()
    ]
    return {
        "ctx": ctx,
        "topic": topic,
        "other_topic": other_topic,
        "page": page,
        "all_messages": all_messages,
        "keys": keys,
        "turns": turns,
        "message_ids": message_ids,
        "intents": intents,
        "submissions": submissions,
    }


# ---------------------------------------------------------------------------
# 度量
# ---------------------------------------------------------------------------


def _decorate_once(conn, scenario, impl: str):
    counter = _Counter()
    wrapped = _CountingConnection(conn, counter)
    if impl == "legacy":
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(records._RecordContext, "_load_groups", _legacy_load_groups)
            out = records.decorate_messages(
                wrapped, scenario["page"], topic_id=scenario["topic"]
            )
    else:
        out = records.decorate_messages(
            wrapped, scenario["page"], topic_id=scenario["topic"]
        )
    return out, counter


def _timed(fn, repeats: int = 3) -> tuple[object, float, float, float]:
    fn()  # 预热（页缓存 / 导入）
    samples: list[float] = []
    result = None
    for _ in range(repeats):
        start = time.perf_counter()
        result = fn()
        samples.append(time.perf_counter() - start)
    return result, statistics.median(samples), min(samples), max(samples)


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


def _load_groups_ms(conn, scenario, impl: str, page=None) -> float:
    """只测 _load_groups 本身（不含 __init__ 里的板面 / 台账查询）。"""
    target = list(page if page is not None else scenario["page"])
    metas = [records._metadata_of(message) for message in target]
    with pytest.MonkeyPatch.context() as patch:
        if impl == "legacy":
            patch.setattr(records._RecordContext, "_load_groups", _legacy_load_groups)
        context = records._RecordContext(
            _CountingConnection(conn, _Counter()),
            target,
            metas,
            topic_id=scenario["topic"],
        )
        return _timed(lambda: context._load_groups(target, metas))[1]


def _record_context(conn, scenario):
    counter = _Counter()
    return (
        records._RecordContext(
            _CountingConnection(conn, counter),
            scenario["page"],
            [records._metadata_of(message) for message in scenario["page"]],
            topic_id=scenario["topic"],
        ),
        counter,
    )


# ---------------------------------------------------------------------------
# 矩阵：100 / 1,000 / 5,000 / 10,000 条无关历史，当前页只涉及 5 条记录
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("history_count", [100, 1000, 5000, 10000])
def test_page_reads_are_scoped_and_output_is_identical(
    db_conn, settings, tmp_path, history_count
):
    scenario = _build_scenario(db_conn, tmp_path, history_count)

    legacy_out, legacy_counter = _decorate_once(db_conn, scenario, "legacy")
    new_out, new_counter = _decorate_once(db_conn, scenario, "new")

    # 1) 输出逐条一致（含 attempts 顺序 / 状态 / 标题快照 / diagnostics）。
    assert new_out == legacy_out

    # 2) 读取范围与无关历史量脱钩：返回行数有常数上界，且远小于旧实现。
    assert new_counter.rows <= 80, new_counter.rows
    assert legacy_counter.rows >= history_count, (legacy_counter.rows, history_count)
    if history_count >= 1000:
        assert new_counter.rows * 10 < legacy_counter.rows
        assert new_counter.chars * 4 < legacy_counter.chars

    # 3) 取证：正常数据没有走兼容补读。
    context, _ = _record_context(db_conn, scenario)
    assert context.backfill_used is False

    legacy_median = _timed(lambda: _decorate_once(db_conn, scenario, "legacy"))[1]
    new_median = _timed(lambda: _decorate_once(db_conn, scenario, "new"))[1]
    legacy_load = _load_groups_ms(db_conn, scenario, "legacy")
    new_load = _load_groups_ms(db_conn, scenario, "new")
    legacy_peak = _peak(lambda: _decorate_once(db_conn, scenario, "legacy"))
    new_peak = _peak(lambda: _decorate_once(db_conn, scenario, "new"))

    print(
        f"\nP2C-RECORDS n={history_count} "
        f"new_ms={new_median * 1000:.2f} legacy_ms={legacy_median * 1000:.2f} "
        f"new_load_ms={new_load * 1000:.2f} legacy_load_ms={legacy_load * 1000:.2f} "
        f"new_rows={new_counter.rows} legacy_rows={legacy_counter.rows} "
        f"new_msg={new_counter.kinds('messages')} "
        f"legacy_msg={legacy_counter.kinds('messages')} "
        f"new_sub_turns={new_counter.kinds('submission_turns')} "
        f"legacy_sub_turns={legacy_counter.kinds('submission_turns')} "
        f"new_ledger={new_counter.kinds('intents', 'claims', 'retries', 'executions')} "
        f"legacy_ledger="
        f"{legacy_counter.kinds('intents', 'claims', 'retries', 'executions')} "
        f"new_chars={new_counter.chars} legacy_chars={legacy_counter.chars} "
        f"new_calls={new_counter.calls} legacy_calls={legacy_counter.calls} "
        f"new_peak={new_peak / 1024:.0f}KiB legacy_peak={legacy_peak / 1024:.0f}KiB"
    )


# ---------------------------------------------------------------------------
# 完整语义：head / attempts / 版本 / 跨话题 / 快照 / 旧 key
# ---------------------------------------------------------------------------


def test_full_record_semantics_are_preserved(db_conn, settings, tmp_path):
    scenario = _build_scenario(db_conn, tmp_path, 500)
    out = records.decorate_messages(
        db_conn, scenario["page"], topic_id=scenario["topic"]
    )
    by_id = {message["id"]: message for message in out}
    views = {
        name: by_id[scenario["message_ids"][name]]["intent_execution"]
        for name in ("A1", "B2", "C2", "D3", "E3")
    }

    # record_head = 本页这一条（每个记录在本页只有一条）。
    assert all(view["record_head"] is True for view in views.values())
    assert len({view["record_key"] for view in views.values()}) == 5

    # A：升级前旧 key 原样保留；没有快照 → 当前名称；一次尝试。
    assert views["A1"]["record_key"] == scenario["keys"]["A"]
    assert views["A1"]["record_key"] == (
        "ie:" + scenario["submissions"]["A"] + ":" + scenario["intents"]["A"]
    )
    assert views["A1"]["title"] == "A 改名后（无快照）"
    assert [item["attempt"] for item in views["A1"]["attempts"]] == [1]
    assert views["A1"]["status"] == "queued"

    # B：自动重试 → 同一记录两条尝试；更早一条在另一个话题（跨话题移动）。
    assert views["B2"]["record_key"] == scenario["keys"]["B"]
    assert [item["attempt"] for item in views["B2"]["attempts"]] == [1, 2]
    assert [item["status"] for item in views["B2"]["attempts"]] == [
        "failed",
        "completed",
    ]
    assert views["B2"]["attempts"][0]["turn_id"] == scenario["turns"]["B1"]
    assert views["B2"]["attempts"][0]["started_at"] < views["B2"]["attempts"][1][
        "started_at"
    ]
    assert views["B2"]["status"] == "completed"
    # 历史标题快照优先（之后改名不污染历史记录）。
    assert views["B2"]["title"] == "B 确认时标题"
    assert views["B2"]["intents"][0]["title"] == "B 确认时标题"

    # C：手动重试 → 同一记录两次尝试，来源归一成 retry。
    assert [item["attempt"] for item in views["C2"]["attempts"]] == [1, 2]
    assert [item["source"] for item in views["C2"]["attempts"]] == [
        "confirm",
        "retry",
    ]

    # D：失败 / 失败 / 成功，三条完整时间线，失败原因保留。
    assert [item["attempt"] for item in views["D3"]["attempts"]] == [1, 2, 3]
    assert [item["status"] for item in views["D3"]["attempts"]] == [
        "failed",
        "failed",
        "completed",
    ]
    assert views["D3"]["attempts"][0]["reason"] == "本轮执行失败"
    assert views["D3"]["attempts"][1]["reason"] == "你停止了这次执行"
    assert views["D3"]["intents"][0]["attempts"] == 3

    # E：页内是重新确认后的 v2；不得与 v1 混合。
    assert views["E3"]["record_key"] == scenario["keys"]["E2"]
    assert views["E3"]["authorization_versions"] == {scenario["intents"]["E"]: 2}
    assert [item["attempt"] for item in views["E3"]["attempts"]] == [3]
    assert views["E3"]["title"] == "E 确认时标题"
    assert views["E3"]["intents"][0]["attempts"] == 1

    # 把 E 的 v1 也带进同一页：两条记录各自完整、互不混合。
    all_out = records.decorate_messages(
        db_conn, scenario["all_messages"], topic_id=scenario["topic"]
    )
    all_by_id = {message["id"]: message for message in all_out}
    e1 = all_by_id[scenario["message_ids"]["E1"]]["intent_execution"]
    assert e1["record_key"] == scenario["keys"]["E1"]
    assert e1["authorization_versions"] == {scenario["intents"]["E"]: 1}
    assert [item["attempt"] for item in e1["attempts"]] == [1, 2]
    assert [item["turn_id"] for item in e1["attempts"]] == [
        scenario["turns"]["E1"],
        scenario["turns"]["E2"],
    ]
    assert e1["title"] == "E 确认时标题"
    assert e1["record_key"] != views["E3"]["record_key"]

    # 页内最早一条是 head（构造一页同时包含 B1 与 B2 的场景）。
    b_pair = [message for message in scenario["all_messages"]]
    b_page = [message for message in b_pair if message["id"] in {
        scenario["message_ids"]["B1"], scenario["message_ids"]["B2"]
    }]
    b_out = records.decorate_messages(db_conn, b_page, topic_id=scenario["topic"])
    b_views = [message["intent_execution"] for message in b_out]
    assert [view["record_head"] for view in b_views] == [True, False]


# ---------------------------------------------------------------------------
# 兼容：缺 record_key 可推导 / 没有话题时按提交绑定读取
# ---------------------------------------------------------------------------


def test_missing_record_key_is_derived_and_history_is_complete(db_conn, settings, tmp_path):
    scenario = _build_scenario(db_conn, tmp_path, 200)
    target_id = scenario["message_ids"]["D3"]

    # 把这一条（DB 与页内）的 record_key 去掉：从 submission + 意图 + 授权版本推导。
    row = db_conn.execute(
        "SELECT raw FROM messages WHERE id = ?", (target_id,)
    ).fetchone()
    facts = json.loads(row["raw"])[records.RAW_KEY]
    facts.pop("record_key", None)
    raw_text = json.dumps({records.RAW_KEY: facts}, ensure_ascii=False)
    db_conn.execute("UPDATE messages SET raw = ? WHERE id = ?", (raw_text, target_id))
    db_conn.commit()

    page = [dict(message) for message in scenario["page"]]
    for message in page:
        if message["id"] == target_id:
            message["raw"] = raw_text

    out = records.decorate_messages(db_conn, page, topic_id=scenario["topic"])
    by_id = {message["id"]: message for message in out}
    view = by_id[target_id]["intent_execution"]
    assert view["record_key"] == scenario["keys"]["D"]
    assert [item["attempt"] for item in view["attempts"]] == [1, 2, 3]
    assert view["status"] == "completed"

    # 与优化前实现逐条一致（旧实现同样按可推导 key 归组）。
    _legacy_out, legacy_counter = _decorate_once_strict(
        db_conn, page, scenario, "legacy"
    )
    _new_out, new_counter = _decorate_once_strict(db_conn, page, scenario, "new")
    assert _new_out == _legacy_out
    assert new_counter.rows <= 80
    assert legacy_counter.rows >= 200


def test_page_without_topic_reads_bound_history(db_conn, settings, tmp_path):
    scenario = _build_scenario(db_conn, tmp_path, 500)
    legacy_out, _ = _decorate_once_strict(
        db_conn, scenario["page"], scenario, "legacy", topic_id=None
    )
    new_out, _ = _decorate_once_strict(
        db_conn, scenario["page"], scenario, "new", topic_id=None
    )
    assert new_out == legacy_out
    by_id = {message["id"]: message for message in new_out}
    # 没有话题可用时，跨话题的历史仍由 board_submission_turns 找回。
    b_view = by_id[scenario["message_ids"]["B2"]]["intent_execution"]
    assert [item["attempt"] for item in b_view["attempts"]] == [1, 2]
    assert b_view["attempts"][0]["turn_id"] == scenario["turns"]["B1"]


# ---------------------------------------------------------------------------
# 兼容补读：提交绑定不完整时仍拿到完整历史（且只回传本页记录）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("history_count", [100, 5000])
def test_incomplete_binding_backfills_only_page_records(
    db_conn, settings, tmp_path, history_count
):
    scenario = _build_scenario(db_conn, tmp_path, history_count)
    # 模拟旧数据 / 绑定丢失：C 的第一次轮次没有登记，只留下最新一次。
    db_conn.execute(
        "DELETE FROM board_submission_turns WHERE submission_id = ? AND turn_id = ?",
        (scenario["submissions"]["C"], scenario["turns"]["C1"]),
    )
    db_conn.commit()

    page = [
        message
        for message in scenario["page"]
        if message["id"] == scenario["message_ids"]["C2"]
    ]
    assert len(page) == 1

    legacy_out, legacy_counter = _decorate_once_strict(db_conn, page, scenario, "legacy")
    new_out, new_counter = _decorate_once_strict(db_conn, page, scenario, "new")
    assert new_out == legacy_out

    counter = _Counter()
    context = records._RecordContext(
        _CountingConnection(db_conn, counter),
        page,
        [records._metadata_of(message) for message in page],
        topic_id=scenario["topic"],
    )
    assert context.backfill_used is True
    # 补读按 raw 精确匹配（JSON1），不是 LIKE，也不是把全话题消息读回 Python。
    assert any("json_extract" in sql for sql in counter.sql)

    # 历史完整：attempt 1 被补回来。
    view = new_out[0]["intent_execution"]
    assert [item["attempt"] for item in view["attempts"]] == [1, 2]
    assert [item["turn_id"] for item in view["attempts"]] == [
        scenario["turns"]["C1"],
        scenario["turns"]["C2"],
    ]

    # 传到 Python 的行数仍然只与本页记录有关（话题里还有 N 条无关历史）。
    assert new_counter.rows <= 25, new_counter.rows
    assert new_counter.chars < 30_000, new_counter.chars
    assert legacy_counter.rows >= history_count + 1

    legacy_median = _timed(
        lambda: _decorate_once_strict(db_conn, page, scenario, "legacy")
    )[1]
    new_median = _timed(
        lambda: _decorate_once_strict(db_conn, page, scenario, "new")
    )[1]
    legacy_load = _load_groups_ms(db_conn, scenario, "legacy", page)
    new_load = _load_groups_ms(db_conn, scenario, "new", page)
    print(
        f"\nP2C-RECORDS-FALLBACK n={history_count} "
        f"new_ms={new_median * 1000:.2f} legacy_ms={legacy_median * 1000:.2f} "
        f"new_load_ms={new_load * 1000:.2f} legacy_load_ms={legacy_load * 1000:.2f} "
        f"new_rows={new_counter.rows} legacy_rows={legacy_counter.rows} "
        f"new_msg={new_counter.kinds('messages')} "
        f"legacy_msg={legacy_counter.kinds('messages')} "
        f"new_chars={new_counter.chars} legacy_chars={legacy_counter.chars} "
        f"new_calls={new_counter.calls} legacy_calls={legacy_counter.calls}"
    )


def _decorate_once_strict(
    conn, page, scenario, impl: str, *, topic_id: str | None = "__scenario__"
):
    counter = _Counter()
    wrapped = _CountingConnection(conn, counter)
    topic = scenario["topic"] if topic_id == "__scenario__" else topic_id
    if impl == "legacy":
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(records._RecordContext, "_load_groups", _legacy_load_groups)
            out = records.decorate_messages(wrapped, page, topic_id=topic)
    else:
        out = records.decorate_messages(wrapped, page, topic_id=topic)
    return out, counter


# ---------------------------------------------------------------------------
# R1（收尾 P1）：缺一条 board_submission_turns 关联时，历史页仍必须是完整时间线
# ---------------------------------------------------------------------------


#: 已确认缺陷：D 组有 D1（失败）/ D2（取消）/ D3（成功）三条真实执行消息；删除其中
#: 一条「提交—轮次」关联后，从不同页面（D1 / D2 / D3）进入历史都必须看到完整三条。
#: 根因：旧完整性判断只看本页条目的最大 attempt，而 max_attempt 只来自本页
#: （D1 页面只暴露 attempt=1），于是误判完整而跳过补读。
@pytest.mark.parametrize(
    "missing_turn,page_turn",
    [
        ("D2", "D1"),
        ("D2", "D3"),
        ("D3", "D1"),
        ("D3", "D2"),
        ("D1", "D3"),
        (None, "D1"),
    ],
)
def test_incomplete_binding_from_any_page_shows_complete_history(
    db_conn, settings, tmp_path, missing_turn, page_turn
):
    scenario = _build_scenario(db_conn, tmp_path, 30)
    if missing_turn is not None:
        db_conn.execute(
            "DELETE FROM board_submission_turns WHERE submission_id = ? AND turn_id = ?",
            (scenario["submissions"]["D"], scenario["turns"][missing_turn]),
        )
        db_conn.commit()
    target_id = scenario["message_ids"][page_turn]
    page = [message for message in scenario["all_messages"] if message["id"] == target_id]
    assert len(page) == 1

    out = records.decorate_messages(db_conn, page, topic_id=scenario["topic"])
    view = out[0]["intent_execution"]
    assert [item["turn_id"] for item in view["attempts"]] == [
        scenario["turns"]["D1"],
        scenario["turns"]["D2"],
        scenario["turns"]["D3"],
    ], view["attempts"]
    assert [item["attempt"] for item in view["attempts"]] == [1, 2, 3]
    assert [item["status"] for item in view["attempts"]] == [
        "failed",
        "failed",
        "completed",
    ]
    assert [item["source"] for item in view["attempts"]] == [
        "confirm",
        "retry",
        "retry",
    ]
    assert view["status"] == "completed"
    assert view["verified"] is True
    assert view["intents"][0]["attempts"] == 3
    assert view["record_head"] is True

    # 与优化前实现（= B 基线的实现：按话题读取完整历史）逐条一致。
    legacy_out, _legacy_counter = _decorate_once_strict(
        db_conn, page, scenario, "legacy"
    )
    assert out == legacy_out


# ---------------------------------------------------------------------------
# 没有执行记录 → 一条历史查询都不发
# ---------------------------------------------------------------------------


def test_page_without_execution_records_runs_no_history_query(db_conn):
    page = [
        {
            "id": "m_plain_1",
            "role": "user",
            "content": "普通用户消息",
            "content_type": "text",
            "raw": "{}",
            "created_at": _stamp(0),
            "turn_id": "",
        },
        {
            "id": "m_plain_2",
            "role": "assistant",
            "content": "普通回答",
            "content_type": "text",
            "raw": "{}",
            "created_at": _stamp(1),
            "turn_id": "",
        },
    ]
    counter = _Counter()
    out = records.decorate_messages(
        _CountingConnection(db_conn, counter), page, topic_id="topic_absent"
    )
    assert out == page
    assert counter.calls == 0

    # content_type 是执行记录、但 raw 无效 → 没有可核对身份，同样不发历史查询。
    broken = [
        {
            "id": "m_broken",
            "role": "user",
            "content": "损坏的执行记录",
            "content_type": records.CONTENT_TYPE,
            "raw": "not-json",
            "created_at": _stamp(0),
            "turn_id": "",
        }
    ]
    counter = _Counter()
    out = records.decorate_messages(
        _CountingConnection(db_conn, counter), broken, topic_id="topic_absent"
    )
    assert counter.calls == 0
    assert out[0]["intent_execution"]["status"] == "unknown"
    assert out[0]["intent_execution"]["verified"] is False


# ---------------------------------------------------------------------------
# 降级：任何读取失败都不能吞掉消息
# ---------------------------------------------------------------------------


class _BrokenConnection:
    def execute(self, *_args, **_kwargs):  # noqa: ANN002, ANN003
        raise sqlite3.Error("database is locked")


def test_decorate_degrades_when_reads_fail(db_conn, settings, tmp_path):
    scenario = _build_scenario(db_conn, tmp_path, 50)

    out = records.decorate_messages(
        _BrokenConnection(), scenario["page"], topic_id=scenario["topic"]
    )
    assert [message["id"] for message in out] == [
        message["id"] for message in scenario["page"]
    ]
    for message in out:
        record = message["intent_execution"]
        assert record["status"] == "unknown"
        assert record["verified"] is False
        assert record["record_key"] == records._key_for(
            records._metadata_of(message), message["id"]
        )


def test_decorate_degrades_when_context_construction_raises(
    db_conn, settings, tmp_path, monkeypatch
):
    scenario = _build_scenario(db_conn, tmp_path, 50)

    class _Boom:
        def __init__(self, *_args, **_kwargs):  # noqa: ANN002, ANN003
            raise RuntimeError("context boom")

    monkeypatch.setattr(records, "_RecordContext", _Boom)
    out = records.decorate_messages(
        db_conn, scenario["page"], topic_id=scenario["topic"]
    )
    expected = {message["id"]: message for message in scenario["page"]}
    assert [message["id"] for message in out] == list(expected)
    for message in out:
        assert message["intent_execution"]["status"] == "unknown"
        assert message["intent_execution"]["verified"] is False
        # 消息本身（正文 / 元数据）一个字都不动。
        assert message["content"] == expected[message["id"]]["content"]
        assert message["raw"] == expected[message["id"]]["raw"]


def test_single_view_failure_degrades_only_that_message(
    db_conn, settings, tmp_path, monkeypatch
):
    scenario = _build_scenario(db_conn, tmp_path, 50)
    original = records._RecordContext.view

    def _flaky(self, message, meta):  # noqa: ANN001
        if str(message.get("id") or "") == scenario["message_ids"]["C2"]:
            raise RuntimeError("view boom")
        return original(self, message, meta)

    monkeypatch.setattr(records._RecordContext, "view", _flaky)
    out = records.decorate_messages(
        db_conn, scenario["page"], topic_id=scenario["topic"]
    )
    by_id = {message["id"]: message for message in out}
    broken = by_id[scenario["message_ids"]["C2"]]["intent_execution"]
    healthy = by_id[scenario["message_ids"]["D3"]]["intent_execution"]
    assert broken["status"] == "unknown" and broken["verified"] is False
    assert healthy["verified"] is True and healthy["status"] == "completed"
    assert len(out) == len(scenario["page"])


# ---------------------------------------------------------------------------
# record_key / 元数据兼容矩阵
# ---------------------------------------------------------------------------


def test_metadata_and_key_compatibility():
    metadata_of = records._metadata_of
    key_for = records._key_for

    # 普通消息（无元数据）原样返回。
    assert metadata_of({"content_type": "text", "raw": "{}"}) is None
    # 执行记录但 raw 损坏 / 为空：仍然是执行记录（空元数据）。
    assert metadata_of({"content_type": records.CONTENT_TYPE, "raw": "not-json"}) == {}
    assert metadata_of({"content_type": records.CONTENT_TYPE, "raw": ""}) == {}

    old_key = {"record_key": "ie:sub1:i1", "submission_id": "sub1", "intent_ids": ["i1"]}
    assert key_for(old_key, "m1") == "ie:sub1:i1"

    new_key = {
        "record_key": "ie:sub1:i1=v2:i1",
        "submission_id": "sub1",
        "intent_ids": ["i1"],
        "authorization_versions": {"i1": 2},
    }
    assert key_for(new_key, "m1") == "ie:sub1:i1=v2:i1"

    # 缺 record_key：按真实 submission / 意图 / 授权版本推导（新格式）。
    derived = {
        "submission_id": "sub1",
        "intent_ids": ["i2", "i1"],
        "authorization_versions": {"i1": 2, "i2": 3},
    }
    assert key_for(derived, "m1") == records.build_record_key(
        "sub1", ["i2", "i1"], {"i1": 2, "i2": 3}
    )
    # 没有版本事实 → 旧格式。
    assert key_for({"submission_id": "sub1", "intent_ids": ["i1"]}, "m1") == "ie:sub1:i1"
    # 缺提交身份 → 只能代表这条消息自己。
    assert key_for({"intent_ids": ["i1"]}, "m7") == "?m7"
    assert key_for({}, "m7") == "?m7"

    # 提交身份缺失时，submission 从新旧 key 前缀推导（兼容补读要用）。
    assert records._submission_of({}, "ie:sub1:i1=v2:i1") == "sub1"
    assert records._submission_of({}, "ie:sub1:i1") == "sub1"
    assert records._submission_of({"submission_id": "direct"}, "ie:other:i1") == "direct"
    assert records._submission_of({}, "?m1") == ""
