from __future__ import annotations

import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from agent.api.server import create_app
from agent.config import Settings
from agent.entities.cards import SOURCE_USER, EntityCardCandidate, EntityCardService
from agent.graph.nodes import NodeService
from agent.knowledge.lifecycle import KnowledgeService
from agent.storage.settings import SettingsStore


@pytest.fixture()
def client(db_conn: sqlite3.Connection, settings: Settings):
    from agent.credentials.store import MemoryKeyring

    app = create_app(settings, db_conn)
    app.state.ctx.credentials._kr = MemoryKeyring()
    with TestClient(app) as c:
        yield c


def _status(client) -> dict:
    return client.get("/api/onboarding/status").json()


def _has_content(client) -> bool:
    return _status(client)["has_content"]


def _insert_fragment(conn: sqlite3.Connection, topic_id: str) -> None:
    conn.execute(
        "INSERT INTO fragments (id, topic_id, created_at, summary_version, meta) "
        "VALUES ('frag_r20_b', ?, '2026-01-01T00:00:00+00:00', 0, '{}')",
        (topic_id,),
    )


def _insert_anchor(conn: sqlite3.Connection, topic_id: str) -> None:
    conn.execute(
        "INSERT INTO cursor (id, topic_id, fragment_id, anchor_type, updated_at) "
        "VALUES ('cur_r20_b', ?, NULL, 'active', '2026-01-01T00:00:00+00:00')",
        (topic_id,),
    )


def test_truly_empty_client_counts_as_new(client):
    body = _status(client)
    assert body["has_content"] is False
    assert body["required_setup_complete"] is False
    assert body["can_skip_credential"] is False
    assert body["show_wizard"] is True


def test_user_root_alone_is_not_content(client, db_conn):
    """用户根节点由系统懒创建，本身不代表用户用过任何东西。"""
    NodeService(db_conn).get_or_create_user_root()
    assert _has_content(client) is False
    assert _status(client)["can_skip_credential"] is False


def test_auto_default_topic_is_not_content_and_is_not_mutated(client, db_conn):
    """程序自动补的「默认话题」只是空壳：不能把全新库误判成已有内容。"""
    ctx = client.app.state.ctx
    topic_id = ctx.current_topic()
    node = NodeService(db_conn).get(topic_id)
    assert node is not None
    assert node.meta == {"origin": "system_default"}
    before = (node.name, dict(node.meta), node.updated_at)

    assert _has_content(client) is False
    assert _status(client)["can_skip_credential"] is False

    after = NodeService(db_conn).get(topic_id)
    assert after is not None
    assert (after.name, dict(after.meta), after.updated_at) == before
    assert db_conn.execute("SELECT COUNT(*) AS n FROM nodes").fetchone()["n"] == 1


def test_system_default_topic_with_real_history_counts_as_content(client, db_conn):
    """#3：系统默认话题也可能是沿用了历史的老话题，有真实片段就不是空库。

    回归场景：隔离库没有模型、消息或其他内容，只有一个 origin=system_default 的
    默认话题，但下面已有一条有效历史片段。基线把「来源标记」判断放在历史查询之前
    直接 continue，于是 /api/onboarding/status 错报 has_content=false；同样的片段
    挂到无来源标记的旧话题上却返回 true。
    """
    topic_id = client.app.state.ctx.current_topic()
    node = NodeService(db_conn).get(topic_id)
    assert node is not None
    assert node.meta == {"origin": "system_default"}
    before = (node.name, dict(node.meta), node.updated_at)

    _insert_fragment(db_conn, topic_id)

    body = _status(client)
    # 场景细节：这台机器没有可用模型，判定只能靠「确实用过」的历史
    assert body["has_credential"] is False
    assert body["has_content"] is True
    assert body["can_skip_credential"] is True
    assert body["required_setup_complete"] is True

    # 只读判定：不改写来源标记，也不动节点本身
    after = NodeService(db_conn).get(topic_id)
    assert after is not None
    assert (after.name, dict(after.meta), after.updated_at) == before


