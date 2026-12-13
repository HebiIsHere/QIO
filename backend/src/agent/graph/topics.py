"""Topic service: fingerprints for cross-session first-hop retrieval.

A fingerprint aggregates the closed fragments of a topic (titles and
keywords from the mechanical index) so retrieval can hop to the right
topic before scanning within it.

Two entries share one aggregation rule:

* fingerprint(topic_id, recent_n) — one topic, for callers that already hold
  a topic id. It stays light: one node read, one fragment read and one index
  read per selected fragment; it never lists the whole topic table.
* list_topic_fingerprint_pairs(recent_n) — the batch entry used by
  retrieval / prediction. It reads the topic list once, the fragment activity
  once and the ranked closed fragments of all topics in one window query, so
  the SQL count does not grow with the number of topics (3 statements, no
  matter how many topics there are). list_with_fingerprints only projects the
  fingerprints out of it.

Tie order: closed fragments are ordered by created_at DESC, rowid ASC on both
paths. The old single-topic SQL had no explicit tie order; on the accepted
baseline (a682b826) same-created_at truncation was measured to return rows in
rowid order, so this tie-break keeps the observed behaviour and makes both
entries deterministic (measurement: fixtures/topics_fingerprint_golden.json
diagnostics + _qio038-phase1/evidence/backend/probe_tie_order_A.json).
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from dataclasses import dataclass

from agent.graph.nodes import Node, NodeService

#: 单话题：最近 N 条已关闭片段（保留 A 上实测的同 created_at 次序 rowid 升序）。
_SINGLE_CLOSED_FRAGMENTS_SQL = (
    "SELECT id, summary FROM fragments WHERE topic_id = ? AND closed_at IS NOT NULL "
    "ORDER BY created_at DESC, rowid ASC LIMIT ?"
)

#: 单话题：某个片段的全部索引行（同一片段内按 rowid 升序累计关键词，
#: 这也是旧实现无显式 ORDER BY 时实测到的行序）。
_SINGLE_FRAGMENT_KEYWORDS_SQL = (
    "SELECT keywords FROM memory_index WHERE fragment_id = ? ORDER BY rowid"
)

#: 批量：每个话题的片段活动时间（含开放片段；指纹只在选中了已关闭片段时才使用）。
_ACTIVITY_BY_TOPIC_SQL = (
    "SELECT topic_id, MAX(created_at) AS last_activity FROM fragments GROUP BY topic_id"
)

#: 批量：先在已关闭片段里按话题截取最近 N 条，再 LEFT JOIN 索引。
#: 不能反过来（先连索引再 LIMIT 会按索引行截断）；也不要构造每话题 ID 的 IN 列表。
#: pos 的排序与单话题入口逐字一致（created_at DESC, rowid ASC）。
_RANKED_FRAGMENTS_SQL = (
    "WITH ranked AS ("
    "  SELECT topic_id, id, summary,"
    "         ROW_NUMBER() OVER ("
    "           PARTITION BY topic_id ORDER BY created_at DESC, rowid ASC"
    "         ) AS pos"
    "  FROM fragments WHERE closed_at IS NOT NULL"
    ") "
    "SELECT r.topic_id, r.id, r.summary, m.keywords "
    "FROM ranked r LEFT JOIN memory_index m ON m.fragment_id = r.id "
    "WHERE ? < 0 OR r.pos <= ? "
    "ORDER BY r.topic_id, r.pos, m.rowid"
)


@dataclass(frozen=True)
class TopicFingerprint:
    topic_id: str
    title: str
    keywords: list[str]
    fragment_count: int
    last_activity: str | None
    summary_preview: str | None


class TopicService:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn
        self.nodes = NodeService(conn)

    def fingerprint(self, topic_id: str, recent_n: int = 5) -> TopicFingerprint:
        node = self.nodes.get_topic(topic_id)
        title = node.name if node is not None else topic_id
        fragments = self.conn.execute(
            _SINGLE_CLOSED_FRAGMENTS_SQL, (topic_id, recent_n)
        ).fetchall()
        keyword_lists: list[list[list[str]]] = []
        for fragment in fragments:
            rows = self.conn.execute(
                _SINGLE_FRAGMENT_KEYWORDS_SQL, (fragment["id"],)
            ).fetchall()
            keyword_lists.append([json.loads(row["keywords"] or "[]") for row in rows])
        last_activity = self._last_activity(topic_id) if fragments else None
        return self._assemble(
            topic_id,
            title,
            [(fragment["summary"], lists) for fragment, lists in zip(fragments, keyword_lists)],
            last_activity,
        )

    def list_topic_fingerprint_pairs(
        self, recent_n: int = 5
    ) -> list[tuple[Node, TopicFingerprint]]:
        """一次读取的全部话题指纹（顺序与 nodes.list_topics() 完全一致，含空话题）。

        SQL 固定 3 条（空库 1 条）：话题列表 / 片段活动时间 / 窗口排名 + 索引关联。
        单话题的 meta（例如 ended_at）随 Node 一起返回，调用方无需逐条 get_topic()。
        """
        topics = self.nodes.list_topics()
        if not topics:
            return []
        activity = self._activity_by_topic()
        rows = self.conn.execute(
            _RANKED_FRAGMENTS_SQL, (recent_n, recent_n)
        ).fetchall()
        rows_by_topic: dict[str, list[sqlite3.Row]] = {}
        for row in rows:
            rows_by_topic.setdefault(row["topic_id"], []).append(row)
        pairs: list[tuple[Node, TopicFingerprint]] = []
        for node in topics:
            topic_rows = rows_by_topic.get(node.id, [])
            pairs.append(
                (
                    node,
                    self._assemble(
                        node.id,
                        node.name,
                        self._fragments_from_ranked_rows(topic_rows),
                        activity.get(node.id) if topic_rows else None,
                    ),
                )
            )
        return pairs

    def list_with_fingerprints(self, recent_n: int = 5) -> list[TopicFingerprint]:
        return [fingerprint for _, fingerprint in self.list_topic_fingerprint_pairs(recent_n)]

    def _last_activity(self, topic_id: str) -> str | None:
        row = self.conn.execute(
            "SELECT MAX(created_at) AS m FROM fragments WHERE topic_id = ?", (topic_id,)
        ).fetchone()
        return row["m"] if row else None

    def _activity_by_topic(self) -> dict[str, str | None]:
        rows = self.conn.execute(_ACTIVITY_BY_TOPIC_SQL).fetchall()
        return {row["topic_id"]: row["last_activity"] for row in rows}

    @staticmethod
    def _fragments_from_ranked_rows(
        rows: list[sqlite3.Row],
    ) -> list[tuple[str | None, list[list[str]]]]:
        """把窗口查询的行按（话题内唯一的）片段归组，保持 pos 升序。

        缺索引的片段在 LEFT JOIN 里只有一行 keywords IS NULL，仍然占一个名额；
        同一片段的多行索引按 ORDER BY ... m.rowid 的顺序累计关键词。
        """
        fragments: list[tuple[str | None, list[list[str]]]] = []
        last_id: str | None = None
        for row in rows:
            if last_id is None or row["id"] != last_id:
                fragments.append((row["summary"], []))
                last_id = row["id"]
            if row["keywords"]:
                fragments[-1][1].append(json.loads(row["keywords"] or "[]"))
        return fragments

    @staticmethod
    def _assemble(
        topic_id: str,
        title: str,
        fragments: list[tuple[str | None, list[list[str]]]],
        last_activity: str | None,
    ) -> TopicFingerprint:
        """单话题与批量共用的拼装规则（防两个入口各写一份而彼此相等却都错）。

        * Counter 按片段顺序、片段内索引行顺序累计关键词，
          most_common(10) 因此也与旧实现同频次序一致；
        * 摘要取首个非空摘要的前 80 个字符；
        * fragment_count 是本次选中的已关闭片段数，缺索引的片段照样计数。
        """
        keyword_counter: Counter[str] = Counter()
        preview: str | None = None
        for summary, keyword_lists in fragments:
            if preview is None and summary:
                preview = summary[:80]
            for keywords in keyword_lists:
                keyword_counter.update(keywords)
        return TopicFingerprint(
            topic_id=topic_id,
            title=title,
            keywords=[keyword for keyword, _ in keyword_counter.most_common(10)],
            fragment_count=len(fragments),
            last_activity=last_activity,
            summary_preview=preview,
        )
