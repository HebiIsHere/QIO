# -*- coding: utf-8 -*-
"""检索指纹批量加载：功能等价、按需读取、单次复用与新鲜度护栏。

背景（QIO 0.3.8 第一阶段 3.3）：旧 Retriever.search() 每次都会
list_with_fingerprints() —— 每个话题一条 nodes.get_topic() 再外加若干条指纹查询。
默认配置 affinity_weight == 0 且跨话题开关全关时，这份数据没有任何消费者。
本文件锁定优化后的契约：

1. 默认配置下，专供亲和评分/候选生成的指纹读取为 0 次（含 SQL trace 计数）；
2. 各配置组合下文档 ID、顺序、分数、来源、预览、片段 id、话题归属与基线逐位一致
   （基线由 A/B（a682b826 / 659cf471，retrieval.py 相同）上的同一矩阵生成，
   见 fixtures/retrieval_batch_golden.json）；
3. 一次 search 内只在真的需要时批量读一次，推断提示 / 改写 / 亲和评分共用；
4. 显式 topic_hints 少量时不为改写去读全库；已结束话题不加亲和但仍可召回；
5. 不跨轮缓存：库改了，下一次查询必须看到最新数据；
6. 预判（TopicPredictor）通过批量入口自动受益，且保留缓存/缺失/取消/降级语义。
"""

from __future__ import annotations

import json
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from agent.graph.topics import TopicFingerprint, TopicService
from agent.selector.base import MemoryCandidate
from agent.services.params import CROSS_TOPIC
from agent.services.retrieval import RetrievalConfig, Retriever
from agent.storage.db import transaction

GOLDEN_PATH = Path(__file__).parent / "fixtures" / "retrieval_batch_golden.json"

#: 固定时钟：时间衰减样本不能依赖「今天」。
FROZEN_NOW = datetime(2026, 6, 1, 12, 0, 0, tzinfo=timezone.utc)

#: 真实批量入口是否已就绪（子智能体 2 的 topics.py 提交 merge 之前为 False）。
HAS_BATCH_API = hasattr(TopicService, "list_topic_fingerprint_pairs")
needs_batch_api = pytest.mark.skipif(
    not HAS_BATCH_API,
    reason="等待 s2 的 TopicService.list_topic_fingerprint_pairs（merge 后自动执行）",
)

QUERY = "清淡 饮食 索引 结构 偏好"


class _FrozenDatetime(datetime):
    @classmethod
    def now(cls, tz=None):  # noqa: D102 - 与 datetime.now 同签名
        if tz is None:
            return FROZEN_NOW.replace(tzinfo=None)
        return FROZEN_NOW.astimezone(tz)


@contextmanager
def frozen_retrieval_clock():
    """把 retrieval 模块里的 datetime.now 钉死在 FROZEN_NOW。"""
    from agent.services import retrieval as retrieval_module

    previous = retrieval_module.datetime
    retrieval_module.datetime = _FrozenDatetime
    try:
        yield
    finally:
        retrieval_module.datetime = previous


def _iso(days_ago: float) -> str:
    return (FROZEN_NOW - timedelta(days=days_ago)).isoformat()


# ---------------------------------------------------------------------------
# 场景数据：5 个话题（其中 t_ended 已结束、t_empty 无关键词）+ 8 条候选记忆
# ---------------------------------------------------------------------------

_TOPIC_ROWS = [
    # topic_id, name, meta, updated_at（越靠前越新，与 list_topics 顺序一致）
    ("t_diet", "饮食偏好", {}, _iso(0.0)),
    ("t_sql", "数据库设计", {}, _iso(0.1)),
    ("t_fit", "健身计划", {}, _iso(0.2)),
    ("t_ended", "旧话题", {"ended_at": _iso(3.0), "ended_reason": "user_confirmed"}, _iso(0.3)),
    ("t_empty", "空话题", {}, _iso(0.4)),
]

_FRAGMENT_ROWS = [
    # fragment_id, topic_id, summary, created_at, closed?, source_fragment_id
    ("f_diet_1", "t_diet", "用户偏好清淡饮食", _iso(10.0), True, None),
    ("f_diet_2", "t_diet", "清单记录", _iso(2.0), True, None),
    ("f_diet_cur", "t_diet", None, _iso(0.04), False, "f_diet_1"),
    ("f_sql_1", "t_sql", "SQLite 索引结构设计", _iso(20.0), True, None),
    ("f_sql_2", "t_sql", "sqlite 备忘", _iso(5.0), True, None),
    ("f_fit_1", "t_fit", "每周三次健身跑步", _iso(400.0), True, None),
    ("f_ended_1", "t_ended", "旧话题里的清淡记忆", _iso(40.0), True, None),
    ("f_empty_1", "t_empty", "空话题的一页", _iso(6.0), True, None),
]

