"""Selector: combines the rule layer with the best available recall backend.

Startup self-check picks the tier: remote embeddings (if configured) >
ONNX quantized embeddings (if importable and model present) > BM25
(always available). Rerank stays off by default.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Callable

from agent.selector.base import IndexedDoc, MemoryCandidate, RecallBackend
from agent.selector.bm25 import BM25Backend
from agent.selector.rules import QueryContext, compute_signals
from agent.selector.tokenize import tokenize

logger = logging.getLogger(__name__)

RerankFn = Callable[[list[MemoryCandidate], str], list[MemoryCandidate]]


class Selector:
    def __init__(
        self,
        recall: RecallBackend | None = None,
        rerank: RerankFn | None = None,
        fallback_recall: RecallBackend | None = None,
    ) -> None:
        self.recall = recall or BM25Backend()
        self.rerank = rerank
        self.fallback_recall = fallback_recall
        self._docs: list[IndexedDoc] = []
        self._titles: dict[str, str] = {}
        self._token_estimates: dict[str, int] = {}
        self._created_at: dict[str, str | None] = {}
        self._texts: dict[str, str] = {}

    # -- indexing ---------------------------------------------------------

    def load(
        self,
        docs: list[IndexedDoc],
        titles: dict[str, str] | None = None,
        token_estimates: dict[str, int] | None = None,
    ) -> None:
        """Feed documents from the memory index; rebuilds the recall index."""
        self._docs = list(docs)
        self._titles = titles or {}
        self._token_estimates = token_estimates or {}
        self._created_at = {d.doc_id: d.created_at for d in self._docs}
        self._texts = {d.doc_id: d.text for d in self._docs}
        if self.recall.available():
            self.recall.index(self._docs)
            logger.info(
                "selector: recall backend '%s' indexed %d docs",
                self.recall.name,
                len(self._docs),
            )
        elif self.fallback_recall is not None and self.fallback_recall.available():
            self.fallback_recall.index(self._docs)
            logger.info(
                "selector: recall '%s' unavailable; fallback '%s' indexed %d docs",
                self.recall.name,
                self.fallback_recall.name,
                len(self._docs),
            )
        else:
            logger.warning(
                "selector: recall backend '%s' unavailable; rule layer only",
                self.recall.name,
            )

    def swap_recall(self, backend: RecallBackend) -> int:
        """换召回后端，并立刻用当前文档集重建它的索引（模型热接用）。

        为什么用现有的 `_docs` 而不是回数据库重读：Selector 的文档集本来就是增量
        维护的（upsert / remove 都同步维护 `_docs`），热接发生在运行期；重读整表只会
        多一次全量扫描，而两边不一致时以 Selector 当前文档为准，下一次索引变更还会对齐。

        返回交给新后端的文档条数（后端不可用时 0，保留原后端以外的状态不动）。
        """
        self.recall = backend
        if not backend.available():
            logger.warning(
                "selector: recall swapped to '%s', but it is unavailable", backend.name
            )
            return 0
        backend.index(self._docs)
        logger.info(
            "selector: recall swapped to '%s' with %d docs", backend.name, len(self._docs)
        )
        return len(self._docs)

    # -- 增量更新 ---------------------------------------------------------
    #
    # 每关闭 / 新增一个 Fragment 都全量重建索引，会让单次新增的成本随历史条数
    # 线性增长。这里只处理变化的那一条；不支持增量的后端由 `_apply` 回退到
    # 全量重建 —— 正确性永远优先，性能是后端能力决定的。

    def upsert(
        self, doc: IndexedDoc, *, title: str = "", token_estimate: int = 0
    ) -> None:
        replaced = False
        for i, existing in enumerate(self._docs):
            if existing.doc_id == doc.doc_id:
                self._docs[i] = doc
                replaced = True
                break
        if not replaced:
            self._docs.append(doc)
        self._titles[doc.doc_id] = title
        self._token_estimates[doc.doc_id] = token_estimate
        self._created_at[doc.doc_id] = doc.created_at
        self._texts[doc.doc_id] = doc.text
        self._apply(lambda backend: backend.upsert(doc))

    def remove(self, doc_id: str) -> None:
        self._docs = [d for d in self._docs if d.doc_id != doc_id]
        self._titles.pop(doc_id, None)
        self._token_estimates.pop(doc_id, None)
        self._created_at.pop(doc_id, None)
        self._texts.pop(doc_id, None)
        self._apply(lambda backend: backend.remove(doc_id))

    def _active_recall(self) -> RecallBackend | None:
        """当前真正生效的召回后端（与 `select` 的选择逻辑保持一致）。"""
        recall = self.recall
        if (
            not recall.available()
            and self.fallback_recall is not None
            and self.fallback_recall.available()
        ):
            recall = self.fallback_recall
        return recall if recall.available() else None

    def _apply(self, op) -> None:
        backend = self._active_recall()
        if backend is None:
            return
        if getattr(backend, "supports_incremental", False):
            op(backend)
            return
        # 后端不支持增量：保持正确性，退化为全量重建
        backend.index(self._docs)

    def text_of(self, doc_id: str) -> str | None:
        return self._texts.get(doc_id)

    def created_at(self, doc_id: str) -> str | None:
        return self._created_at.get(doc_id)

    @property
    def backend_name(self) -> str:
        return self.recall.name if self.recall.available() else "rules-only"

    # -- selection --------------------------------------------------------

    def select(
        self,
        query: str,
        *,
        top_k: int = 5,
        anchor_topic_id: str | None = None,
        entity_names: list[str] | None = None,
        now: datetime | None = None,
    ) -> list[MemoryCandidate]:
        """按查询选出**候选**（只按底层相关度）。

        这里不做任何业务加权，也不因为奖励分提前截断候选池 —— 截断是候选池的
        职责（top_k），业务排序是 agent/services/retrieval.py 的唯一入口。
        规则层的分项（anchor / entity / keyword / recency）随候选一起带出去，
        由那一个入口按参数决定用不用、用多重。

        `now` 用于规则层的时效项：默认取当前时间；调用方也可以钉住它，
        让「同一份索引、同一时刻」的两次排序逐位可比（测试与评测需要这个确定性）。
        """
        ctx = QueryContext(
            query=query,
            anchor_topic_id=anchor_topic_id,
            entity_names=entity_names,
            now=now,
        )
        scored: dict[str, list] = {}

        recall = self.recall
        if not recall.available() and self.fallback_recall is not None and self.fallback_recall.available():
            recall = self.fallback_recall
        if recall.available():
            for hit in recall.search(query, top_k=top_k * 3):
                entry = scored.setdefault(hit.doc_id, [0.0, set()])
                entry[0] += hit.score
                entry[1].add(hit.source)
        else:
            # 没有召回后端时的降级路径：用词项重合度当**相关度**（不是业务奖励），
            # 这样候选之间仍有可比的原始分，统一排序才有意义。
            query_tokens = set(tokenize(query))
            lower_entities = {e.lower() for e in (entity_names or [])}
            for doc in self._docs:
                overlap = len(query_tokens & set(doc.keywords)) / (len(query_tokens) or 1)
                entity_hit = bool(lower_entities and set(doc.entity_ids) & lower_entities)
                anchor_hit = bool(anchor_topic_id and doc.topic_id == anchor_topic_id)
                if overlap or entity_hit or anchor_hit:
                    scored.setdefault(doc.doc_id, [0.0, set()])[0] += overlap

        candidates: list[MemoryCandidate] = []
        for doc in self._docs:
            if doc.doc_id not in scored:
                continue
            base, source_set = scored[doc.doc_id]
            candidates.append(
                MemoryCandidate(
                    doc_id=doc.doc_id,
                    score=base,
                    sources=tuple(source_set),
                    topic_id=doc.topic_id,
                    title=self._titles.get(doc.doc_id),
                    token_estimate=self._token_estimates.get(doc.doc_id, 0),
                    signals=compute_signals(doc, ctx),
                )
            )

        candidates.sort(key=lambda c: (-c.score, c.doc_id))
        candidates = candidates[:top_k]
        if self.rerank is not None and candidates:
            candidates = self.rerank(candidates, query)
        return candidates
