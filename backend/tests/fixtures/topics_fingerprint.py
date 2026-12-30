"""话题指纹的**数据等价性夹具**（批量接口 vs 单话题入口 vs A 实测 golden）。

这里只放"造数据"的确定性代码：显式 id / created_at / closed_at / updated_at，
不依赖时钟与 uuid。插入顺序就是 rowid 顺序 —— 同 created_at 的截断次序按 rowid
升序（在 A 上用 probe_tie_order.py 实测过，见 fixtures/topics_fingerprint_golden.json）。

覆盖任务书 §3.1 要求的十类边界：
  无片段 / 只有开放片段 / 新旧交错 / 同时间截断 / 多索引 / 缺索引 /
  已结束话题（meta.ended_at 只影响检索、不影响指纹）/ 关键词同频 /
  空摘要 / 超长摘要。

golden 由 A（a682b826 的干净实现）上的 test 生成脚本
(_qio038-phase1/evidence/backend/generate_topics_golden.py) 跑出来并冻结在
fixtures/topics_fingerprint_golden.json；两个入口都必须逐字段等于它。
"""

from __future__ import annotations

import sqlite3
from dataclasses import asdict

from agent.graph.nodes import NodeService
from agent.graph.topics import TopicFingerprint
from agent.storage.db import transaction

TOPIC = "topic"
CLOSED = "2026-12-01T00:00:00+00:00"

#: 话题定义：id / name / updated_at（互不相同，保证 list_topics 顺序确定）/ meta。
TOPICS: list[tuple[str, str, str, dict]] = [
    ("t_empty", "空话题", "2026-06-10T00:00:00+00:00", {}),
    ("t_open_only", "只有开放片段", "2026-06-09T00:00:00+00:00", {}),
    ("t_interleave", "新旧交错", "2026-06-08T00:00:00+00:00", {}),
    ("t_tie", "同时间截断", "2026-06-07T00:00:00+00:00", {}),
    ("t_multi_idx", "多索引同频", "2026-06-06T00:00:00+00:00", {}),
    ("t_ended", "已结束话题", "2026-06-05T00:00:00+00:00",
     {"ended_at": "2026-03-01T00:00:00+00:00", "ended_reason": "user_confirmed"}),
    ("t_summary", "空摘要与超长摘要", "2026-06-04T00:00:00+00:00", {}),
    ("t_rich", "综合话题", "2026-06-03T00:00:00+00:00", {}),
]

#: 超长摘要：首个非空摘要应被截成前 80 个字符。
LONG_SUMMARY = "超长摘要" + "甲" * 120 + "结尾不该出现"