_INDEX_ROWS = [
    # id（同时也是候选 doc_id）, fragment_id, topic_id, keywords, title, tokens, created_at
    ("idx_diet_1", "f_diet_1", "t_diet", ["清淡", "饮食"], "饮食偏好", 42, _iso(0.5)),
    ("idx_diet_2", "f_diet_2", "t_diet", ["清单"], "清淡清单", 18, _iso(2.0)),
    ("idx_sql_1", "f_sql_1", "t_sql", ["索引", "结构"], "数据库设计", 30, _iso(1.0)),
    ("idx_sql_2", "f_sql_2", "t_sql", ["sqlite"], "sqlite 备忘", 12, _iso(5.0)),
    ("idx_fit_1", "f_fit_1", "t_fit", ["健身", "跑步"], "健身计划", 25, _iso(400.0)),
    ("idx_ended_1", "f_ended_1", "t_ended", ["清淡", "旧事"], "旧话题", 20, _iso(3.0)),
    ("idx_empty_1", "f_empty_1", "t_empty", [], "空话题", 8, _iso(6.0)),
]

#: 候选列表按相关度降序；故意让 t_ended 里有高相关候选（验证「仍可召回」）。
_CANDIDATE_ROWS = [
    # doc_id, score, topic_id, sources, signals, title
    ("idx_diet_1", 1.0, "t_diet", ("bm25",), {"anchor": 1.0}, "饮食偏好"),
    ("idx_diet_2", 0.9, "t_diet", ("bm25",), {"keyword": 0.5, "recency": 1.0}, "清淡清单"),
    ("idx_sql_1", 0.85, "t_sql", ("bm25", "vector"), {}, "数据库设计"),
    ("idx_fit_1", 0.8, "t_fit", ("bm25",), {}, "健身计划"),
    ("idx_ended_1", 0.75, "t_ended", ("bm25",), {}, "旧话题"),
    ("idx_empty_1", 0.7, "t_empty", ("bm25",), {}, "空话题"),
    ("idx_untracked", 0.6, None, ("bm25",), {}, "无索引行"),
    ("idx_sql_2", 0.5, "t_sql", ("bm25",), {}, "sqlite 备忘"),
]

_CREATED_AT = {row[0]: row[6] for row in _INDEX_ROWS}
_TEXTS = {row[0]: row[4] for row in _INDEX_ROWS}


def seed_retrieval_db(conn) -> None:
    """写入 5 个话题、8 个片段、7 条索引（含 1 个开放片段用于关系链）。"""
    # connect() 是 autocommit：20 多个用例各自逐行写二十多行夹具，在 Windows CI 上
    # 会放大成秒级 fsync。这些行同属一个只读夹具，整批包进一个事务不改变内容或断言。
    with transaction(conn):
        conn.execute(
            "INSERT INTO nodes (id, type, name, created_at, updated_at) VALUES ('root', 'user', '用户', ?, ?)",
            (_iso(100.0), _iso(0.0)),
        )
        for topic_id, name, meta, updated_at in _TOPIC_ROWS:
            conn.execute(
                "INSERT INTO nodes (id, type, name, meta, created_at, updated_at) VALUES (?, 'topic', ?, ?, ?, ?)",
                (topic_id, name, json.dumps(meta, ensure_ascii=False), _iso(50.0), updated_at),
            )
        for fragment_id, topic_id, summary, created_at, closed, source in _FRAGMENT_ROWS:
            conn.execute(
                "INSERT INTO fragments (id, topic_id, summary, created_at, closed_at, source_fragment_id) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (fragment_id, topic_id, summary, created_at, created_at if closed else None, source),
            )
        for index_id, fragment_id, topic_id, keywords, title, tokens, created_at in _INDEX_ROWS:
            conn.execute(
                "INSERT INTO memory_index (id, fragment_id, topic_id, entity_ids, keywords, title, "
                "token_estimate, created_at) VALUES (?, ?, ?, '[]', ?, ?, ?, ?)",
                (
                    index_id,
                    fragment_id,
                    topic_id,
                    json.dumps(keywords, ensure_ascii=False),
                    title,
                    tokens,
                    created_at,
                ),
            )
        # 关系扩展需要「当前锚点片段」：t_diet 的开放片段挂在 f_diet_1 之后。
        from agent.graph.anchors import AnchorService

        AnchorService(conn).set_active("t_diet", "f_diet_cur")


# ---------------------------------------------------------------------------
# 话题服务替身：同样的数据分别用「批量入口」和「旧投影 + 单话题入口」暴露，
# 并记录每条路径被调用的次数（优化前后的调用次数对比就是这个报告的核心证据）。
# ---------------------------------------------------------------------------


class _SceneNodes:
    def __init__(self, owner) -> None:
        self._owner = owner

    def get_topic(self, topic_id):
        self._owner.get_topic_calls += 1
        for node, _fingerprint in self._owner.entries:
            if node.id == topic_id:
                return node
        return None


class _FakeNode:
    """只保留 retrieval 实际读取的字段，避免依赖 NodeService。"""

    def __init__(self, topic_id: str, meta: dict) -> None:
        self.id = topic_id
        self.type = "topic"
        self.name = topic_id
        self.meta = meta


