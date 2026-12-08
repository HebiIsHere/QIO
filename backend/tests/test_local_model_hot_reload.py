"""本地语义检索模型的热接（模型下载完成后不重启后端）。

契约（用户在 2026-12-08 决策：做热接，不改「重启应用」）：

1. `reload_embedding()` 只在「模型还没生效」时干活；已经生效再调就是幂等空操作，
   不重建索引、不打乱正在用的后端；
2. 成功时**同一份** backend 必须被所有持有者看到：selector / predictor /
   memory_lifecycle / tool_router / 服务注册表 —— 漏一个就会出现「检索用了向量、
   话题判定还在用 BM25」的混合状态；
3. 模型缺失或加载不起来时保持 BM25（selector 不被打坏），返回 enabled=False 而不是抛错；
4. 工具路由的向量缓存必须被清掉，否则换后端后还在用旧后端的工具向量。

这些用例只用替身 backend（`_build_embedding_backend` 打桩），不加载真模型。
"""

from __future__ import annotations

import sqlite3

import pytest
from fastapi.testclient import TestClient

from agent.api.bus import EventBus
from agent.api.server import create_app
from agent.config import Settings
from agent.services.app import AppContext


class _FakeEmbedding:
    """可观测的召回后端替身：记录每次 index() 拿到的文档 id。"""

    def __init__(self) -> None:
        self.name = "onnx"
        self.model_name = "bge-small-zh-v1.5"
        self.model_identity = "onnx:bge-small-zh-v1.5:fp32:deadbeef"
        self.dims = 8
        self.indexed: list[list[str]] = []

    def available(self) -> bool:
        return True

    def index(self, docs) -> None:
        self.indexed.append([doc.doc_id for doc in docs])

    def upsert(self, doc) -> None:  # pragma: no cover - 热接用例不走增量
        self.indexed.append([doc.doc_id])

    def remove(self, doc_id) -> None:  # pragma: no cover
        return None

    def search(self, query, top_k):  # pragma: no cover - 热接用例不检索
        return []


@pytest.fixture()
def ctx(db_conn: sqlite3.Connection, tmp_path) -> AppContext:
    return AppContext(Settings(data_dir=tmp_path), db_conn, EventBus())


def test_reload_rebinds_every_holder(ctx: AppContext) -> None:
    fake = _FakeEmbedding()
    ctx._build_embedding_backend = lambda: fake  # type: ignore[method-assign]

    result = ctx.reload_embedding()

    assert result["enabled"] is True
    assert result["changed"] is True
    assert ctx.embedding is fake
    assert ctx.selector.recall is fake
    assert ctx.predictor.embedding is fake
    assert ctx.memory_lifecycle.embedding is fake
    assert ctx.tool_router.embedding is fake
    assert ctx.services.resolve("embedding") is fake
    assert fake.indexed, "热接后必须用新后端重建 selector 索引"


def test_reload_is_idempotent_when_already_active(ctx: AppContext) -> None:
    fake = _FakeEmbedding()
    ctx._build_embedding_backend = lambda: fake  # type: ignore[method-assign]
    ctx.reload_embedding()
    calls_after_first = len(fake.indexed)

    second = ctx.reload_embedding()

    assert second["enabled"] is True
    assert second["changed"] is False
    assert len(fake.indexed) == calls_after_first, "已生效时不得重建索引"


def test_reload_keeps_bm25_when_model_missing(ctx: AppContext) -> None:
    ctx._build_embedding_backend = lambda: None  # type: ignore[method-assign]

    result = ctx.reload_embedding()

    assert result["enabled"] is False
    assert result["changed"] is False
    assert ctx.embedding is None
    assert ctx.selector.recall.name == "bm25"
    assert ctx.tool_router.embedding is None


def test_reload_drops_tool_router_vector_cache(ctx: AppContext) -> None:
    fake = _FakeEmbedding()
    ctx._build_embedding_backend = lambda: fake  # type: ignore[method-assign]
    ctx.tool_router._tool_vecs[("old", "text")] = object()

    ctx.reload_embedding()

    assert ctx.tool_router._tool_vecs == {}


def test_status_reports_active_backend(ctx: AppContext) -> None:
    before = ctx.embedding_status()
    assert before["enabled"] is False
    assert before["backend"] == "bm25"

    fake = _FakeEmbedding()
    ctx._build_embedding_backend = lambda: fake  # type: ignore[method-assign]
    ctx.reload_embedding()

    after = ctx.embedding_status()
    assert after["enabled"] is True
    assert after["backend"] == "onnx"
    assert after["model"] == "bge-small-zh-v1.5"
    assert after["dims"] == 8


def test_http_status_and_reload(db_conn: sqlite3.Connection, settings: Settings) -> None:
    from agent.credentials.store import MemoryKeyring

    app = create_app(settings, db_conn)
    app.state.ctx.credentials._kr = MemoryKeyring()
    with TestClient(app) as client:
        status = client.get("/api/local-model/status")
        assert status.status_code == 200
        assert status.json()["enabled"] is False

        fake = _FakeEmbedding()
        app.state.ctx._build_embedding_backend = lambda: fake  # type: ignore[method-assign]
        reloaded = client.post("/api/local-model/reload")
        assert reloaded.status_code == 200
        body = reloaded.json()
        assert body["enabled"] is True
        assert body["changed"] is True

        assert client.get("/api/local-model/status").json()["backend"] == "onnx"
