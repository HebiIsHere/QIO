"""迁移 91/92：memory_index(fragment_id) 索引（只追加、不改历史迁移、不动数据）。

背景：单话题指纹按 fragment_id 取索引行，批量指纹按 fragment_id LEFT JOIN
memory_index。原库只有 idx_memory_index_topic（topic_id 前导），fragment_id 查找
是 SCAN memory_index（迁移前实测见 evidence/backend/migration-index-before.json）。

迁移 91 只建 idx_memory_index_fragment；92 是新的统一补偿入口（90 的全部语句 +
新 DDL），并把 REQUIRED_OBJECTS["indexes"] 登记进去 —— 版本已登记但索引被删的
存量库会在启动时被补回。

覆盖：空库 / v90 存量库升级 / 再次启动幂等 / 版本已登记但索引缺失的自愈 /
升级前后业务表行数与内容摘要、关联关系、原有索引对照 / 查询计划 / 建索引成本。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from pathlib import Path

import pytest

from agent.storage.db import connect
from agent.storage.migrate import REQUIRED_OBJECTS, apply_migrations, missing_objects
from agent.storage.schema import COMPENSATION_VERSION, MIGRATIONS, SCHEMA_VERSION

INDEX_NAME = "idx_memory_index_fragment"
V90 = 90
FRAGMENT_LOOKUP = "SELECT keywords FROM memory_index WHERE fragment_id = ?"


# ---------------------------------------------------------------------------
# 工具：v90 存量库 / 数据摘要 / 查询计划
# ---------------------------------------------------------------------------


def _current_version(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT COALESCE(MAX(version), 0) FROM schema_version").fetchone()
    return int(row[0])


def _rollback_to_v90(conn: sqlite3.Connection) -> None:
    """把「全量迁移后的库」退回到 v90 形状，用作存量库样本。

    迁移 91/92 只创建一个索引（92 是纯 DDL 补偿入口），所以「删掉新索引 + 删掉
    91/92 的版本行」与 90 版代码建出来的库形状一致；测试随后用真实 apply_migrations
    走正式升级路径（含 repair_branch_schema 的兼容修复与按对象复核）。

    注：本用例只考 91/92 的索引。后续轮次（93/94 的 idx_messages_fragment_created_id）
    建的对象在退回时保留原样 —— 那是另一张表的索引，不影响这里对 memory_index
    索引形状与数据摘要的断言。Phase 3C 追加的 95/96（answer_segments 表）不属于 v90
    存量库形状：退回时一并删掉它，升级后再由真实 apply_migrations 建回；缺失清单因此
    只列 91/92 的 memory_index 索引（被测对象），不要求 v90 样本预置新表。
    """
    conn.execute(f"DROP INDEX IF EXISTS {INDEX_NAME}")
    conn.execute("DROP TABLE IF EXISTS answer_segments")
    conn.execute("DELETE FROM schema_version WHERE version > ?", (V90,))
    assert _current_version(conn) == V90
    assert INDEX_NAME not in _index_names(conn)


def _index_names(conn: sqlite3.Connection, table: str = "memory_index") -> set[str]:
    return {str(row["name"]) for row in conn.execute(f"PRAGMA index_list('{table}')")}


def _table_snapshot(conn: sqlite3.Connection) -> dict[str, dict]:
    """每张业务表的行数 + 完整内容摘要（用于升级前后逐表对照）。

    schema_version 是迁移账本本身（升级会追加 91 及之后各轮迁移的版本行），单独断言；
    这里只比对业务数据表。
    """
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


def _plan(conn: sqlite3.Connection, sql: str, params: tuple = ("f1",)) -> list[str]:
    return [str(row["detail"]) for row in conn.execute("EXPLAIN QUERY PLAN " + sql, params)]


def _insert_business_rows(conn: sqlite3.Connection) -> None:
    """升级前后必须逐行不变的业务数据（覆盖节点/边/片段/消息/索引/知识/设置等）。"""
    conn.execute(
        "INSERT INTO nodes (id, type, name, meta, created_at, updated_at) VALUES "
        "('t1', 'topic', '话题一', '{}', '2026-01-01T00:00:00+00:00', '2026-01-02T00:00:00+00:00'), "
        "('t2', 'topic', '话题二', '{\"ended_at\": \"2026-01-03T00:00:00+00:00\"}', "
        " '2026-01-01T00:00:00+00:00', '2026-01-03T00:00:00+00:00'), "
        "('e1', 'entity', '实体一', '{}', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')"
    )
    conn.execute(
        "INSERT INTO edges (id, src, dst, type, weight, created_at, updated_at) VALUES "
        "('ed1', 't1', 'e1', 'mention', 1.5, '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')"
    )
    conn.execute(
        "INSERT INTO fragments (id, topic_id, summary, created_at, closed_at) VALUES "
        "('f1', 't1', '摘要一', '2026-01-02T00:00:00+00:00', '2026-01-02T01:00:00+00:00'), "
        "('f2', 't2', '摘要二', '2026-01-03T00:00:00+00:00', '2026-01-03T01:00:00+00:00')"
    )
    conn.execute(
        "INSERT INTO messages (id, fragment_id, role, content, created_at) VALUES "
        "('m1', 'f1', 'user', '你好', '2026-01-02T00:00:00+00:00'), "
        "('m2', 'f2', 'assistant', '收到', '2026-01-03T00:00:00+00:00')"
    )
    conn.execute(
        "INSERT INTO memory_index (id, fragment_id, topic_id, entity_ids, keywords, title, "
        "token_estimate, created_at) VALUES "
        "('i1', 'f1', 't1', '[\"e1\"]', '[\"甲\", \"乙\"]', '索引一', 12, '2026-01-02T00:00:00+00:00'), "
        "('i2', 'f2', 't2', '[]', '[\"丙\"]', '索引二', 8, '2026-01-03T00:00:00+00:00'), "
        "('i3', 'f1', 't1', '[]', '[\"甲\"]', NULL, 4, '2026-01-02T00:00:00+00:00')"
    )
    conn.execute(
        "INSERT INTO knowledge (id, category, state, content, created_at, updated_at) VALUES "
        "('k1', 'general_fact', 'active', '一条知识', '2026-01-01T00:00:00+00:00', "
        " '2026-01-01T00:00:00+00:00')"
    )
    conn.execute(
        "INSERT INTO settings (key, value, updated_at) VALUES ('k', 'v', '2026-01-01T00:00:00+00:00')"
    )
    conn.execute(
        "INSERT INTO entity_mentions (id, entity_name, topic_id, mention_count, created_at, "
        "updated_at) VALUES ('em1', '实体一', 't1', 2, '2026-01-01T00:00:00+00:00', "
        " '2026-01-01T00:00:00+00:00')"
    )


def _new_db(tmp_path: Path, name: str) -> sqlite3.Connection:
    conn = connect(tmp_path / name)
    apply_migrations(conn)
    return conn


# ---------------------------------------------------------------------------
# 空库：新库直接到当前最新版本，索引形状正确
# ---------------------------------------------------------------------------


@pytest.mark.real_migrations
def test_fresh_database_creates_fragment_index(tmp_path: Path):
    conn = _new_db(tmp_path, "fresh.db")
    try:
        # 「等于当前最新版本」用常量表达；91/92 的历史行为仍由下面的索引断言钉住。
        assert SCHEMA_VERSION == COMPENSATION_VERSION == _current_version(conn)
        assert apply_migrations(conn) == SCHEMA_VERSION
        assert _current_version(conn) == SCHEMA_VERSION

        assert INDEX_NAME in REQUIRED_OBJECTS["indexes"]
        entries = {str(row["name"]): dict(row) for row in conn.execute("PRAGMA index_list('memory_index')")}
        assert INDEX_NAME in entries, entries
        index = entries[INDEX_NAME]
        assert index["unique"] == 0 and index["origin"] == "c" and index["partial"] == 0, index
        info = [str(row["name"]) for row in conn.execute(f"PRAGMA index_info('{INDEX_NAME}')")]
        assert info == ["fragment_id"], info
        # 原有索引不受影响（不重建、不吞掉）
        assert {"idx_memory_index_topic", "sqlite_autoindex_memory_index_1"} <= set(entries)

        assert missing_objects(conn) == {"tables": [], "columns": [], "indexes": []}
        compensation = [str(stmt) for target, stmts in MIGRATIONS if target == COMPENSATION_VERSION for stmt in stmts]
        assert any(
            "CREATE INDEX" in stmt and INDEX_NAME in stmt for stmt in compensation
        ), "统一补偿入口（当前 COMPENSATION_VERSION）必须包含 91 索引的 CREATE INDEX"
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# v90 存量库升级：索引补上、数据一行不动、原有索引/关联关系保持
# ---------------------------------------------------------------------------


@pytest.mark.real_migrations
def test_upgrade_from_v90_preserves_data_and_adds_index(tmp_path: Path):
    conn = _new_db(tmp_path, "upgrade.db")
    try:
        _rollback_to_v90(conn)
        _insert_business_rows(conn)

        before_snapshot = _table_snapshot(conn)
        before_indexes = _index_names(conn)
        before_lookup = [
            [row["id"], row["keywords"]]
            for row in conn.execute(
                "SELECT id, keywords FROM memory_index WHERE fragment_id = 'f1' ORDER BY id"
            )
        ]
        # 迁移前：fragment_id 查找是全表扫描（这就是要加索引的原因）
        assert any("SCAN memory_index" in line for line in _plan(conn, FRAGMENT_LOOKUP)), _plan(
            conn, FRAGMENT_LOOKUP
        )
        # Phase 3C：answer_segments（95/96）在 v90 样本里不存在，只在 indexes 清单中
        # 与本用例被测的 memory_index 索引无关；这里断言被测索引在缺失项里（索引清单
        # 另外还列了 Phase 3C 自己的对象，升级后由真实 apply_migrations 一并补齐）。
        assert INDEX_NAME in missing_objects(conn)["indexes"]
        assert "idx_memory_index_fragment" in REQUIRED_OBJECTS["indexes"]

        started = time.perf_counter()
        assert apply_migrations(conn) == SCHEMA_VERSION
        elapsed_ms = (time.perf_counter() - started) * 1000.0

        assert _current_version(conn) == SCHEMA_VERSION
        assert INDEX_NAME in _index_names(conn)
        assert missing_objects(conn) == {"tables": [], "columns": [], "indexes": []}

        # 数据面：所有既有业务表行数与内容摘要逐一相同；外键关系无悬挂。
        # Phase 3C（95/96）新增的 answer_segments 是空的暂存表（v90 样本里还不存在）。
        after_snapshot = _table_snapshot(conn)
        assert {
            name: value for name, value in after_snapshot.items() if name != "answer_segments"
        } == before_snapshot
        assert after_snapshot["answer_segments"]["rows"] == 0
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        after_lookup = [
            [row["id"], row["keywords"]]
            for row in conn.execute(
                "SELECT id, keywords FROM memory_index WHERE fragment_id = 'f1' ORDER BY id"
            )
        ]
        assert after_lookup == before_lookup

        # 原有索引全在；memory_index 新增的恰好只有目标索引（Phase 3C 的
        # answer_segments 表属于另一张表，不进 memory_index 的索引集合）。
        assert before_indexes <= _index_names(conn)
        assert _index_names(conn) - before_indexes == {INDEX_NAME}
        assert "answer_segments" in REQUIRED_OBJECTS["tables"]

        # 计划：fragment_id 查找改走新索引，不再全表扫描
        plan = _plan(conn, FRAGMENT_LOOKUP)
        assert any(f"USING INDEX {INDEX_NAME}" in line for line in plan), plan
        assert not any("SCAN memory_index" in line for line in plan), plan

        # 记录一次性升级耗时（证据文件里另有更大样本的实测）
        print(f"v90 -> {SCHEMA_VERSION} upgrade on tiny sample: {elapsed_ms:.3f} ms")
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 再次启动：版本不再前进、数据与索引不变
# ---------------------------------------------------------------------------


@pytest.mark.real_migrations
def test_second_start_is_idempotent(tmp_path: Path):
    conn = _new_db(tmp_path, "restart.db")
    try:
        _insert_business_rows(conn)
        snapshot = _table_snapshot(conn)
        version_rows = _current_version(conn)
        version_count = conn.execute("SELECT COUNT(*) FROM schema_version").fetchone()[0]
        indexes = _index_names(conn)

        assert apply_migrations(conn) == SCHEMA_VERSION
        assert apply_migrations(conn) == SCHEMA_VERSION
        assert _current_version(conn) == version_rows
        assert conn.execute("SELECT COUNT(*) FROM schema_version").fetchone()[0] == version_count
        assert _index_names(conn) == indexes
        assert _table_snapshot(conn) == snapshot
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 版本已登记但索引缺失：启动时自愈（统一补偿入口），数据不动
# ---------------------------------------------------------------------------


@pytest.mark.real_migrations
def test_registered_version_with_missing_index_self_heals(tmp_path: Path):
    conn = _new_db(tmp_path, "heal.db")
    try:
        _insert_business_rows(conn)
        snapshot = _table_snapshot(conn)
        version_count = conn.execute("SELECT COUNT(*) FROM schema_version").fetchone()[0]

        conn.execute(f"DROP INDEX {INDEX_NAME}")
        assert INDEX_NAME not in _index_names(conn)
        assert INDEX_NAME in missing_objects(conn)["indexes"]

        assert apply_migrations(conn) == COMPENSATION_VERSION
        assert INDEX_NAME in _index_names(conn)
        assert missing_objects(conn) == {"tables": [], "columns": [], "indexes": []}
        # 自愈只补对象：版本行不重复，业务数据一字不改
        assert conn.execute("SELECT COUNT(*) FROM schema_version").fetchone()[0] == version_count
        assert _table_snapshot(conn) == snapshot

    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 建索引成本与额外空间（一次性；测试里用中等样本，证据文件有更大样本）
# ---------------------------------------------------------------------------


@pytest.mark.real_migrations
def test_index_build_cost_and_extra_space(tmp_path: Path):
    conn = _new_db(tmp_path, "cost.db")
    try:
        _rollback_to_v90(conn)
        topics, fragments_per_topic, index_rows_per_fragment = 200, 5, 2
        conn.execute("BEGIN")
        for topic in range(topics):
            topic_id = f"t{topic:04d}"
            conn.execute(
                "INSERT INTO nodes (id, type, name, meta, created_at, updated_at) "
                "VALUES (?, 'topic', ?, '{}', '2026-01-01T00:00:00+00:00', ?)",
                (topic_id, topic_id, f"2026-01-{topic % 28 + 1:02d}T00:00:00+00:00"),
            )
            for fragment in range(fragments_per_topic):
                fragment_id = f"f{topic:04d}_{fragment}"
                conn.execute(
                    "INSERT INTO fragments (id, topic_id, summary, created_at, closed_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (fragment_id, topic_id, "摘要", f"2026-02-{fragment + 1:02d}T00:00:00+00:00",
                     f"2026-02-{fragment + 2:02d}T00:00:00+00:00"),
                )
                for row in range(index_rows_per_fragment):
                    conn.execute(
                        "INSERT INTO memory_index (id, fragment_id, topic_id, entity_ids, "
                        "keywords, title, token_estimate, created_at) "
                        "VALUES (?, ?, ?, '[]', ?, NULL, 0, ?)",
                        (f"i{topic:04d}_{fragment}_{row}", fragment_id, topic_id,
                         '["甲", "乙"]', f"2026-02-{fragment + 1:02d}T00:00:00+00:00"),
                    )
        conn.execute("COMMIT")
        total_rows = topics * fragments_per_topic * index_rows_per_fragment
        page_size = int(conn.execute("PRAGMA page_size").fetchone()[0])
        pages_before = int(conn.execute("PRAGMA page_count").fetchone()[0])

        started = time.perf_counter()
        assert apply_migrations(conn) == SCHEMA_VERSION
        upgrade_ms = (time.perf_counter() - started) * 1000.0

        pages_after = int(conn.execute("PRAGMA page_count").fetchone()[0])
        extra_bytes = (pages_after - pages_before) * page_size
        # 单独测一次纯建索引耗时（升级总耗时里还包含统一补偿入口的重放）
        conn.execute(f"DROP INDEX {INDEX_NAME}")
        rebuild_started = time.perf_counter()
        conn.execute(f"CREATE INDEX {INDEX_NAME} ON memory_index(fragment_id)")
        rebuild_ms = (time.perf_counter() - rebuild_started) * 1000.0

        sampled = conn.execute(
            "SELECT COUNT(*) FROM memory_index WHERE fragment_id = 'f0000_0'"
        ).fetchone()[0]
        assert sampled == index_rows_per_fragment
        plan = _plan(conn, FRAGMENT_LOOKUP, ("f0000_0",))
        assert any(f"USING INDEX {INDEX_NAME}" in line for line in plan), plan
        # 宽松上限：只防「建索引把启动拖到不可接受」，不锁定机器性能
        assert rebuild_ms < 5000, rebuild_ms
        assert extra_bytes >= 0
        print(
            f"index build: rows={total_rows} upgrade_ms={upgrade_ms:.3f} "
            f"index_only_ms={rebuild_ms:.3f} extra_bytes={extra_bytes} "
            f"pages_before={pages_before} pages_after={pages_after} page_size={page_size}"
        )
    finally:
        conn.close()