class SceneTopics:
    """同时实现批量入口和旧投影入口的假话题服务（验证新路径 vs 旧路径等价）。"""

    def __init__(self, entries) -> None:
        # entries: [(node, TopicFingerprint)]，顺序 = updated_at DESC
        self.entries = list(entries)
        self.batch_calls = 0
        self.list_calls = 0
        self.get_topic_calls = 0
        self.fingerprint_calls: list[str] = []
        self.nodes = _SceneNodes(self)

    def list_topic_fingerprint_pairs(self, recent_n: int = 5):
        self.batch_calls += 1
        return list(self.entries)

    def list_with_fingerprints(self, recent_n: int = 5):
        self.list_calls += 1
        return [fingerprint for _node, fingerprint in self.entries]

    def fingerprint(self, topic_id: str, recent_n: int = 5) -> TopicFingerprint:
        self.fingerprint_calls.append(topic_id)
        for _node, fingerprint in self.entries:
            if fingerprint.topic_id == topic_id:
                return fingerprint
        raise ValueError(topic_id)


class LegacyTopics:
    """只有旧投影入口的替身（单话题入口 / 服务替身兼容性）。"""

    def __init__(self, entries) -> None:
        self.entries = list(entries)
        self.list_calls = 0
        self.get_topic_calls = 0
        self.fingerprint_calls: list[str] = []
        self.nodes = _SceneNodes(self)

    def list_with_fingerprints(self, recent_n: int = 5):
        self.list_calls += 1
        return [fingerprint for _node, fingerprint in self.entries]

    def fingerprint(self, topic_id: str, recent_n: int = 5) -> TopicFingerprint:
        self.fingerprint_calls.append(topic_id)
        for _node, fingerprint in self.entries:
            if fingerprint.topic_id == topic_id:
                return fingerprint
        raise ValueError(topic_id)


class SceneSelector:
    """确定性候选替身：记录主召回/扩展实际使用的查询文本。"""

    recall = None

    def __init__(self, candidates: list[MemoryCandidate]) -> None:
        self.candidates = list(candidates)
        self.queries: list[list] = []

    def select(self, query, *, top_k=5, anchor_topic_id=None, entity_names=None):
        self.queries.append([query, int(top_k), anchor_topic_id])
        return list(self.candidates)[: max(0, int(top_k))]

    def created_at(self, doc_id: str):
        return _CREATED_AT.get(doc_id)

    def text_of(self, doc_id: str):
        return _TEXTS.get(doc_id)


def scene_entries(conn) -> list:
    """用真实 TopicService 生成指纹数据（替身只负责暴露，不伪造算法）。"""
    service = TopicService(conn)
    entries = []
    for node in service.nodes.list_topics():
        entries.append((_FakeNode(node.id, dict(node.meta)), service.fingerprint(node.id)))
    return entries


def scene_candidates() -> list[MemoryCandidate]:
    return [
        MemoryCandidate(
            doc_id=doc_id,
            score=score,
            sources=sources,
            topic_id=topic_id,
            title=title,
            token_estimate=10,
            signals=dict(signals),
        )
        for doc_id, score, topic_id, sources, signals, title in _CANDIDATE_ROWS
    ]


# ---------------------------------------------------------------------------
# 对照矩阵：基线 golden 由干净实现（A/B，retrieval.py 未改）生成。
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Case:
    name: str
    config: dict | None = None
    cross: dict | None = None
    search: dict | None = None
    empty_candidates: bool = False

    def config_kwargs(self) -> dict:
        return dict(self.config or {})

    def cross_kwargs(self) -> dict:
        return dict(self.cross or {})

    def search_kwargs(self) -> dict:
        return dict(self.search or {})


_CASES = [
    _Case("default", search={"top_k": 3}),
    _Case("default_anchor", search={"top_k": 3, "anchor_topic_id": "t_diet"}),
    _Case("affinity_035", config={"affinity_weight": 0.35}, search={"top_k": 3}),
    _Case(
        "affinity_035_anchor",
        config={"affinity_weight": 0.35},
        search={"top_k": 3, "anchor_topic_id": "t_diet"},
    ),
    _Case("rewrite_only", cross={"rewrite_enabled": True}, search={"top_k": 3}),
    _Case(
        "rewrite_explicit_hints",
        cross={"rewrite_enabled": True},
        search={"top_k": 3, "topic_hints": ["t_sql"]},
    ),
    _Case("expand_only", cross={"expand_enabled": True}, search={"top_k": 3}),
    _Case(
        "expand_explicit_hints",
        cross={"expand_enabled": True},
        search={"top_k": 3, "topic_hints": ["t_diet", "t_fit"]},
    ),
    _Case(
        "relation_only",
        cross={"relation_enabled": True},
        search={"top_k": 3, "anchor_topic_id": "t_diet"},
    ),
    _Case(
        "all_on_affinity",
        config={"affinity_weight": 0.35},
        cross={"rewrite_enabled": True, "expand_enabled": True, "relation_enabled": True},
        search={"top_k": 3, "anchor_topic_id": "t_diet"},
    ),
    _Case("recency_fixed_clock", config={"recency_weight": 1.0}, search={"top_k": 3}),
    _Case("empty_candidates", empty_candidates=True, search={"top_k": 3}),
    _Case(
        "rewrite_affinity_explicit_hints",
        config={"affinity_weight": 0.35},
        cross={"rewrite_enabled": True},
        search={"top_k": 3, "topic_hints": ["t_sql"]},
    ),
    _Case(
        "expand_relation_affinity",
        config={"affinity_weight": 0.35},
        cross={"expand_enabled": True, "relation_enabled": True},
        search={"top_k": 3, "anchor_topic_id": "t_diet"},
    ),
]


