# -*- coding: utf-8 -*-
"""单话题批量指纹的快速路径：语义与单话题入口 / A 上实测 golden 逐字段一致。

背景（任务书 §五 P2-1）：批量入口 list_topic_fingerprint_pairs 在多话题时用
_ACTIVITY_BY_TOPIC_SQL + _RANKED_FRAGMENTS_SQL（固定 3 条 SQL）；但只有 1 个话题时
_RANKED_FRAGMENTS_SQL 仍会对整个 fragments 表做窗口排名（10,000 条已关闭片段时
实测从 9.088 ms 退化到 16.329 ms）。优化后单话题走「限定 topic_id 的有序 LIMIT +
一次 LEFT JOIN 全部关键词」：至多 3 条 SQL、不再逐话题 get_topic / fingerprint。

本文件锁定的契约：
1. 单话题批量入口 == 单话题直接入口 == golden（逐字段），覆盖夹具的十类边界与
   recent_n ∈ {-1, 0, 1, 3, 5, 7}（同时间截断、多索引、缺索引、空关键词、开放片段、
   空话题、结束话题 meta、摘要截取、同频关键词排序）；
2. 单话题入口的 SQL 预算：选中已关闭片段时 3 条、没有选中时 2 条；
   不查 nodes WHERE id、不逐片段查 memory_index、不用窗口排名 / 按话题 GROUP BY；
3. 多话题仍是原来的 3 条窗口 SQL（单话题快速路径不得泄漏到多话题）；
4. 活动时间仍包含开放片段；编辑索引 / 关闭片段后下一次读取立即可见。
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict
from pathlib import Path

import pytest

from agent.graph.topics import TopicFingerprint, TopicService
from agent.storage.db import transaction
from fixtures.topics_fingerprint import (
    FRAGMENTS,
    INDEX_ROWS,
    RECENT_N_VALUES,
    TOPICS,
    serialize,
)

GOLDEN_PATH = Path(__file__).parent / "fixtures" / "topics_fingerprint_golden.json"
GOLDEN = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))
TOPICS_ORDER = GOLDEN["topics_order"]


def build_single_topic(conn: sqlite3.Connection, topic_id: str) -> None:
    """只写入一个话题及其片段 / 索引行（行内容与共享夹具逐行一致）。"""
    topic = next(item for item in TOPICS if item[0] == topic_id)
    _, name, updated_at, meta = topic
    # connect() 是 autocommit：测试夹具逐行写入在 Windows CI 上会放大成秒级 fsync。
    # 整批同属一个测试夹具，包进一个事务不改变行内容、顺序或任何断言。
    with transaction(conn):
        conn.execute(
            "INSERT INTO nodes (id, type, name, meta, created_at, updated_at) "
            "VALUES (?, 'topic', ?, ?, '2026-01-01T00:00:00+00:00', ?)",
            (topic_id, name, json.dumps(meta, ensure_ascii=False), updated_at),
        )
        for fragment_id, fragment_topic, summary, created_at, closed_at in FRAGMENTS:
            if fragment_topic != topic_id:
                continue
            conn.execute(
                "INSERT INTO fragments (id, topic_id, summary, created_at, closed_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (fragment_id, topic_id, summary, created_at, closed_at),
            )
        for index_id, fragment_id, index_topic, keywords, created_at in INDEX_ROWS:
            if index_topic != topic_id:
                continue
            conn.execute(
                "INSERT INTO memory_index (id, fragment_id, topic_id, entity_ids, keywords, "
                "title, token_estimate, created_at) "
                "VALUES (?, ?, ?, '[]', ?, NULL, 0, ?)",
                (index_id, fragment_id, topic_id, json.dumps(keywords, ensure_ascii=False), created_at),
            )


def golden_single(topic_id: str, recent_n: int) -> dict:
    index = TOPICS_ORDER.index(topic_id)
    return GOLDEN["cases"][str(recent_n)]["single"][index]


class _RecordingConnection:
    """记录 (原始 SQL, 绑定参数) 的连接代理：trace 回调只给展开后的语句。"""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn
        self.statements: list[tuple[str, tuple]] = []

    def execute(self, sql: str, params=()):
        self.statements.append((sql, tuple(params)))
        return self._conn.execute(sql, params)


def count_sql(conn: sqlite3.Connection, func):
    queries: list[str] = []
    conn.set_trace_callback(queries.append)
    try:
        result = func()
    finally:
        conn.set_trace_callback(None)
    return result, queries


class CountingTopicService(TopicService):
    """真实实现 + 单话题入口 / get_topic 的调用计数（快速路径不得借用它们）。"""

    def __init__(self, conn: sqlite3.Connection) -> None:
        super().__init__(conn)
        self.fingerprint_calls: list[str] = []
        self.get_topic_calls = 0
        original = self.nodes.get_topic

        def counted_get_topic(topic_id):
            self.get_topic_calls += 1
            return original(topic_id)

        self.nodes.get_topic = counted_get_topic  # type: ignore[method-assign]

    def fingerprint(self, topic_id: str, recent_n: int = 5) -> TopicFingerprint:
        self.fingerprint_calls.append(topic_id)
        return super().fingerprint(topic_id, recent_n=recent_n)


@pytest.mark.parametrize("topic_id", TOPICS_ORDER)
def test_single_topic_fixture_builder_matches_shared_fixture_slice(db_conn, topic_id: str):
    """单话题夹具构造器逐行等于共享夹具的子集（golden 比较才有意义）。"""
    build_single_topic(db_conn, topic_id)
    expected_fragments = [fragment for fragment in FRAGMENTS if fragment[1] == topic_id]
    expected_index = [row for row in INDEX_ROWS if row[2] == topic_id]
    rows = db_conn.execute(
        "SELECT id, summary, created_at, closed_at FROM fragments WHERE topic_id = ? ORDER BY rowid",
        (topic_id,),
    ).fetchall()
    assert [row["id"] for row in rows] == [fragment[0] for fragment in expected_fragments]
    assert [row["summary"] for row in rows] == [fragment[2] for fragment in expected_fragments]
    assert [row["created_at"] for row in rows] == [fragment[3] for fragment in expected_fragments]
    assert [row["closed_at"] for row in rows] == [fragment[4] for fragment in expected_fragments]
    index_rows = db_conn.execute(
        "SELECT id, fragment_id, keywords FROM memory_index WHERE topic_id = ? ORDER BY rowid",
        (topic_id,),
    ).fetchall()
    assert [row["id"] for row in index_rows] == [row[0] for row in expected_index]
    assert [json.loads(row["keywords"]) for row in index_rows] == [row[3] for row in expected_index]


@pytest.mark.parametrize("topic_id", TOPICS_ORDER)
def test_single_topic_batch_matches_golden_and_direct_entry(db_conn, topic_id: str):
    """单话题批量 == 单话题直接入口 == A/B 上实测 golden（每个夹具话题 × 全部 recent_n）。"""
    build_single_topic(db_conn, topic_id)
    service = TopicService(db_conn)
    for recent_n in RECENT_N_VALUES:
        pairs = service.list_topic_fingerprint_pairs(recent_n=recent_n)
        assert [node.id for node, _ in pairs] == [topic_id]
        batch = [serialize(fingerprint) for _, fingerprint in pairs]
        assert batch == [golden_single(topic_id, recent_n)]
        direct = serialize(service.fingerprint(topic_id, recent_n=recent_n))
        assert direct == golden_single(topic_id, recent_n)
        projected = [
            serialize(fingerprint) for fingerprint in service.list_with_fingerprints(recent_n)
        ]
        assert projected == [golden_single(topic_id, recent_n)]


def test_single_topic_batch_sql_budget_and_node_reuse(db_conn):
    """单话题：选中已关闭片段时 3 条 SQL；不查 nodes WHERE id、不逐片段查索引。"""
    build_single_topic(db_conn, "t_rich")
    service = CountingTopicService(db_conn)
    pairs, queries = count_sql(db_conn, lambda: service.list_topic_fingerprint_pairs(recent_n=5))
    assert len(pairs) == 1
    assert len(queries) == 3, queries
    lowered = [query.lower() for query in queries]
    assert sum("from nodes where type = 'topic'" in query for query in lowered) == 1
    assert sum("from fragments" in query for query in lowered) == 2
    assert sum("memory_index" in query for query in lowered) == 1
    assert not any("from nodes where id =" in query for query in lowered)
    assert not any("row_number() over" in query for query in lowered)
    assert not any("group by topic_id" in query for query in lowered)
    assert not any("from memory_index where fragment_id" in query for query in lowered)
    assert any("left join memory_index" in query for query in lowered)
    # 单话题直接入口没有被调用（也不允许靠它逐片段拼批量结果）
    assert service.fingerprint_calls == []
    assert service.get_topic_calls == 0
    # 参数绑定：用记录参数的连接代理核对原始 SQL 与绑定值（trace 回调给的是已展开值）
    proxy = _RecordingConnection(db_conn)
    TopicService(proxy).list_topic_fingerprint_pairs(recent_n=5)
    recent_sql = [(sql, params) for sql, params in proxy.statements if "WITH recent AS" in sql]
    assert len(recent_sql) == 1
    sql, params = recent_sql[0]
    assert sql.count("?") == 2
    assert params == ("t_rich", 5)
    assert "t_rich" not in sql
    assert "LIMIT 5" not in sql
    activity_sql = [(sql, params) for sql, params in proxy.statements if "MAX(created_at)" in sql]
    assert len(activity_sql) == 1
    assert activity_sql[0][1] == ("t_rich",)


@pytest.mark.parametrize(
    ("topic_id", "recent_n"),
    [("t_empty", 5), ("t_open_only", 5), ("t_rich", 0)],
)
def test_single_topic_batch_without_selected_fragments_uses_two_sql(
    db_conn, topic_id: str, recent_n: int
):
    """没有选中已关闭片段时（空话题 / 只有开放片段 / recent_n=0）连活动时间都不查。"""
    build_single_topic(db_conn, topic_id)
    service = TopicService(db_conn)
    pairs, queries = count_sql(
        db_conn, lambda: service.list_topic_fingerprint_pairs(recent_n=recent_n)
    )
    assert len(queries) == 2, queries
    fingerprint = pairs[0][1]
    assert fingerprint.fragment_count == 0
    assert fingerprint.last_activity is None
    assert fingerprint.summary_preview is None
    assert fingerprint.keywords == []


def test_single_topic_activity_includes_open_fragments(db_conn):
    """活动时间与旧实现一致：包含开放片段；但开放片段不进入已关闭片段计数。"""
    build_single_topic(db_conn, "t_interleave")
    fingerprint = TopicService(db_conn).list_with_fingerprints(recent_n=5)[0]
    assert fingerprint.fragment_count == 4
    assert fingerprint.last_activity == "2026-06-01T00:00:00+00:00"
    assert fingerprint.summary_preview == "交错最新"
    assert fingerprint.keywords == ["甲", "乙", "丙"]


@pytest.mark.parametrize("recent_n", [-1, 0, 1, 3, 5, 7, 100])
def test_single_topic_recent_n_bounds_match_direct_entry(db_conn, recent_n: int):
    """recent_n 边界（负数 / 0 / 超过总数）与直接入口一致，选中数不超过已关闭片段数。"""
    build_single_topic(db_conn, "t_rich")
    service = TopicService(db_conn)
    batch = service.list_with_fingerprints(recent_n=recent_n)[0]
    direct = service.fingerprint("t_rich", recent_n=recent_n)
    assert asdict(batch) == asdict(direct)
    expected = 7 if recent_n < 0 or recent_n > 7 else recent_n
    assert batch.fragment_count == expected
    if expected == 0:
        assert batch.last_activity is None and batch.summary_preview is None
    else:
        assert batch.last_activity == "2026-07-07T00:00:00+00:00"


def test_single_topic_edits_are_visible_on_the_next_read(db_conn):
    """不缓存：改索引关键词、关闭开放片段、删索引行后下一次读取立即可见。"""
    build_single_topic(db_conn, "t_multi_idx")
    service = TopicService(db_conn)

    def fingerprint():
        return service.list_with_fingerprints(recent_n=5)[0]

    assert fingerprint().keywords == ["甲", "乙", "丙", "丁"]
    # 1) 改索引关键词：旧词消失、新词生效（i_mi_4 是 f_mi_2 的唯一索引行）
    db_conn.execute(
        "UPDATE memory_index SET keywords = ? WHERE id = 'i_mi_4'",
        (json.dumps(["新词"], ensure_ascii=False),),
    )
    assert fingerprint().keywords == ["甲", "乙", "丙", "新词"]
    # 2) 空关键词索引行不贡献关键词，但仍占已选片段的名额
    db_conn.execute("UPDATE memory_index SET keywords = '[]' WHERE id = 'i_mi_4'")
    assert fingerprint().keywords == ["甲", "乙", "丙"]
    # 3) 关闭一个新片段后进入已选集合：它有索引，关键词出现在最前
    db_conn.execute(
        "INSERT INTO fragments (id, topic_id, summary, created_at, closed_at) "
        "VALUES ('f_mi_new', 't_multi_idx', '新片段', '2026-05-06T00:00:00+00:00', "
        "'2026-05-06T00:00:00+00:00')"
    )
    db_conn.execute(
        "INSERT INTO memory_index (id, fragment_id, topic_id, entity_ids, keywords, "
        "title, token_estimate, created_at) "
        "VALUES ('i_mi_new', 'f_mi_new', 't_multi_idx', '[]', ?, NULL, 0, "
        "'2026-05-06T00:00:00+00:00')",
        (json.dumps(["更新"], ensure_ascii=False),),
    )
    updated = fingerprint()
    assert "更新" in updated.keywords
    assert updated.summary_preview == "新片段"
    # 4) 删索引行：关键词消失，片段仍计数（缺索引占名额）
    db_conn.execute("DELETE FROM memory_index WHERE id = 'i_mi_new'")
    after_delete = fingerprint()
    assert "更新" not in after_delete.keywords
    assert after_delete.fragment_count == 4


def test_multi_topic_keeps_the_window_sql_path(db_conn):
    """恰好两个话题时仍走原来的窗口排名 SQL（快速路径只给单话题）。"""
    build_single_topic(db_conn, "t_rich")
    build_single_topic(db_conn, "t_empty")
    service = TopicService(db_conn)
    pairs, queries = count_sql(db_conn, lambda: service.list_topic_fingerprint_pairs(recent_n=5))
    assert len(pairs) == 2
    assert len(queries) == 3, queries
    joined = " ".join(queries)
    assert "ROW_NUMBER() OVER" in joined
    assert "GROUP BY topic_id" in joined
    assert "FROM nodes WHERE id =" not in joined
    fingerprints = {
        fingerprint.topic_id: fingerprint
        for fingerprint in service.list_with_fingerprints(recent_n=5)
    }
    assert fingerprints["t_rich"].fragment_count == 5
    assert fingerprints["t_empty"].fragment_count == 0


def test_single_topic_batch_returns_node_meta_without_extra_topic_read(db_conn):
    """pairs 的 Node 来自唯一一次 list_topics：meta（ended_at）完整且没有再读 nodes。"""
    build_single_topic(db_conn, "t_ended")
    service = TopicService(db_conn)
    pairs, queries = count_sql(db_conn, lambda: service.list_topic_fingerprint_pairs(recent_n=5))
    node, fingerprint = pairs[0]
    assert node.meta == {
        "ended_at": "2026-03-01T00:00:00+00:00",
        "ended_reason": "user_confirmed",
    }
    assert node.name == "已结束话题"
    assert node.type == "topic"
    assert fingerprint.title == "已结束话题"
    assert fingerprint.fragment_count == 2
    assert not any("FROM nodes WHERE id =" in query for query in queries)