def test_system_default_topic_with_only_init_placeholder_is_not_content(client, db_conn):
    """对照：系统默认话题只有初始化占位（无片段/消息/anchor）→ 仍按空库处理。"""
    topic_id = client.app.state.ctx.current_topic()
    # 用户根节点同样由系统懒创建，属于初始化占位
    NodeService(db_conn).get_or_create_user_root()

    for table in ("fragments", "messages", "cursor"):
        assert db_conn.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"] == 0

    body = _status(client)
    assert body["has_content"] is False
    assert body["can_skip_credential"] is False
    assert body["required_setup_complete"] is False
    assert body["show_wizard"] is True
    node = NodeService(db_conn).get(topic_id)
    assert node is not None
    assert node.meta == {"origin": "system_default"}


def test_legacy_isolated_empty_topic_is_not_content_and_stays_untouched(client, db_conn):
    """旧库没有来源标记的孤立空壳：无法判定「用户创建」，按未使用处理。

    处理规则锁死：只读判断，不删除、不改写节点（name/meta/updated_at 原样保留）。
    """
    node = NodeService(db_conn).create_topic("开发 QIO")
    before = (node.name, dict(node.meta), node.updated_at)

    assert _has_content(client) is False
    assert _status(client)["can_skip_credential"] is False

    after = NodeService(db_conn).get(node.id)
    assert after is not None
    assert (after.name, dict(after.meta), after.updated_at) == before
    assert db_conn.execute("SELECT COUNT(*) AS n FROM nodes").fetchone()["n"] == 1


def test_legacy_topic_with_fragment_proves_real_use(client, db_conn):
    """旧库缺来源标记时，有片段（曾聊过/有活动）就是可证实的真实内容。"""
    topic = NodeService(db_conn).create_topic("聊过的话题")
    _insert_fragment(db_conn, topic.id)
    assert _has_content(client) is True
    assert _status(client)["can_skip_credential"] is True


def test_legacy_topic_with_anchor_proves_real_use(client, db_conn):
    topic = NodeService(db_conn).create_topic("锚点话题")
    _insert_anchor(db_conn, topic.id)
    assert _has_content(client) is True


def test_user_marked_topic_counts_even_before_first_message(client, db_conn):
    """新库由用户路径创建的话题带来源标记：即使还没聊过也算真实内容。"""
    NodeService(db_conn).create_topic("用户建的话题", meta={"origin": "user"})
    assert _has_content(client) is True


def test_existing_knowledge_counts_as_content(client, db_conn):
    ks = KnowledgeService(db_conn)
    ks.create(category="general_fact", content="雨天的地铁更挤")
    assert _has_content(client) is True


def test_existing_entity_card_counts_as_content(client, db_conn):
    EntityCardService(db_conn).upsert(
        EntityCardCandidate(name="小舟", kind="person"), source=SOURCE_USER
    )
    assert _has_content(client) is True


def test_done_state_keeps_wizard_closable_without_content(client, db_conn):
    store = SettingsStore(db_conn)
    store.set("onboarding.done", "1")
    store.set("onboarding.wizard_seen", "1")
    store.set("onboarding.welcome_version", client.app.version)
    body = _status(client)
    assert body["done"] is True
    assert body["has_content"] is False
    assert body["can_skip_credential"] is True
    assert body["required_setup_complete"] is True
    assert body["show_wizard"] is False


def test_seen_does_not_permanently_skip_incomplete_first_setup(client, db_conn):
    """wizard_seen=true 但首次必需配置没完成：重启后仍要展开（不能永久跳过）。"""
    client.post("/api/onboarding/seen")
    body = _status(client)
    assert body["wizard_seen"] is True
    assert body["required_setup_complete"] is False
    assert body["show_wizard"] is True


def test_auto_topic_metadata_is_written_to_nodes_meta(client, db_conn):
    topic_id = client.app.state.ctx.current_topic()
    row = db_conn.execute("SELECT meta FROM nodes WHERE id = ?", (topic_id,)).fetchone()
    assert json.loads(row["meta"]) == {"origin": "system_default"}