def _hit_dict(hit) -> dict:
    return {
        "doc_id": hit.doc_id,
        "topic_id": hit.topic_id,
        "title": hit.title,
        "preview": hit.preview,
        "score": hit.score,
        "sources": list(hit.sources),
        "token_estimate": hit.token_estimate,
        "created_at": hit.created_at,
        "fragment_id": hit.fragment_id,
    }


def run_matrix(conn, entries=None) -> dict:
    """跑完整对照矩阵。

    返回每个配置下的命中（golden 比较用）、召回查询（等价性证据）和调用次数
    （优化前后对比用；golden 不比较次数，因为优化本来就改它）。
    """
    entries = entries if entries is not None else scene_entries(conn)
    out: dict = {}
    with frozen_retrieval_clock():
        for case in _CASES:
            topics = SceneTopics(entries)
            selector = SceneSelector([] if case.empty_candidates else scene_candidates())
            config = RetrievalConfig(**case.config_kwargs())
            cross = replace(CROSS_TOPIC, **case.cross_kwargs())
            retriever = Retriever(selector, topics, config=config, conn=conn, cross_topic=cross)
            hits = retriever.search(QUERY, **case.search_kwargs())
            out[case.name] = {
                "hits": [_hit_dict(hit) for hit in hits],
                "queries": [list(query) for query in selector.queries],
                "counters": {
                    "batch_calls": topics.batch_calls,
                    "list_calls": topics.list_calls,
                    "get_topic_calls": topics.get_topic_calls,
                    "fingerprint_calls": list(topics.fingerprint_calls),
                },
            }
    return out


def comparable_matrix(conn, entries=None) -> dict:
    """去掉调用次数后的矩阵（优化前/后必须逐位一致的部分）。"""
    matrix = run_matrix(conn, entries=entries)
    return {
        name: {"hits": payload["hits"], "queries": payload["queries"]}
        for name, payload in matrix.items()
    }


def _fingerprint_sql(statements: list[str]) -> list[str]:
    """指纹读取一定会碰 nodes（meta）或 fragments（closed fragments）。"""
    return [
        sql
        for sql in statements
        if "from nodes" in sql.lower() or "from fragments" in sql.lower()
    ]


# ---------------------------------------------------------------------------
# 测试
# ---------------------------------------------------------------------------


def test_matrix_matches_baseline_golden(db_conn):
    """优化前（干净实现）生成的 golden：ID/顺序/分数/来源/预览/片段/话题全一致。"""
    seed_retrieval_db(db_conn)
    golden = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))
    actual = comparable_matrix(db_conn)
    assert actual == golden, "指纹按需加载后检索结果必须与基线逐位一致"


def test_zero_affinity_default_reads_no_fingerprints(db_conn):
    """默认配置：纯为亲和评分/候选生成的指纹读取为 0（按实例 config 判断）。"""
    topics = SceneTopics(scene_entries(db_conn))
    retriever = Retriever(SceneSelector(scene_candidates()), topics, conn=db_conn)
    assert RetrievalConfig().affinity_weight == 0.0
    retriever.search(QUERY, top_k=3)
    assert topics.batch_calls == 0
    assert topics.list_calls == 0
    assert topics.get_topic_calls == 0
    assert topics.fingerprint_calls == []


def test_zero_affinity_default_with_empty_candidates_reads_no_fingerprints(db_conn):
    topics = SceneTopics(scene_entries(db_conn))
    retriever = Retriever(SceneSelector([]), topics, conn=db_conn)
    assert retriever.search(QUERY, top_k=3) == []
    assert topics.batch_calls == 0
    assert topics.list_calls == 0
    assert topics.get_topic_calls == 0


def test_candidate_generation_loads_once_but_affinity_default_stays_zero(db_conn):
    """启用改写且确实需要推断提示时允许读一次；默认亲和权重下不再为评分读。"""
    seed_retrieval_db(db_conn)
    topics = SceneTopics(scene_entries(db_conn))
    selector = SceneSelector(scene_candidates())
    retriever = Retriever(
        selector,
        topics,
        conn=db_conn,
        cross_topic=replace(CROSS_TOPIC, rewrite_enabled=True),
    )
    hits = retriever.search(QUERY, top_k=3)
    assert hits, "改写后仍应有命中"
    assert topics.batch_calls == 1, "推断候选话题只读一次"
    assert topics.fingerprint_calls == [], "批量映射已就绪时改写应复用，不再逐话题读"
    assert topics.get_topic_calls == 0
    assert len(selector.queries) == 1


@pytest.mark.parametrize(
    "cross_kwargs",
    [{"rewrite_enabled": True}, {"expand_enabled": True}],
    ids=["rewrite_only", "expand_only"],
)
def test_rewrite_or_expand_reads_fingerprints_once(db_conn, cross_kwargs):
    """只 rewrite / 只 expand：推断候选话题各只读一次。"""
    seed_retrieval_db(db_conn)
    topics = SceneTopics(scene_entries(db_conn))
    retriever = Retriever(
        SceneSelector(scene_candidates()),
        topics,
        conn=db_conn,
        cross_topic=replace(CROSS_TOPIC, **cross_kwargs),
    )
    retriever.search(QUERY, top_k=3)
    assert topics.batch_calls == 1
    assert topics.get_topic_calls == 0
    assert topics.fingerprint_calls == []