#: 片段：(id, topic_id, summary, created_at, closed_at|None)。插入顺序 = rowid 顺序。
FRAGMENTS: list[tuple[str, str, str | None, str, str | None]] = [
    # -- t_interleave：新旧交错 + 一个更晚创建的开放片段（活动时间统计含开放片段）
    ("f_il_old1", "t_interleave", "交错最后", "2026-01-01T00:00:00+00:00", CLOSED),
    ("f_il_open", "t_interleave", "开放片段", "2026-06-01T00:00:00+00:00", None),
    ("f_il_new1", "t_interleave", "交错最新", "2026-04-01T00:00:00+00:00", CLOSED),
    ("f_il_old2", "t_interleave", None, "2026-01-02T00:00:00+00:00", CLOSED),
    ("f_il_new2", "t_interleave", "", "2026-03-01T00:00:00+00:00", CLOSED),
    # -- t_tie：6 个已关闭片段同 created_at；没有任何索引行（缺索引仍占名额）
    ("f_tie_a", "t_tie", "摘要-a", "2026-02-02T00:00:00+00:00", CLOSED),
    ("f_tie_b", "t_tie", "摘要-b", "2026-02-02T00:00:00+00:00", CLOSED),
    ("f_tie_c", "t_tie", "摘要-c", "2026-02-02T00:00:00+00:00", CLOSED),
    ("f_tie_d", "t_tie", "摘要-d", "2026-02-02T00:00:00+00:00", CLOSED),
    ("f_tie_e", "t_tie", "摘要-e", "2026-02-02T00:00:00+00:00", CLOSED),
    ("f_tie_f", "t_tie", "摘要-f", "2026-02-02T00:00:00+00:00", CLOSED),
    # -- t_multi_idx：一个片段多行索引 + 一个片段空摘要 + 一个片段缺索引
    ("f_mi_1", "t_multi_idx", "多索引一", "2026-05-05T00:00:00+00:00", CLOSED),
    ("f_mi_2", "t_multi_idx", "", "2026-05-04T00:00:00+00:00", CLOSED),
    ("f_mi_3", "t_multi_idx", None, "2026-05-03T00:00:00+00:00", CLOSED),
    # -- t_ended：已结束话题（meta 里有 ended_at）
    ("f_end_1", "t_ended", "结束前最后一段", "2026-03-02T00:00:00+00:00", CLOSED),
    ("f_end_2", "t_ended", "结束前更早一段", "2026-03-01T00:00:00+00:00", CLOSED),
    # -- t_summary：首个非空摘要超长（应截前 80 字符），其余为 NULL / 空串
    ("f_sum_1", "t_summary", LONG_SUMMARY, "2026-04-04T00:00:00+00:00", CLOSED),
    ("f_sum_2", "t_summary", None, "2026-04-03T00:00:00+00:00", CLOSED),
    ("f_sum_3", "t_summary", "", "2026-04-02T00:00:00+00:00", CLOSED),
    ("f_sum_4", "t_summary", "普通摘要", "2026-04-01T00:00:00+00:00", CLOSED),
    # -- t_rich：7 个已关闭；截断点落在同时间组里（n=1/3/5 都要跨组边界）
    ("f_r_1", "t_rich", None, "2026-07-07T00:00:00+00:00", CLOSED),
    ("f_r_2", "t_rich", "丰富二", "2026-07-07T00:00:00+00:00", CLOSED),
    ("f_r_3", "t_rich", "", "2026-07-06T00:00:00+00:00", CLOSED),
    ("f_r_4", "t_rich", "丰富四", "2026-07-05T00:00:00+00:00", CLOSED),
    ("f_r_5", "t_rich", None, "2026-07-05T00:00:00+00:00", CLOSED),
    ("f_r_6", "t_rich", "", "2026-07-05T00:00:00+00:00", CLOSED),
    ("f_r_7", "t_rich", "丰富七", "2026-07-04T00:00:00+00:00", CLOSED),
    # -- t_open_only：只有开放片段（不得计入 fragment_count / last_activity）。
    # 迁移 12 的部分唯一索引保证「同一话题同时只能有一个开放片段」，所以这里只放一个。
    ("f_op_1", "t_open_only", "还没封存", "2026-05-02T00:00:00+00:00", None),
]

#: 索引行：(id, fragment_id, topic_id, keywords, created_at)。
#: 同一个片段的索引行按插入顺序（rowid 升序）累计关键词。
INDEX_ROWS: list[tuple[str, str, str, list[str], str]] = [
    ("i_il_1", "f_il_new1", "t_interleave", ["甲", "乙"], "2026-04-01T00:00:00+00:00"),
    ("i_il_2", "f_il_new2", "t_interleave", ["甲", "丙"], "2026-03-01T00:00:00+00:00"),
    ("i_il_3", "f_il_old2", "t_interleave", ["乙"], "2026-01-02T00:00:00+00:00"),
    # f_il_old1 故意不建索引行（缺索引）
    ("i_mi_1", "f_mi_1", "t_multi_idx", ["甲", "乙"], "2026-05-05T00:00:00+00:00"),
    ("i_mi_2", "f_mi_1", "t_multi_idx", ["丙", "乙"], "2026-05-05T00:00:00+00:00"),
    ("i_mi_3", "f_mi_1", "t_multi_idx", ["甲", "丙"], "2026-05-05T00:00:00+00:00"),
    ("i_mi_4", "f_mi_2", "t_multi_idx", ["丁", "甲"], "2026-05-04T00:00:00+00:00"),
    # f_mi_3 故意不建索引行（缺索引）
    ("i_end_1", "f_end_1", "t_ended", ["结束语", "收口"], "2026-03-02T00:00:00+00:00"),
    ("i_end_2", "f_end_2", "t_ended", ["结束语"], "2026-03-01T00:00:00+00:00"),
    ("i_sum_1", "f_sum_1", "t_summary", ["长"], "2026-04-04T00:00:00+00:00"),
    ("i_sum_2", "f_sum_4", "t_summary", ["短", "长"], "2026-04-01T00:00:00+00:00"),
    ("i_r_1", "f_r_1", "t_rich", ["同"], "2026-07-07T00:00:00+00:00"),
    ("i_r_2", "f_r_2", "t_rich", ["同", "频"], "2026-07-07T00:00:00+00:00"),
    ("i_r_3", "f_r_3", "t_rich", ["频"], "2026-07-06T00:00:00+00:00"),
    ("i_r_4", "f_r_4", "t_rich", ["同"], "2026-07-05T00:00:00+00:00"),
    ("i_r_7", "f_r_7", "t_rich", ["尾"], "2026-07-04T00:00:00+00:00"),
    # f_r_5 / f_r_6 故意不建索引行（同时间组里的缺索引）
]

