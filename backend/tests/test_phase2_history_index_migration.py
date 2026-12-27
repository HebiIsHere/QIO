"""阶段二 B2：迁移 93/94 —— messages(fragment_id, created_at DESC, id DESC) 索引。

背景：历史消息分页从最近往前翻，一页 = 同一话题（若干片段）里按
(created_at DESC, id DESC) 取 limit+1 条候选、再回表读 content/raw。现库只有
idx_messages_fragment(fragment_id) 与 idx_messages_created(created_at)：前者拿到
片段的行之后还要靠临时 B 树重排整段话题消息（排序记录里带正文），后者是全局
created_at 序、收不成「同一话题的若干片段」这一段有序范围。候选集查询因此
既读正文、又要全量排序。

迁移 93 只建 idx_messages_fragment_created_id；94 是新的统一补偿入口（92 的全部
语句 + 新 DDL），并把 REQUIRED_OBJECTS["indexes"] 登记进去 —— 版本已登记但索引
被删的存量库会在启动时被补回。

覆盖：新库 / v92 存量库升级 / 再次启动幂等 / 版本已登记但索引缺失的自愈 /
升级前后业务数据与既有索引逐项对照（含 messages 表 DDL 不被重建）/ 分页结果
与索引无关 / 查询计划 / 建索引成本与额外空间。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from pathlib import Path

import pytest

from agent.api.bus import EventBus
from agent.config import Settings
from agent.credentials.store import MemoryKeyring
from agent.services.app import SESSION_PAGE_DEFAULT_LIMIT, AppContext
from agent.storage.db import connect
from agent.storage.migrate import REQUIRED_OBJECTS, apply_migrations, missing_objects
from agent.storage.schema import COMPENSATION_VERSION, MIGRATIONS, SCHEMA_VERSION

INDEX_NAME = "idx_messages_fragment_created_id"
V92 = 92
INDEX_COLUMNS = ["fragment_id", "created_at", "id"]

# 与 AppContext.session_messages_page 的候选集查询同形（测试里用真实 SQL 的 plan 断言，
# 见 test_page_query_plan_uses_new_index —— 这里的常量只用于自检 SQL 形状）。
PAGE_SQL = (
    "WITH candidates AS MATERIALIZED ("
    "SELECT id, created_at FROM messages "
    "WHERE fragment_id IN (SELECT id FROM fragments WHERE topic_id = ?) "
    "AND (created_at, id) < (?, ?) "
    "ORDER BY created_at DESC, id DESC LIMIT ?"
    ") "
    "SELECT m.id, m.role, m.content, m.content_type, m.created_at, m.raw, m.turn_id "
    "FROM candidates c JOIN messages m ON m.id = c.id "
    "ORDER BY c.created_at DESC, c.id DESC"
)


# ---------------------------------------------------------------------------
# 工具：版本 / 回退到 v92 / 数据摘要 / 查询计划 / AppContext
# ---------------------------------------------------------------------------


def _current_version(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT COALESCE(MAX(version), 0) FROM schema_version").fetchone()
    return int(row[0])


def _index_names(conn: sqlite3.Connection, table: str = "messages") -> set[str]:
    return {str(row["name"]) for row in conn.execute(f"PRAGMA index_list('{table}')")}


def _index_columns(conn: sqlite3.Connection, name: str) -> list[tuple[str, int]]:
    """(列名, desc 标记)；只取 key 列（x[5] != 0）。"""
    return [
        (str(row[2]), int(row[3]))
        for row in conn.execute(f"PRAGMA index_xinfo('{name}')")
        if int(row[5]) != 0
    ]


def _rollback_to_v92(conn: sqlite3.Connection) -> None:
    """把「全量迁移后的库」退回到 v92 形状（= 第二阶段 B 改动之前的存量库）。

    迁移 93/94 只创建一个索引（94 是纯 DDL 补偿入口）；Phase 3C 之后又追加了 95/96
    （answer_segments 分段暂存表 + 两个索引，96 是补偿入口）。退回 v92 形状时同时
    删掉 93 的索引与 95 新建的表（DROP TABLE 一并删掉它的索引），再删版本行；随后
    用真实 apply_migrations 走正式升级路径（含 repair_branch_schema 与按对象复核）。
    """
    conn.execute(f"DROP INDEX IF EXISTS {INDEX_NAME}")
    conn.execute("DROP TABLE IF EXISTS answer_segments")
    conn.execute("DELETE FROM schema_version WHERE version > ?", (V92,))
    assert _current_version(conn) == V92
    assert INDEX_NAME not in _index_names(conn)


def _table_snapshot(conn: sqlite3.Connection) -> dict[str, dict]:
    """每张业务表的行数 + 完整内容摘要（升级前后逐表对照）。"""
    tables = [
        str(row["name"])
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' "
            "AND name NOT LIKE 'sqlite_%' AND name != 'schema_version' ORDER BY name"
        )
    ]
    snapshot: dict[str, dict] = {}
    for table in tables:
        rows = [
            list(row)
            for row in conn.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
        ]
        snapshot[table] = {
            "rows": len(rows),
            "digest": hashlib.sha256(
                json.dumps(rows, ensure_ascii=False, default=str, sort_keys=True).encode("utf-8")
            ).hexdigest(),
        }
    return snapshot


def _schema_sql(conn: sqlite3.Connection) -> dict[str, str]:
    """表 / 索引的建对象语句（用来证明 messages 表没有被重建）。"""
    return {
        str(row["name"]): str(row["sql"])
        for row in conn.execute(
            "SELECT name, sql FROM sqlite_master "
            "WHERE type IN ('table', 'index') AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )
    }


def _plan(conn: sqlite3.Connection, sql: str, params: tuple) -> list[str]:
    return [str(row["detail"]) for row in conn.execute("EXPLAIN QUERY PLAN " + sql, params)]


def _app_ctx(conn: sqlite3.Connection, data_dir: Path) -> AppContext:
    ctx = AppContext(Settings(data_dir=data_dir), conn, EventBus())
    ctx.credentials._kr = MemoryKeyring()
    return ctx


def _seed_business_rows(conn: sqlite3.Connection, *, messages: int = 40) -> dict[str, list[str]]:
    """升级前后必须逐行不变的数据（话题 / 片段 / 消息 / 索引 / 知识 / 设置 / 工具记录）。"""
    conn.execute(
        "INSERT INTO nodes (id, type, name, meta, created_at, updated_at) VALUES "
        "('t1', 'topic', '话题一', '{}', '2026-01-01T00:00:00+00:00', '2026-01-02T00:00:00+00:00'), "
        "('t2', 'topic', '话题二', '{}', '2026-01-01T00:00:00+00:00', '2026-01-03T00:00:00+00:00'), "
        "('e1', 'entity', '实体一', '{}', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')"
    )
    conn.execute(
        "INSERT INTO edges (id, src, dst, type, weight, created_at, updated_at) VALUES "
        "('ed1', 't1', 'e1', 'mention', 1.5, '2026-01-01T00:00:00+00:00', "
        "'2026-01-01T00:00:00+00:00')"
    )
    conn.execute(
        "INSERT INTO fragments (id, topic_id, summary, created_at, closed_at) VALUES "
        "('f1', 't1', '摘要一', '2026-01-02T00:00:00+00:00', '2026-01-02T01:00:00+00:00'), "
        "('f2', 't1', '摘要二', '2026-01-02T02:00:00+00:00', NULL)"
    )
    ids: dict[str, list[str]] = {"t1": [], "t2": []}
    for i in range(messages):
        topic = "t1" if i % 3 else "t2"
        fragment = "f1" if topic == "t1" and i % 2 else "f2"
        created_at = f"2026-01-02T{i // 4:02d}:{i % 4:02d}:00+00:00"
        conn.execute(
            "INSERT INTO messages (id, fragment_id, role, content, content_type, created_at, raw) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (f"m{i:04d}", fragment, "user" if i % 2 == 0 else "assistant",
             f"正文{i}", "text" if i % 4 else "card", created_at,
             '{"card_id": "c-%d"}' % i if i % 4 == 0 else "{}"),
        )
        ids[topic].append(f"m{i:04d}")
    conn.execute(
        "INSERT INTO memory_index (id, fragment_id, topic_id, entity_ids, keywords, title, "
        "token_estimate, created_at) VALUES "
        "('i1', 'f1', 't1', '[\"e1\"]', '[\"甲\"]', '索引一', 12, '2026-01-02T00:00:00+00:00'), "
        "('i2', 'f2', 't1', '[]', '[\"乙\"]', NULL, 8, '2026-01-02T02:00:00+00:00')"
    )
    conn.execute(
        "INSERT INTO knowledge (id, category, state, content, created_at, updated_at) VALUES "
        "('k1', 'general_fact', 'active', '一条知识', '2026-01-01T00:00:00+00:00', "
        "'2026-01-01T00:00:00+00:00')"
    )
    conn.execute(
        "INSERT INTO settings (key, value, updated_at) VALUES ('k', 'v', '2026-01-01T00:00:00+00:00')"
    )
    conn.execute(
        "INSERT INTO tool_records (id, turn_id, topic_id, call_id, seq, tool_name, arguments, "
        "output, status, error, created_at) VALUES "
        "('tr1', 'turn1', 't1', 'call1', 0, 'read_file', '{}', '输出', 'success', '', "
        "'2026-01-02T00:00:00+00:00')"
    )
    return ids


def _new_db(tmp_path: Path, name: str) -> sqlite3.Connection:
    conn = connect(tmp_path / name)
    apply_migrations(conn)
    return conn


def _walk_pages(ctx: AppContext, topic_id: str, *, limit: int) -> list[dict]:
    pages: list[dict] = []
    page = ctx.session_messages_page(topic_id, limit=limit)
    pages.append(page)
    while page["has_more"]:
        page = ctx.session_messages_page(topic_id, limit=limit, before=page["next_before"])
        pages.append(page)
    return pages


# ---------------------------------------------------------------------------
# 1. 新库：直接到最新版本，索引形状正确，既有索引不受影响
# ---------------------------------------------------------------------------


@pytest.mark.real_migrations
def test_fresh_database_creates_messages_page_index(tmp_path: Path):
    conn = _new_db(tmp_path, "fresh.db")
    try:
        assert SCHEMA_VERSION == COMPENSATION_VERSION == _current_version(conn)
        assert apply_migrations(conn) == SCHEMA_VERSION

        assert INDEX_NAME in REQUIRED_OBJECTS["indexes"]
        assert INDEX_NAME in _index_names(conn)
        columns = _index_columns(conn, INDEX_NAME)
        assert [name for name, _ in columns] == INDEX_COLUMNS
        assert [desc for _, desc in columns] == [0, 1, 1], "created_at / id 必须是 DESC"
        row = conn.execute("PRAGMA index_list('messages')").fetchall()
        entry = {str(r["name"]): dict(r) for r in row}[INDEX_NAME]
        assert entry["unique"] == 0 and entry["origin"] == "c" and entry["partial"] == 0

        # 第一阶段与历史索引全部还在（不重建、不吞掉）
        assert {
            "idx_messages_fragment",
            "idx_messages_created",
            "idx_messages_turn",
            "idx_messages_answer_key",
            "idx_messages_late_answer",
            "sqlite_autoindex_messages_1",
        } <= _index_names(conn)

        assert missing_objects(conn) == {"tables": [], "columns": [], "indexes": []}
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 2. 迁移编号与补偿入口的形状（只追加、纯 DDL、去重、覆盖 92）
# ---------------------------------------------------------------------------


def test_migration_93_94_are_appended_and_additive():
    by_version = {int(version): [str(s) for s in stmts] for version, stmts in MIGRATIONS}
    assert list(by_version) == sorted(by_version)
    assert 93 in by_version and 94 in by_version
    assert SCHEMA_VERSION == COMPENSATION_VERSION == max(by_version)

    # 93 只有一条建索引语句
    assert len(by_version[93]) == 1
    assert INDEX_NAME in by_version[93][0]
    assert by_version[93][0].lstrip().upper().startswith("CREATE INDEX")

    def normalized(statements: list[str]) -> list[str]:
        return [" ".join(stmt.split()) for stmt in statements]

    compensation = normalized(by_version[COMPENSATION_VERSION])
    # 去重：补偿入口里没有重复语句
    assert len(compensation) == len(set(compensation)), "补偿入口存在重复语句"
    # 覆盖 92 的全部语句（含第一阶段的 memory_index 索引）+ 93 的新索引
    assert set(normalized(by_version[92])) <= set(compensation)
    assert any(INDEX_NAME in stmt for stmt in compensation)
    assert any("idx_memory_index_fragment" in stmt for stmt in compensation)
    # 纯追加 DDL：CREATE / ALTER，外加历史上唯一一条幂等 seed（knowledge_maintenance_state，
    # 来自迁移 48 的补偿口径）；没有 DROP / DELETE / UPDATE / 非幂等 INSERT。
    seeds = [stmt for stmt in compensation if not stmt.lstrip().upper().startswith(("CREATE", "ALTER"))]
    for stmt in seeds:
        assert stmt.lstrip().upper().startswith("INSERT OR IGNORE"), f"补偿入口出现非幂等语句：{stmt[:60]}"
    assert len(seeds) <= 1, seeds
    assert not any("DROP " in stmt.upper() for stmt in compensation)
    # 不重建 messages 表
    assert not any(
        "MESSAGES" in stmt.upper() and ("DROP" in stmt.upper() or "RENAME" in stmt.upper())
        for stmt in compensation
    )


# ---------------------------------------------------------------------------
# 3. v92 存量库升级：索引补上、数据一行不动、既有表/索引 DDL 不变
# ---------------------------------------------------------------------------


@pytest.mark.real_migrations
def test_upgrade_from_v92_preserves_data_and_adds_index(tmp_path: Path):
    conn = _new_db(tmp_path, "upgrade.db")
    try:
        _rollback_to_v92(conn)
        ids = _seed_business_rows(conn)

        before_snapshot = _table_snapshot(conn)
        before_sql = _schema_sql(conn)
        before_indexes = _index_names(conn)
        before_page = conn.execute(
            "SELECT id FROM messages WHERE fragment_id IN ('f1', 'f2') "
            "ORDER BY created_at DESC, id DESC LIMIT 5"
        ).fetchall()

        # 迁移前：候选集查询只能靠 idx_messages_fragment（按片段取行），
        # 没有能同时给出页序的索引
        plan_before = _plan(conn, PAGE_SQL, ("t1", "9999-01-01T00:00:00+00:00", "zzz", 201))
        assert not any(INDEX_NAME in line for line in plan_before), plan_before
        assert any("USING INDEX idx_messages_fragment" in line for line in plan_before), plan_before
        # Phase 3C：v92 样本里没有 answer_segments 表（95/96 建的对象），如实列为缺失；
        # 缺失清单按 REQUIRED_OBJECTS 登记顺序（idx_messages_fragment_created_id 在前）。
        assert missing_objects(conn) == {
            "tables": ["answer_segments"],
            "columns": [],
            "indexes": [INDEX_NAME, "idx_answer_segments_turn", "idx_answer_segments_answer"],
        }

        started = time.perf_counter()
        assert apply_migrations(conn) == SCHEMA_VERSION
        elapsed_ms = (time.perf_counter() - started) * 1000.0

        assert _current_version(conn) == SCHEMA_VERSION
        assert INDEX_NAME in _index_names(conn)
        assert missing_objects(conn) == {"tables": [], "columns": [], "indexes": []}

        # 数据面：所有既有业务表行数与内容摘要逐一相同；外键无悬挂。
        # Phase 3C（95/96）新增的 answer_segments 是空的暂存表（v92 样本里还不存在）。
        after_snapshot = _table_snapshot(conn)
        assert {
            name: value for name, value in after_snapshot.items() if name != "answer_segments"
        } == before_snapshot
        assert after_snapshot["answer_segments"]["rows"] == 0
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert [
            [row["id"]] for row in conn.execute(
                "SELECT id FROM messages WHERE fragment_id IN ('f1', 'f2') "
                "ORDER BY created_at DESC, id DESC LIMIT 5"
            )
        ] == [[row["id"]] for row in before_page]

        # 既有表 / 索引的 DDL 一字不改；新增的是 93 的目标索引 + Phase 3C（95/96）的
        # answer_segments 表与两个检索索引（纯追加，不重建任何既有对象）。
        p3c_objects = {
            "answer_segments",
            "idx_answer_segments_answer",
            "idx_answer_segments_turn",
        }
        assert _schema_sql(conn).keys() - before_sql.keys() == {INDEX_NAME} | p3c_objects
        for name, sql in before_sql.items():
            assert _schema_sql(conn)[name] == sql, f"{name} 的建对象语句被改动了"
        assert before_indexes <= _index_names(conn)
        # messages 表只多了目标索引；Phase 3C 的两个索引属于新表 answer_segments。
        assert _index_names(conn) - before_indexes == {INDEX_NAME}
        assert {
            "idx_answer_segments_turn",
            "idx_answer_segments_answer",
        } <= _index_names(conn, "answer_segments")

        # 升级后：候选集查询走覆盖索引，不再需要临时 B 树排整段话题消息
        plan_after = _plan(conn, PAGE_SQL, ("t1", "9999-01-01T00:00:00+00:00", "zzz", 201))
        assert any(
            f"USING COVERING INDEX {INDEX_NAME}" in line for line in plan_after
        ), plan_after
        assert not any("SCAN messages" in line for line in plan_after), plan_after

        print(f"v92 -> {SCHEMA_VERSION} upgrade on sample: {elapsed_ms:.3f} ms")
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 4. 再次启动：版本不再前进、数据与索引不变
# ---------------------------------------------------------------------------


@pytest.mark.real_migrations
def test_second_start_is_idempotent(tmp_path: Path):
    conn = _new_db(tmp_path, "restart.db")
    try:
        _seed_business_rows(conn)
        snapshot = _table_snapshot(conn)
        version = _current_version(conn)
        version_count = conn.execute("SELECT COUNT(*) FROM schema_version").fetchone()[0]
        indexes = _index_names(conn)
        schema_sql = _schema_sql(conn)

        assert apply_migrations(conn) == SCHEMA_VERSION
        assert apply_migrations(conn) == SCHEMA_VERSION
        assert _current_version(conn) == version
        assert conn.execute("SELECT COUNT(*) FROM schema_version").fetchone()[0] == version_count
        assert _index_names(conn) == indexes
        assert _table_snapshot(conn) == snapshot
        assert _schema_sql(conn) == schema_sql
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 5. 版本已登记但索引缺失：启动时由统一补偿入口补回（不改数据、不重复版本行）
# ---------------------------------------------------------------------------


@pytest.mark.real_migrations
def test_registered_version_with_missing_index_self_heals(tmp_path: Path):
    conn = _new_db(tmp_path, "heal.db")
    try:
        _seed_business_rows(conn)
        snapshot = _table_snapshot(conn)
        version_count = conn.execute("SELECT COUNT(*) FROM schema_version").fetchone()[0]

        conn.execute(f"DROP INDEX {INDEX_NAME}")
        assert INDEX_NAME not in _index_names(conn)
        assert missing_objects(conn)["indexes"] == [INDEX_NAME]

        assert apply_migrations(conn) == COMPENSATION_VERSION
        assert INDEX_NAME in _index_names(conn)
        assert missing_objects(conn) == {"tables": [], "columns": [], "indexes": []}
        # 自愈只补对象：版本行不重复，业务数据一字不改
        assert conn.execute("SELECT COUNT(*) FROM schema_version").fetchone()[0] == version_count
        assert _table_snapshot(conn) == snapshot
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 6. 索引不影响分页结果（升级前后用真实 AppContext 走一遍同一话题）
# ---------------------------------------------------------------------------


@pytest.mark.real_migrations
def test_pagination_results_are_identical_before_and_after_index(tmp_path: Path):
    conn = _new_db(tmp_path, "pages.db")
    try:
        _rollback_to_v92(conn)
        _seed_business_rows(conn, messages=120)
        ctx = _app_ctx(conn, tmp_path)

        before = _walk_pages(ctx, "t1", limit=7)
        before_flat = [m["id"] for page in reversed(before) for m in page["messages"]]

        assert apply_migrations(conn) == SCHEMA_VERSION
        after = _walk_pages(ctx, "t1", limit=7)
        after_flat = [m["id"] for page in reversed(after) for m in page["messages"]]

        assert before == after, "加索引改变了分页结果"
        assert before_flat == after_flat
        assert len(after_flat) == len(set(after_flat))
        assert len(after_flat) == conn.execute(
            "SELECT COUNT(*) FROM messages WHERE fragment_id IN ('f1', 'f2')"
        ).fetchone()[0]
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 7. 真实分页 SQL 的查询计划（从 AppContext 实际执行的 SQL 里取）
# ---------------------------------------------------------------------------


@pytest.mark.real_migrations
def test_page_query_plan_uses_new_index(tmp_path: Path):
    conn = _new_db(tmp_path, "plan.db")
    try:
        _seed_business_rows(conn, messages=60)
        ctx = _app_ctx(conn, tmp_path)

        captured: list[str] = []
        conn.set_trace_callback(captured.append)
        try:
            ctx.session_messages_page("t1", limit=SESSION_PAGE_DEFAULT_LIMIT)
            first_page_sql = [s for s in captured if "candidates" in s][0]
            captured.clear()
            ctx.session_messages_page("t1", limit=5, before="2026-01-02T05:00:00+00:00|m0010")
            cursor_sql = [s for s in captured if "candidates" in s][0]
        finally:
            conn.set_trace_callback(None)

        # trace 回调拿到的是「参数已代入」的 SQL 文本，可以直接 EXPLAIN。
        # 候选集必须只选 (id, created_at) 且被显式物化
        assert "MATERIALIZED" in first_page_sql.upper()
        assert "SELECT id, created_at FROM messages" in first_page_sql
        assert "(created_at, id) <" in cursor_sql
        assert " OR " not in cursor_sql.split("WHERE", 1)[1].split("ORDER BY", 1)[0], (
            "游标条件必须收成行值比较，而不是 OR"
        )

        plan = _plan(conn, first_page_sql, ())
        assert plan[0] == "MATERIALIZE candidates", plan
        assert any(f"USING COVERING INDEX {INDEX_NAME}" in line for line in plan), plan
        # 正文只在候选集定下来之后按 id 回表
        assert any(
            "SEARCH m USING INDEX sqlite_autoindex_messages_1 (id=?)" in line for line in plan
        ), plan
        assert not any(line.startswith("SCAN messages") for line in plan), plan

        plan_cursor = _plan(conn, cursor_sql, ())
        assert any(f"USING COVERING INDEX {INDEX_NAME}" in line for line in plan_cursor), plan_cursor
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 8. 建索引成本 / 额外空间 / 写入开销（中等样本；只防「不可接受」，不锁机器性能）
# ---------------------------------------------------------------------------


@pytest.mark.real_migrations
def test_index_build_cost_and_extra_space(tmp_path: Path):
    conn = _new_db(tmp_path, "cost.db")
    try:
        _rollback_to_v92(conn)
        totals = 20_000
        body = "消息正文" * 40  # ≈160 字，接近真实对话消息
        conn.execute("BEGIN")
        conn.execute(
            "INSERT INTO nodes (id, type, name, meta, created_at, updated_at) "
            "VALUES ('cost-topic', 'topic', '成本话题', '{}', "
            "'2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')"
        )
        conn.execute(
            "INSERT INTO fragments (id, topic_id, summary, created_at, closed_at) "
            "VALUES ('cost-frag', 'cost-topic', '摘要', '2026-01-01T00:00:00+00:00', NULL)"
        )
        for i in range(totals):
            second = i // 5
            conn.execute(
                "INSERT INTO messages (id, fragment_id, role, content, content_type, created_at, raw) "
                "VALUES (?, 'cost-frag', ?, ?, 'text', ?, '{}')",
                (f"cost{i:06d}", "user" if i % 2 == 0 else "assistant", body,
                 f"2026-01-{1 + second // 86400:02d}T{(second // 3600) % 24:02d}:"
                 f"{(second // 60) % 60:02d}:{second % 60:02d}+00:00"),
            )
        conn.execute("COMMIT")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")

        page_size = int(conn.execute("PRAGMA page_size").fetchone()[0])
        pages_before = int(conn.execute("PRAGMA page_count").fetchone()[0])

        started = time.perf_counter()
        assert apply_migrations(conn) == SCHEMA_VERSION
        upgrade_ms = (time.perf_counter() - started) * 1000.0

        pages_after = int(conn.execute("PRAGMA page_count").fetchone()[0])
        extra_bytes = (pages_after - pages_before) * page_size
        assert missing_objects(conn) == {"tables": [], "columns": [], "indexes": []}

        # 单独测一次纯建索引耗时（升级总耗时里还包含统一补偿入口的重放）
        conn.execute(f"DROP INDEX {INDEX_NAME}")
        rebuild_started = time.perf_counter()
        conn.execute(
            f"CREATE INDEX {INDEX_NAME} ON messages(fragment_id, created_at DESC, id DESC)"
        )
        rebuild_ms = (time.perf_counter() - rebuild_started) * 1000.0

        # 写入开销：带索引写 500 条 vs 不带索引写 500 条（中位数）
        def write_batch(with_index: bool, tag: str) -> float:
            if with_index:
                conn.execute(
                    f"CREATE INDEX IF NOT EXISTS {INDEX_NAME} "
                    "ON messages(fragment_id, created_at DESC, id DESC)"
                )
            else:
                conn.execute(f"DROP INDEX IF EXISTS {INDEX_NAME}")
            samples = []
            for round_ in range(5):
                conn.execute("BEGIN")
                started = time.perf_counter()
                for i in range(500):
                    conn.execute(
                        "INSERT INTO messages (id, fragment_id, role, content, content_type, "
                        "created_at, raw) VALUES (?, 'cost-frag', 'user', ?, 'text', ?, '{}')",
                        (f"w-{tag}-{round_}-{i:04d}", body, "2027-01-01T00:00:00+00:00"),
                    )
                conn.execute("COMMIT")
                samples.append((time.perf_counter() - started) * 1000.0)
            return sorted(samples)[len(samples) // 2]

        write_ms_without = write_batch(False, "wo")
        write_ms_with = write_batch(True, "wi")

        # 宽松上限：只防「建索引 / 写入把应用拖到不可接受」，不锁定机器性能
        assert rebuild_ms < 10_000, rebuild_ms
        assert extra_bytes >= 0
        print(
            f"index build: rows={totals} upgrade_ms={upgrade_ms:.3f} "
            f"index_only_ms={rebuild_ms:.3f} extra_bytes={extra_bytes} "
            f"pages_before={pages_before} pages_after={pages_after} page_size={page_size} "
            f"write500_no_index_ms={write_ms_without:.3f} write500_with_index_ms={write_ms_with:.3f}"
        )
    finally:
        conn.close()