def test_explicit_hints_do_not_force_full_library_read(db_conn):
    """少量显式提示：改写走单话题入口，不读全库；扩展用提示话题。"""
    seed_retrieval_db(db_conn)
    topics = SceneTopics(scene_entries(db_conn))
    selector = SceneSelector(scene_candidates())
    retriever = Retriever(
        selector,
        topics,
        conn=db_conn,
        cross_topic=replace(CROSS_TOPIC, rewrite_enabled=True, expand_enabled=True),
    )
    retriever.search(QUERY, top_k=3, topic_hints=["t_sql"])
    assert topics.batch_calls == 0, "只有少量显式提示时不要为了改写强制读全库"
    assert topics.get_topic_calls == 0
    assert topics.fingerprint_calls == ["t_sql"], "改写只读显式提示的指纹（单话题入口）"
    effective_query = selector.queries[0][0]
    assert effective_query.startswith(QUERY)
    assert "sqlite" in effective_query, "改写应补上 t_sql 指纹关键词"


def test_nonzero_affinity_reads_once_and_reuses_original_query_scores(db_conn):
    """亲和权重非 0：一次批量读取，改写/扩展与评分共用同一份原始 query 分数。"""
    seed_retrieval_db(db_conn)
    topics = SceneTopics(scene_entries(db_conn))
    selector = SceneSelector(scene_candidates())
    retriever = Retriever(
        selector,
        topics,
        config=RetrievalConfig(affinity_weight=0.35),
        conn=db_conn,
        cross_topic=replace(CROSS_TOPIC, rewrite_enabled=True, expand_enabled=True),
    )
    hits = retriever.search(QUERY, top_k=3)
    assert hits
    assert topics.batch_calls == 1, "候选推断 + 亲和评分必须共用一次批量读取"
    assert topics.fingerprint_calls == [], "改写复用已加载的批量映射"
    assert topics.get_topic_calls == 0
    scores = retriever._fingerprint_scores(QUERY)
    assert "t_diet" in scores and "t_sql" in scores
    assert "t_ended" not in scores
    assert scores == retriever._fingerprint_scores(QUERY)
    assert topics.batch_calls == 3, "直接调用每次新建批量源；跨查询不缓存"


def test_fingerprint_scores_memoizes_empty_result_per_search():
    """区分「还没算」与「算过但为空」：空结果不会导致重复读取。"""
    entries = [
        (_FakeNode("t_diet", {}), TopicFingerprint("t_diet", "饮食", ["清淡"], 1, None, None)),
    ]
    from agent.services.retrieval import _FingerprintBatch

    topics = SceneTopics(entries)
    retriever = Retriever(SceneSelector([]), topics)
    batch = _FingerprintBatch(topics)
    with frozen_retrieval_clock():
        assert retriever._fingerprint_scores("zzzz 9999", batch) == {}
        assert topics.batch_calls == 1
        assert retriever._fingerprint_scores("zzzz 9999", batch) == {}
        assert topics.batch_calls == 1, "空结果也必须记住，不能重复读"
        assert retriever._fingerprint_scores("清淡 饮食", batch) != {}
        assert topics.batch_calls == 1, "同一份批量映射继续复用"
        fresh = _FingerprintBatch(topics)
        assert retriever._fingerprint_scores("清淡 饮食", fresh) != {}
        assert topics.batch_calls == 2, "下一次查询用一份新的批量源（不跨轮缓存）"


def test_ended_topic_has_no_affinity_but_is_still_recalled(db_conn):
    """已结束话题不加亲和分，但它的记忆照样能被召回。"""
    seed_retrieval_db(db_conn)
    topics = SceneTopics(scene_entries(db_conn))
    selector = SceneSelector(
        [
            MemoryCandidate(
                doc_id="idx_ended_1",
                score=1.0,
                sources=("bm25",),
                topic_id="t_ended",
                title="旧话题",
                signals={"keyword": 0.5},
            )
        ]
    )
    retriever = Retriever(
        selector,
        topics,
        config=RetrievalConfig(affinity_weight=0.35),
        conn=db_conn,
    )
    scores = retriever._fingerprint_scores("清淡 旧事")
    assert "t_ended" not in scores
    hits = retriever.search("清淡 旧事", top_k=3)
    assert [hit.doc_id for hit in hits] == ["idx_ended_1"]
    # 若结束话题仍拿亲和分，分数会多出 0.35 * 1.0。
    assert hits[0].score == pytest.approx(1.0 * 1.0 + 0.25 * 0.5, abs=1e-12)