#: 与 golden / 测试共用的 recent_n 取值（-1 表示不截断，0 表示全部不取）。
RECENT_N_VALUES: tuple[int, ...] = (-1, 0, 1, 3, 5, 7)

#: golden 里登记的边界覆盖关系（测试据此确认夹具没有漏掉任务书要求的场景）。
EDGE_CASES: dict[str, list[str]] = {
    "no_fragments": ["t_empty"],
    "open_fragments_only": ["t_open_only"],
    "interleaved_open_closed": ["t_interleave"],
    "same_created_at_truncation": ["t_tie", "t_rich"],
    "multiple_index_rows": ["t_multi_idx"],
    "missing_index": ["t_tie", "t_multi_idx", "t_rich", "t_interleave"],
    "ended_topic_meta": ["t_ended"],
    "keyword_frequency_ties": ["t_multi_idx"],
    "empty_summary": ["t_summary", "t_rich", "t_interleave", "t_multi_idx"],
    "long_summary": ["t_summary"],
}


def build_fixture(conn: sqlite3.Connection) -> None:
    """把确定性的夹具数据写进**空**业务表（nodes / fragments / memory_index）。"""
    import json

    # connect() 是 autocommit：逐行写入数十行夹具在 Windows CI 上会放大成秒级 fsync。
    # 这些行同属一份只读夹具，整批包进一个事务不改变内容、顺序或任何断言。
    with transaction(conn):
        for topic_id, name, updated_at, meta in TOPICS:
            conn.execute(
                "INSERT INTO nodes (id, type, name, meta, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (topic_id, TOPIC, name, json.dumps(meta, ensure_ascii=False),
                 "2026-01-01T00:00:00+00:00", updated_at),
            )
        for fragment_id, topic_id, summary, created_at, closed_at in FRAGMENTS:
            conn.execute(
                "INSERT INTO fragments (id, topic_id, summary, created_at, closed_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (fragment_id, topic_id, summary, created_at, closed_at),
            )
        for index_id, fragment_id, topic_id, keywords, created_at in INDEX_ROWS:
            conn.execute(
                "INSERT INTO memory_index (id, fragment_id, topic_id, entity_ids, keywords, "
                "title, token_estimate, created_at) VALUES (?, ?, ?, '[]', ?, NULL, 0, ?)",
                (index_id, fragment_id, topic_id, json.dumps(keywords, ensure_ascii=False), created_at),
            )


def topics_in_list_order(conn: sqlite3.Connection) -> list[str]:
    """nodes.list_topics() 的真实顺序（updated_at DESC），批量接口必须与它一致。"""
    return [node.id for node in NodeService(conn).list_topics()]


def serialize(fingerprint: TopicFingerprint) -> dict:
    """TopicFingerprint 的完整公开字段（逐字段比较用）。"""
    return asdict(fingerprint)
