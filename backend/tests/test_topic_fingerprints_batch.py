"""批量话题指纹：与 A/B 实测 golden 逐字段等价、SQL 次数固定、单话题轻量路径不变。

golden 文件：backend/tests/fixtures/topics_fingerprint_golden.json
  由 clean A/B 实现生成（A..B 之间 backend 目录零差异），生成脚本在仓库外：
  _qio038-phase1/evidence/backend/generate_topics_golden.py

覆盖任务书 §3.1 的十类边界（无片段 / 只有开放片段 / 新旧交错 / 同时间截断 /
多索引 / 缺索引 / 已结束话题 / 关键词同频 / 空摘要 / 超长摘要）与
recent_n ∈ {-1, 0, 1, 3, 5, 7}。两个入口（fingerprint 单话题、批量 pairs / list）
都必须等于 golden —— 这样即使两个入口共享同一个错误实现，也会在这里变红。
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict
from pathlib import Path

import pytest

from agent.graph.topics import TopicFingerprint, TopicService
from fixtures.topics_fingerprint import (
    EDGE_CASES,
    LONG_SUMMARY,
    RECENT_N_VALUES,
    TOPICS,
    build_fixture,
    serialize,
    topics_in_list_order,
)

GOLDEN_PATH = Path(__file__).parent / "fixtures" / "topics_fingerprint_golden.json"
GOLDEN = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))

REQUIRED_EDGE_CASES = {
    "no_fragments",
    "open_fragments_only",
    "interleaved_open_closed",
    "same_created_at_truncation",
    "multiple_index_rows",
    "missing_index",
    "ended_topic_meta",
    "keyword_frequency_ties",
    "empty_summary",
    "long_summary",
}


def _fixture_service(db_conn: sqlite3.Connection) -> TopicService:
    build_fixture(db_conn)
    return TopicService(db_conn)


def _count_sql(db_conn: sqlite3.Connection, func):
    """执行并返回（结果, 实际 SQL 语句列表）。"""
    queries: list[str] = []
    db_conn.set_trace_callback(queries.append)
    try:
        result = func()
    finally:
        db_conn.set_trace_callback(None)
    return result, queries


def test_fixture_and_golden_cover_every_required_edge_case():
    """夹具与 golden 必须登记同一批边界，且 golden 确实来自这份夹具。"""
    assert set(GOLDEN["edge_cases"]) == REQUIRED_EDGE_CASES
    assert GOLDEN["edge_cases"] == EDGE_CASES
    assert GOLDEN["recent_n_values"] == list(RECENT_N_VALUES)
    assert GOLDEN["topics_order"] == [topic[0] for topic in TOPICS]
    assert len(GOLDEN["cases"]) == len(RECENT_N_VALUES)
    topic_ids = {topic[0] for topic in TOPICS}
    for case, covered in GOLDEN["edge_cases"].items():
        assert covered, case
        assert set(covered) <= topic_ids, (case, covered)
    # A 上实测：同 created_at 截断的真实行序 = rowid 升序（新旧实现都按它对齐）
    diagnostics = GOLDEN["diagnostics"]
    assert diagnostics["tie_order_matches_rowid_asc"] is True
    assert diagnostics["tie_observed"] == diagnostics["tie_rowid_asc"]
    assert len(LONG_SUMMARY) > 80


@pytest.mark.parametrize("recent_n", RECENT_N_VALUES)
def test_both_entries_match_clean_baseline_golden(db_conn, recent_n: int):
    service = _fixture_service(db_conn)
    order = topics_in_list_order(db_conn)
    assert order == GOLDEN["topics_order"]

    single = [serialize(service.fingerprint(topic_id, recent_n=recent_n)) for topic_id in order]
    pairs = service.list_topic_fingerprint_pairs(recent_n=recent_n)
    batch = [serialize(fingerprint) for _, fingerprint in pairs]
    projected = [serialize(fingerprint) for fingerprint in service.list_with_fingerprints(recent_n=recent_n)]

    case = GOLDEN["cases"][str(recent_n)]
    assert single == case["single"]
    assert batch == case["batch"]
    assert projected == case["batch"]
    assert [node.id for node, _ in pairs] == order
    assert batch == single
    for fingerprint in service.list_with_fingerprints(recent_n=recent_n):
        assert isinstance(fingerprint, TopicFingerprint)


@pytest.mark.parametrize("recent_n", RECENT_N_VALUES)
def test_batch_sql_count_is_constant(db_conn, recent_n: int):
    """批量入口固定 3 条 SQL，与话题数 / recent_n 无关，且不逐话题 get_topic。"""
    service = _fixture_service(db_conn)
    pairs, queries = _count_sql(
        db_conn, lambda: service.list_topic_fingerprint_pairs(recent_n=recent_n)
    )
    assert len(pairs) == len(TOPICS)
    assert len(queries) == 3, queries
    # 1) 话题列表（一次） 2) 片段活动时间 3) 窗口排名 + 索引关联
    assert sum(1 for query in queries if "FROM nodes WHERE type = 'topic'" in query) == 1
    assert sum(1 for query in queries if "GROUP BY topic_id" in query) == 1
    assert sum(1 for query in queries if "ROW_NUMBER() OVER" in query) == 1
    assert not any("FROM nodes WHERE id =" in query for query in queries)

    _, list_queries = _count_sql(
        db_conn, lambda: service.list_with_fingerprints(recent_n=recent_n)
    )
    assert len(list_queries) == 3, list_queries


def test_empty_database_returns_empty_list(db_conn):
    """空库直接返回空列表：只读一次话题表，不跑窗口/活动时间查询。"""
    service = TopicService(db_conn)
    pairs, queries = _count_sql(db_conn, service.list_topic_fingerprint_pairs)
    assert pairs == []
    assert len(queries) == 1, queries
    fingerprints, list_queries = _count_sql(db_conn, service.list_with_fingerprints)
    assert fingerprints == []
    assert len(list_queries) == 1, list_queries


def test_single_topic_path_stays_light(db_conn):
    """单话题入口不反查全库：1 次 get_topic + 1 次片段 SQL + 每片段索引 SQL。"""
    service = _fixture_service(db_conn)
    fingerprint, queries = _count_sql(
        db_conn, lambda: service.fingerprint("t_multi_idx", recent_n=5)
    )
    assert fingerprint.fragment_count == 3
    # 1 get_topic + 1 片段 + 3 片段索引 + 1 活动时间
    assert len(queries) == 6, queries
    assert sum(1 for query in queries if "FROM nodes WHERE id =" in query) == 1
    assert not any("FROM nodes WHERE type = 'topic'" in query for query in queries)
    assert not any("ROW_NUMBER" in query for query in queries)
    assert not any("GROUP BY topic_id" in query for query in queries)

    # 只有开放片段：没有选中的已关闭片段，所以连活动时间都不查
    open_fingerprint, open_queries = _count_sql(
        db_conn, lambda: service.fingerprint("t_open_only", recent_n=5)
    )
    assert open_fingerprint.fragment_count == 0
    assert open_fingerprint.last_activity is None
    assert len(open_queries) == 2, open_queries

    # 再塞 40 个话题，单话题路径的 SQL 次数不得变化（没有全库扫描 / 逐话题读取）
    for index in range(40):
        db_conn.execute(
            "INSERT INTO nodes (id, type, name, meta, created_at, updated_at) "
            "VALUES (?, 'topic', ?, '{}', '2026-01-01T00:00:00+00:00', ?)",
            (f"t_bulk_{index}", f"批量话题{index}", f"2026-01-{index % 28 + 1:02d}T00:00:00+00:00"),
        )
    _, queries_after_bulk = _count_sql(
        db_conn, lambda: service.fingerprint("t_multi_idx", recent_n=5)
    )
    assert len(queries_after_bulk) == len(queries), queries_after_bulk


def test_single_topic_semantics_at_boundaries(db_conn):
    """语义断言（独立于 golden）：空话题 / 开放片段 / 同时间截断 / 同频 / 超长摘要。"""
    service = _fixture_service(db_conn)
    by_topic = {
        fingerprint.topic_id: fingerprint
        for fingerprint in service.list_with_fingerprints(recent_n=5)
    }

    empty = by_topic["t_empty"]
    assert (empty.title, empty.fragment_count, empty.keywords) == ("空话题", 0, [])
    assert empty.last_activity is None and empty.summary_preview is None

    open_only = by_topic["t_open_only"]
    assert open_only.fragment_count == 0 and open_only.last_activity is None

    # 活动时间统计包含开放片段（t_interleave 有一条 2026-06-01 的开放片段）
    interleaved = by_topic["t_interleave"]
    assert interleaved.last_activity == "2026-06-01T00:00:00+00:00"
    assert interleaved.summary_preview == "交错最新"

    # 同 created_at 截断：实测为 rowid 升序（先插入的先生效），而不是摘要最小的
    tie = by_topic["t_tie"]
    assert tie.fragment_count == 5
    assert tie.summary_preview == "摘要-a"
    assert tie.last_activity == "2026-02-02T00:00:00+00:00"

    # 多索引 + 同频：计数器按首次出现顺序排，乙先于丙
    multi = by_topic["t_multi_idx"]
    assert multi.fragment_count == 3
    assert multi.keywords == ["甲", "乙", "丙", "丁"]
    assert multi.summary_preview == "多索引一"

    # 超长摘要只取前 80 个字符
    summary = by_topic["t_summary"]
    assert summary.summary_preview == LONG_SUMMARY[:80]
    assert len(summary.summary_preview or "") == 80

    # 已结束话题的 meta 不影响指纹字段，只随 Node 交给检索侧
    ended = by_topic["t_ended"]
    assert ended.title == "已结束话题"
    assert ended.fragment_count == 2

    # recent_n=0 表示一条都不取；负值表示不截断（夹具里最多 7 条，故与 7 等价）
    zero = {fingerprint.topic_id: fingerprint for fingerprint in service.list_with_fingerprints(recent_n=0)}
    for fingerprint in zero.values():
        assert fingerprint.fragment_count == 0
        assert fingerprint.keywords == []
        assert fingerprint.summary_preview is None
        assert fingerprint.last_activity is None
    all_rows = {fingerprint.topic_id: fingerprint for fingerprint in service.list_with_fingerprints(recent_n=-1)}
    seven = {fingerprint.topic_id: fingerprint for fingerprint in service.list_with_fingerprints(recent_n=7)}
    assert {key: asdict(value) for key, value in all_rows.items()} == {
        key: asdict(value) for key, value in seven.items()
    }
    for fingerprint in all_rows.values():
        assert fingerprint.fragment_count <= 7


def test_pairs_expose_node_meta_without_extra_topic_reads(db_conn):
    """pairs 返回的 Node 带 meta（ended_at），检索侧不必再逐条 get_topic。"""
    service = _fixture_service(db_conn)
    pairs = service.list_topic_fingerprint_pairs(recent_n=5)
    nodes = {node.id: node for node, _ in pairs}
    assert set(nodes) == {topic[0] for topic in TOPICS}
    assert nodes["t_ended"].meta == {"ended_at": "2026-03-01T00:00:00+00:00", "ended_reason": "user_confirmed"}
    assert nodes["t_empty"].meta == {}
    for node, _ in pairs:
        assert node.type == "topic"


def test_list_with_fingerprints_is_only_a_projection(db_conn):
    service = _fixture_service(db_conn)
    pairs = service.list_topic_fingerprint_pairs(recent_n=3)
    projected = service.list_with_fingerprints(recent_n=3)
    assert projected == [fingerprint for _, fingerprint in pairs]
    assert [item.topic_id for item in projected] == [node.id for node, _ in pairs]