def test_legacy_service_double_still_works_and_matches_batch_path(db_conn):
    """服务替身兼容：没有批量入口时退回旧投影 + 单话题入口，结果不变。"""
    seed_retrieval_db(db_conn)
    entries = scene_entries(db_conn)
    batch_topics = SceneTopics(entries)
    legacy_topics = LegacyTopics(entries)
    config = RetrievalConfig(affinity_weight=0.35)
    cross = replace(CROSS_TOPIC, expand_enabled=True, rewrite_enabled=True)
    with frozen_retrieval_clock():
        batch_selector = SceneSelector(scene_candidates())
        legacy_selector = SceneSelector(scene_candidates())
        batch_hits = Retriever(
            batch_selector, batch_topics, config=config, conn=db_conn, cross_topic=cross
        ).search(QUERY, top_k=3)
        legacy_hits = Retriever(
            legacy_selector, legacy_topics, config=config, conn=db_conn, cross_topic=cross
        ).search(QUERY, top_k=3)
    assert [_hit_dict(hit) for hit in legacy_hits] == [_hit_dict(hit) for hit in batch_hits]
    assert legacy_selector.queries == batch_selector.queries
    assert legacy_topics.list_calls == 1, "旧替身路径仍走原来的投影入口"
    assert legacy_topics.get_topic_calls > 0, "旧替身没有批量入口时用单话题入口判断已结束"


# ---------------------------------------------------------------------------
# 生产路径（真实 TopicService）—— 需要 s2 的批量接口先 merge 进来
# ---------------------------------------------------------------------------


class CountingTopicService(TopicService):
    """真实 TopicService + 三条路径的调用计数。"""

    def __init__(self, conn) -> None:
        super().__init__(conn)
        self.batch_calls = 0
        self.list_calls = 0
        self.get_topic_calls = 0
        self.fingerprint_calls: list[str] = []
        original_get_topic = self.nodes.get_topic

        def counted_get_topic(topic_id):
            self.get_topic_calls += 1
            return original_get_topic(topic_id)

        self.nodes.get_topic = counted_get_topic  # type: ignore[method-assign]

    def list_topic_fingerprint_pairs(self, recent_n: int = 5):
        self.batch_calls += 1
        return super().list_topic_fingerprint_pairs(recent_n=recent_n)

    def list_with_fingerprints(self, recent_n: int = 5):
        self.list_calls += 1
        return super().list_with_fingerprints(recent_n=recent_n)

    def fingerprint(self, topic_id: str, recent_n: int = 5) -> TopicFingerprint:
        self.fingerprint_calls.append(topic_id)
        return super().fingerprint(topic_id, recent_n=recent_n)


@needs_batch_api
def test_production_search_uses_one_batch_query_and_no_per_topic_lookup(db_conn):
    seed_retrieval_db(db_conn)
    topics = CountingTopicService(db_conn)
    selector = SceneSelector(scene_candidates())
    retriever = Retriever(
        selector,
        topics,
        config=RetrievalConfig(affinity_weight=0.35),
        conn=db_conn,
        cross_topic=replace(CROSS_TOPIC, rewrite_enabled=True, expand_enabled=True),
    )
    retriever.search(QUERY, top_k=3)
    assert topics.batch_calls == 1
    assert topics.list_calls == 0, "生产 search 不得退回逐话题投影"
    assert topics.get_topic_calls == 0, "生产 search 不得逐条 nodes.get_topic()"
    assert topics.fingerprint_calls == []


@needs_batch_api
def test_production_default_search_reads_no_fingerprints(db_conn):
    seed_retrieval_db(db_conn)
    topics = CountingTopicService(db_conn)
    retriever = Retriever(SceneSelector(scene_candidates()), topics, conn=db_conn)
    retriever.search(QUERY, top_k=3)
    assert (topics.batch_calls, topics.list_calls, topics.get_topic_calls) == (0, 0, 0)
    assert topics.fingerprint_calls == []


@needs_batch_api
def test_default_search_emits_zero_fingerprint_sql(db_conn):
    """SQL trace：默认配置的 search 一条 nodes/fragments 查询都没有。"""
    seed_retrieval_db(db_conn)
    topics = CountingTopicService(db_conn)
    retriever = Retriever(SceneSelector(scene_candidates()), topics, conn=db_conn)
    statements: list[str] = []
    db_conn.set_trace_callback(statements.append)
    try:
        hits = retriever.search(QUERY, top_k=3)
    finally:
        db_conn.set_trace_callback(None)
    assert hits
    assert topics.batch_calls == 0
    assert _fingerprint_sql(statements) == [], f"默认检索不应读指纹: {statements}"


@needs_batch_api
def test_affinity_search_reads_each_fingerprint_table_once(db_conn):
    """SQL trace：亲和评分的一次批量读取 = nodes 一条 + fragments 一条（不随话题数增长）。"""
    seed_retrieval_db(db_conn)
    topics = CountingTopicService(db_conn)
    retriever = Retriever(
        SceneSelector(scene_candidates()),
        topics,
        config=RetrievalConfig(affinity_weight=0.35),
        conn=db_conn,
    )
    statements: list[str] = []
    db_conn.set_trace_callback(statements.append)
    try:
        retriever.search(QUERY, top_k=3)
    finally:
        db_conn.set_trace_callback(None)
    fingerprint_sql = _fingerprint_sql(statements)
    lowered = [sql.lower() for sql in fingerprint_sql]
    # s2 批量入口固定 3 条：话题列表 / 片段活动时间 / 窗口排名 + 索引关联。
    assert len(fingerprint_sql) == 3, fingerprint_sql
    assert sum("from nodes" in sql for sql in lowered) == 1
    assert sum("from fragments" in sql for sql in lowered) == 2


@needs_batch_api
def test_production_results_match_legacy_manual_fingerprint_computation(db_conn):
    """真实批量数据的评分与「旧的逐话题手工计算」完全一致（含已结束过滤）。"""
    seed_retrieval_db(db_conn)
    topics = CountingTopicService(db_conn)
    retriever = Retriever(SceneSelector(scene_candidates()), topics, conn=db_conn)
    scores = retriever._fingerprint_scores(QUERY)
    from agent.selector.tokenize import tokenize

    tokens = set(tokenize(QUERY))
    expected: dict[str, float] = {}
    for fingerprint in topics.list_with_fingerprints():
        node = topics.nodes.get_topic(fingerprint.topic_id)
        if node is not None and node.meta.get("ended_at"):
            continue
        overlap = tokens & set(fingerprint.keywords)
        if overlap:
            expected[fingerprint.topic_id] = len(overlap) / len(tokens)
    assert scores == expected
    assert "t_ended" not in scores


@needs_batch_api
def test_freshness_after_edit_close_end_resume_and_delete(db_conn):
    """不跨轮缓存：编辑、片段关闭、结束、恢复、删除后，下一次查询看到最新数据。"""
    seed_retrieval_db(db_conn)
    topics = CountingTopicService(db_conn)
    retriever = Retriever(SceneSelector(scene_candidates()), topics, conn=db_conn)
    reads = 0

    def scores(query: str) -> dict:
        nonlocal reads
        reads += 1
        result = retriever._fingerprint_scores(query)
        assert topics.batch_calls == reads, "每次查询各读一次，不跨轮缓存"
        return result

    assert "t_diet" in scores("清淡")
    # 1) 片段关闭：t_sql 没有开放片段，先建一条开放的（同话题只能有一个开放片段）：
    #    开放片段的关键词不进入指纹，关闭后下一次查询必须看到。
    db_conn.execute(
        "INSERT INTO fragments (id, topic_id, summary, created_at, closed_at) "
        "VALUES ('f_sql_live', 't_sql', '更新后的结构', ?, NULL)",
        (_iso(0.01),),
    )
    db_conn.execute(
        "INSERT INTO memory_index (id, fragment_id, topic_id, entity_ids, keywords, title, "
        "token_estimate, created_at) VALUES ('idx_sql_live', 'f_sql_live', 't_sql', '[]', "
        "?, '忌口', 5, ?)",
        (json.dumps(["忌口"], ensure_ascii=False), _iso(0.01)),
    )
    db_conn.commit()
    assert "t_sql" not in scores("忌口"), "开放片段不应进入指纹"
    db_conn.execute(
        "UPDATE fragments SET closed_at = ? WHERE id = 'f_sql_live'", (_iso(0.01),)
    )
    db_conn.commit()
    assert "t_sql" in scores("忌口"), "片段关闭后下一次查询必须看到"
    # 2) 编辑：改索引关键词后旧词消失、新词生效。
    db_conn.execute(
        "UPDATE memory_index SET keywords = ? WHERE id = 'idx_sql_live'",
        (json.dumps(["素食"], ensure_ascii=False),),
    )
    db_conn.commit()
    assert "t_sql" not in scores("忌口")
    assert "t_sql" in scores("素食")
    # 3) 结束：已结束话题不再加亲和；4) 恢复：重新参与。
    assert "t_diet" in scores("清淡")
    db_conn.execute(
        "UPDATE nodes SET meta = ? WHERE id = 't_diet'",
        (json.dumps({"ended_at": _iso(0.0)}),),
    )
    db_conn.commit()
    assert "t_diet" not in scores("清淡"), "已结束话题不加亲和"
    db_conn.execute("UPDATE nodes SET meta = '{}' WHERE id = 't_diet'")
    db_conn.commit()
    assert "t_diet" in scores("清淡"), "恢复后下一次查询必须重新参与"
    # 5) 删除：索引行与片段都没了，关键词不再命中。
    db_conn.execute("DELETE FROM memory_index WHERE id = 'idx_sql_live'")
    db_conn.execute("DELETE FROM fragments WHERE id = 'f_sql_live'")
    db_conn.commit()
    assert "t_sql" not in scores("素食")


@needs_batch_api
def test_search_effective_query_sees_fingerprint_changes_next_round(db_conn):
    """改写查询也必须看到上一轮之后的库变更（search 内部不缓存）。"""
    seed_retrieval_db(db_conn)
    topics = CountingTopicService(db_conn)
    selector = SceneSelector(scene_candidates())
    retriever = Retriever(
        selector,
        topics,
        conn=db_conn,
        cross_topic=replace(CROSS_TOPIC, rewrite_enabled=True),
    )
    query = "索引 结构"
    retriever.search(query, top_k=3)
    first = selector.queries[0][0]
    assert "清单" not in first and "sqlite" in first
    db_conn.execute(
        "INSERT INTO fragments (id, topic_id, summary, created_at, closed_at) "
        "VALUES ('f_sql_new', 't_sql', '新片段', ?, ?)",
        (_iso(0.0), _iso(0.0)),
    )
    db_conn.execute(
        "INSERT INTO memory_index (id, fragment_id, topic_id, entity_ids, keywords, title, "
        "token_estimate, created_at) VALUES ('idx_sql_new', 'f_sql_new', 't_sql', '[]', "
        "?, '触发器', 5, ?)",
        (json.dumps(["触发器"], ensure_ascii=False), _iso(0.0)),
    )
    db_conn.commit()
    retriever.search(query, top_k=3)
    second = selector.queries[1][0]
    assert "触发器" in second, "下一次 search 必须用上最新的指纹关键词"
    assert topics.batch_calls == 2


# ---------------------------------------------------------------------------
# 预判（predict.py）的批量受益与既有语义：缓存命中 / 缺失 / 取消 / 降级
# ---------------------------------------------------------------------------


class _FakeEmbedding:
    """确定性假 embedding：记录写回，支持 topic_vectors 批量命中。"""

    def __init__(self, cached: dict | None = None, embed_result=None) -> None:
        self.cached = dict(cached or {})
        self.embed_result = embed_result
        self.embedded_texts: list[list[str]] = []
        self.saved_topic_vectors: list[list[str]] | None = None

    def available(self) -> bool:
        return True

    def topic_vectors(self, topic_ids):
        return {topic_id: self.cached[topic_id] for topic_id in topic_ids if topic_id in self.cached}

    def embed_texts(self, texts):
        self.embedded_texts.append(list(texts))
        if self.embed_result is not None:
            return self.embed_result
        import numpy as np

        return np.ones((len(texts), 4), dtype=np.float32)

    def save_topic_vectors(self, topic_ids, vectors) -> None:
        self.saved_topic_vectors = list(topic_ids)


def _predictor(db_conn, embedding, topics=None):
    from agent.services.predict import TopicPredictor

    return TopicPredictor(db_conn, embedding, topics or TopicService(db_conn))


def test_predictor_cached_vector_is_reused_and_only_missing_are_saved(db_conn):
    seed_retrieval_db(db_conn)
    import numpy as np

    embedding = _FakeEmbedding(cached={"t_diet": np.ones(4, dtype=np.float32)})
    predictor = _predictor(db_conn, embedding)
    plan = predictor.plan_prediction("饮食 清淡")
    assert plan is not None
    assert "t_diet" in plan.cached_vectors
    assert "t_diet" not in plan.missing_topic_texts
    assert set(plan.missing_topic_texts) == {"t_sql", "t_fit", "t_ended", "t_empty"}
    result = predictor.finish_prediction(plan, predictor.compute_embedding(plan))
    assert result.backend_used == "onnx"
    assert embedding.saved_topic_vectors == ["t_sql", "t_fit", "t_ended", "t_empty"]


def test_predictor_missing_vectors_are_all_planned(db_conn):
    seed_retrieval_db(db_conn)
    embedding = _FakeEmbedding()
    plan = _predictor(db_conn, embedding).plan_prediction("饮食 清淡")
    assert plan is not None
    assert plan.cached_vectors == {}
    assert set(plan.missing_topic_texts) == {"t_diet", "t_sql", "t_fit", "t_ended", "t_empty"}
    assert "饮食偏好" in plan.missing_topic_texts["t_diet"]


def test_predictor_cancelled_commit_does_not_save_vectors(db_conn):
    seed_retrieval_db(db_conn)
    embedding = _FakeEmbedding()
    predictor = _predictor(db_conn, embedding)
    plan = predictor.plan_prediction("饮食 清淡")
    assert plan is not None
    embedded = predictor.compute_embedding(plan)
    result = predictor.finish_prediction(plan, embedded, commit=False)
    assert result.backend_used == "onnx"
    assert embedding.saved_topic_vectors is None, "这一轮已取消：只算不写"


def test_predictor_embedding_failure_degrades_to_rules(db_conn):
    seed_retrieval_db(db_conn)
    import numpy as np

    # 只返回查询向量（数量不足），与「拿不到话题向量」等价 → 退回规则层。
    embedding = _FakeEmbedding(embed_result=np.ones((1, 4), dtype=np.float32))
    predictor = _predictor(db_conn, embedding)
    plan = predictor.plan_prediction("饮食 清淡 索引")
    assert plan is not None
    result = predictor.finish_prediction(plan, predictor.compute_embedding(plan))
    assert result.backend_used == "rules"
    assert embedding.saved_topic_vectors is None


@needs_batch_api
def test_predictor_plan_uses_one_batch_call(db_conn):
    """预判通过批量入口自动受益：plan_prediction 只读一次，不再逐话题。"""
    seed_retrieval_db(db_conn)
    topics = CountingTopicService(db_conn)
    predictor = _predictor(db_conn, _FakeEmbedding(), topics)
    plan = predictor.plan_prediction("饮食 清淡")
    assert plan is not None
    assert topics.batch_calls == 1
    assert topics.list_calls == 1, "predict 仍走 list_with_fingerprints 投影入口，底层批量一次"
    assert topics.get_topic_calls == 0
