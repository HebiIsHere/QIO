from __future__ import annotations

import sqlite3

import pytest
from fastapi.testclient import TestClient

from agent.api.server import create_app
from agent.config import Settings
from agent.entities.cards import EntityCardService
from agent.graph.nodes import NodeService
from agent.knowledge.lifecycle import KnowledgeService


@pytest.fixture()
def client(db_conn: sqlite3.Connection, settings: Settings):
    from agent.credentials.store import MemoryKeyring

    app = create_app(settings, db_conn)
    app.state.ctx.credentials._kr = MemoryKeyring()
    with TestClient(app) as c:
        # 首次设置提交前必须先有可用模型（#3 服务端门禁）；这里用 fake 验证
        # 建一把可用凭据，不联网、不依赖真实 Key。
        created = c.post(
            "/api/credentials",
            json={
                "secret": "sk-abcdefghijklmnopqrstuvwxyz0123456789",
                "provider": "deepseek",
                "endpoint": "https://api.deepseek.com/v1",
                "default_model": "deepseek-v4-flash",
            },
        )
        assert created.json()["verify"]["ok"] is True
        yield c


def _payload(**overrides) -> dict:
    base = {
        "name": "祠莎",
        "background": "学生",
        "current_focus": "开发 QIO",
        "interests": ["agent 记忆问题"],
        "familiarity": "刚入门",
        "limits": {"dont_do": "不要自动动用外部工具", "how_to_talk": "先讲逻辑再给代码"},
        "preferences": [
            {"kind": "verbosity", "value": "简洁", "scope": {"type": "global"}},
            {"kind": "explanation", "value": "先讲逻辑再给代码", "scope": {"type": "topic", "topic_title": "开发 QIO"}},
        ],
        "goals": ["把 QIO 的记忆问题做完"],
        "inferred": [],
    }
    base.update(overrides)
    return base


def _active(conn: sqlite3.Connection, category: str | None = None):
    ks = KnowledgeService(conn)
    return [i for i in ks.list_items(category=category) if i.state.value == "active"]


def test_submit_attaches_profile_to_the_user_anchor(client, db_conn):
    # 「有没有内容」要在建出任何节点之前看：建了「你」这个锚点之后就算有内容了
    assert client.get("/api/onboarding/status").json()["has_content"] is False
    user_node_id = NodeService(db_conn).get_or_create_user_root().id

    body = client.post("/api/onboarding/submit", json=_payload()).json()
    assert body["self_card_id"]

    rows = _active(db_conn, "user_profile")
    assert rows, "画像知识应当被写下来"
    for item in rows:
        if "·仅" in item.content:
            # 只在某个话题里生效的偏好：挂在那个话题上，而不是全局
            continue
        assert item.node_ids == [user_node_id], f"{item.content} 没有挂到「你」上"

    contents = " ".join(item.content for item in rows)
    assert "祠莎" in contents and "学生" in contents and "开发 QIO" in contents


def test_submit_goal_becomes_knowledge_and_topic(client, db_conn):
    client.post("/api/onboarding/submit", json=_payload())

    goals = _active(db_conn, "goal")
    assert any("把 QIO 的记忆问题做完" in g.content for g in goals)
    topic_names = {t.name for t in NodeService(db_conn).list_topics()}
    assert "把 QIO 的记忆问题做完" in topic_names


def test_submit_preference_scope_picks_the_right_anchor(client, db_conn):
    user_node_id = NodeService(db_conn).get_or_create_user_root().id
    client.post("/api/onboarding/submit", json=_payload())

    rows = _active(db_conn, "user_profile")
    topic = next(t for t in NodeService(db_conn).list_topics() if t.name == "开发 QIO")
    global_pref = next(i for i in rows if i.content.startswith("偏好（详略）"))
    topic_pref = next(i for i in rows if i.content.startswith("偏好（解释方式·仅开发 QIO）"))
    assert global_pref.node_ids == [user_node_id]
    assert topic_pref.node_ids == [topic.id]


def test_inferred_knowledge_waits_for_confirmation(client, db_conn):
    client.post(
        "/api/onboarding/submit",
        json=_payload(inferred=[{"content": "用户可能在做记忆相关的研究", "category": "user_profile"}]),
    )
    ks = KnowledgeService(db_conn)
    pending = [i for i in ks.list_items(category="user_profile") if i.state.value == "pending_review"]
    assert len(pending) == 1
    assert pending[0].provenance.get("inferred") is True


def test_submit_is_idempotent(client, db_conn):
    client.post("/api/onboarding/submit", json=_payload())
    first = len(_active(db_conn))
    first_topics = len(NodeService(db_conn).list_topics())

    client.post("/api/onboarding/submit", json=_payload())
    assert len(_active(db_conn)) == first
    assert len(NodeService(db_conn).list_topics()) == first_topics


def test_current_focus_can_be_submitted_as_ended(client, db_conn):
    client.post("/api/onboarding/submit", json=_payload(current_focus_ended=True))
    rows = _active(db_conn, "user_profile")
    focus = next(i for i in rows if i.content.startswith("最近在做："))
    assert focus.provenance.get("ended_at")


def test_rename_keeps_a_single_self_card(client, db_conn):
    first = client.post("/api/onboarding/submit", json=_payload()).json()
    second = client.post("/api/onboarding/submit", json=_payload(name="柯莎")).json()

    assert first["self_card_id"] == second["self_card_id"]
    card = EntityCardService(db_conn).get(first["self_card_id"])
    assert card is not None
    assert card.name == "柯莎"
    assert "祠莎" in card.aliases
    active_cards = EntityCardService(db_conn).list_active()
    assert len([c for c in active_cards if c.id == card.id]) == 1
    assert not [c for c in active_cards if c.name == "祠莎" and c.id != card.id]


def test_submit_requires_name(client):
    assert client.post("/api/onboarding/submit", json={"name": "  "}).status_code == 400

def _followup_rows(conn: sqlite3.Connection):
    return [i for i in _active(conn, "user_profile") if i.content.startswith("追问：")]


def test_followup_answers_become_active_user_profile_knowledge(client, db_conn):
    user_node_id = NodeService(db_conn).get_or_create_user_root().id
    body = client.post(
        "/api/onboarding/submit",
        json=_payload(
            followup_answers=[
                {"question": "你最想先解决什么？", "answer": "先把记忆问题做完"},
                {"question": "你希望我怎么表达？", "answer": "先讲逻辑再给代码"},
            ]
        ),
    ).json()

    rows = _followup_rows(db_conn)
    assert len(rows) == 2
    for item in rows:
        assert item.state.value == "active"
        assert item.category == "user_profile"
        assert item.node_ids == [user_node_id], "追问知识必须挂在「你」节点上"
        assert "\n回答：" in item.content
    contents = " ".join(item.content for item in rows)
    assert "你最想先解决什么？" in contents and "先把记忆问题做完" in contents
    assert "你希望我怎么表达？" in contents and "先讲逻辑再给代码" in contents
    assert all(item["id"] for item in body["written"] if item.get("field", "").startswith("followup:"))


def test_repeating_the_same_followup_answers_reuses_the_same_records(client, db_conn):
    payload = _payload(
        followup_answers=[{"question": "你最想先解决什么？", "answer": "先把记忆问题做完"}]
    )
    first = client.post("/api/onboarding/submit", json=payload).json()
    ids_before = {i.id for i in _followup_rows(db_conn)}
    count_before = len(_active(db_conn))

    client.post("/api/onboarding/submit", json=payload)

    assert {i.id for i in _followup_rows(db_conn)} == ids_before
    assert len(_active(db_conn)) == count_before
    assert first["written"]


def test_changing_a_followup_answer_creates_a_new_version_and_supersedes_the_old(client, db_conn):
    question = "你最想先解决什么？"
    client.post(
        "/api/onboarding/submit",
        json=_payload(followup_answers=[{"question": question, "answer": "先把记忆问题做完"}]),
    )
    old = _followup_rows(db_conn)[0]

    client.post(
        "/api/onboarding/submit",
        json=_payload(followup_answers=[{"question": question, "answer": "先做完整重置"}]),
    )

    rows = _followup_rows(db_conn)
    assert len(rows) == 1, "同题改答应只保留一条生效版本"
    assert rows[0].id != old.id
    assert old.id in rows[0].supersedes_id or rows[0].chain_id == old.id
    assert int(rows[0].version) == int(old.version) + 1
    assert "先做完整重置" in rows[0].content
    assert "先把记忆问题做完" not in rows[0].content


def test_different_questions_are_saved_separately_and_reordering_is_safe(client, db_conn):
    first_order = [
        {"question": "问题甲？", "answer": "答案甲"},
        {"question": "问题乙？", "answer": "答案乙"},
    ]
    client.post("/api/onboarding/submit", json=_payload(followup_answers=first_order))
    ids_before = {i.id: i.content for i in _followup_rows(db_conn)}
    assert len(ids_before) == 2

    client.post(
        "/api/onboarding/submit",
        json=_payload(followup_answers=list(reversed(first_order))),
    )

    after = {i.id: i.content for i in _followup_rows(db_conn)}
    assert after == ids_before, "仅换序不应新建记录，也不应把答案配错"


def test_blank_and_missing_followup_answers_do_not_write_knowledge(client, db_conn):
    client.post(
        "/api/onboarding/submit",
        json=_payload(
            followup_answers=[
                {"question": "你最想先解决什么？", "answer": "   "},
                {"question": "你希望我怎么表达？", "answer": ""},
            ]
        ),
    )
    assert _followup_rows(db_conn) == []


def test_followup_validation_rejects_the_whole_submit_before_writing(client, db_conn):
    user_node_id = NodeService(db_conn).get_or_create_user_root()
    before_nodes = db_conn.execute("SELECT COUNT(*) AS n FROM nodes").fetchone()["n"]

    too_many = [
        {"question": "问题一？", "answer": "答案一"},
        {"question": "问题二？", "answer": "答案二"},
        {"question": "问题三？", "answer": "答案三"},
    ]
    assert (
        client.post("/api/onboarding/submit", json=_payload(followup_answers=too_many)).status_code
        == 400
    )

    long_question = "问" * 201
    assert (
        client.post(
            "/api/onboarding/submit",
            json=_payload(followup_answers=[{"question": long_question, "answer": "答"}]),
        ).status_code
        == 400
    )

    malformed = client.post(
        "/api/onboarding/submit",
        json=_payload(followup_answers={"question": "问题？", "answer": "答案"}),
    )
    assert malformed.status_code == 400

    # 先校验整份提交：以上任一次失败都不能留下「称呼」等任何已写内容。
    assert _active(db_conn, "user_profile") == []
    assert db_conn.execute("SELECT COUNT(*) AS n FROM nodes").fetchone()["n"] == before_nodes
    assert db_conn.execute("SELECT COUNT(*) AS n FROM nodes WHERE name = '祠莎'").fetchone()["n"] == 0


def test_submit_rolls_back_every_write_when_a_later_item_fails(client, db_conn, monkeypatch):
    from agent.services.onboarding import OnboardingService

    original = OnboardingService._put_field
    state = {"calls": 0}

    def failing_put_field(self, *args, **kwargs):
        state["calls"] += 1
        if state["calls"] == 2:
            raise RuntimeError("simulated disk failure")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(OnboardingService, "_put_field", failing_put_field)

    with pytest.raises(RuntimeError):
        client.post(
            "/api/onboarding/submit",
            json=_payload(
                followup_answers=[{"question": "你最想先解决什么？", "answer": "先做完重置"}]
            ),
        )

    # 第一条字段已经写进去过，但整次提交必须回滚：知识、目标、自我卡与称呼设置都不留。
    assert _active(db_conn) == []
    assert db_conn.execute("SELECT COUNT(*) AS n FROM nodes").fetchone()["n"] == 0
    assert db_conn.execute("SELECT COUNT(*) AS n FROM entity_cards").fetchone()["n"] == 0
    assert db_conn.execute(
        "SELECT COUNT(*) AS n FROM settings WHERE key = 'onboarding.name'"
    ).fetchone()["n"] == 0


def test_old_payload_without_followup_answers_keeps_the_original_contract(client, db_conn):
    response = client.post("/api/onboarding/submit", json=_payload())
    assert response.status_code == 200
    assert _followup_rows(db_conn) == []

def test_followup_same_answer_with_question_width_or_spacing_variants_reuses_the_record(client, db_conn):
    first = client.post(
        "/api/onboarding/submit",
        json=_payload(
            followup_answers=[
                {"question": "你 最想先解决什么？", "answer": "先做 A\n第二行保持原样"}
            ]
        ),
    ).json()
    original = _followup_rows(db_conn)[0]
    assert original.version == 1
    assert "先做 A\n第二行保持原样" in original.content

    client.post(
        "/api/onboarding/submit",
        json=_payload(
            followup_answers=[
                {"question": "你最想先解决什么?", "answer": "先做 A\n第二行保持原样"}
            ]
        ),
    )

    rows = _followup_rows(db_conn)
    assert len(rows) == 1, "同题同答不应因为全角/半角或空格变化多出版本"
    assert rows[0].id == original.id
    assert rows[0].version == 1
    assert first["written"]


def test_followup_changing_only_the_answer_creates_exactly_one_new_version(client, db_conn):
    question_a = "你最想先解决什么？"
    client.post(
        "/api/onboarding/submit",
        json=_payload(followup_answers=[{"question": question_a, "answer": "先做 A"}]),
    )
    old = _followup_rows(db_conn)[0]

    client.post(
        "/api/onboarding/submit",
        json=_payload(followup_answers=[{"question": question_a, "answer": "先做 B"}]),
    )

    rows = _followup_rows(db_conn)
    assert len(rows) == 1
    assert rows[0].id != old.id
    assert rows[0].version == old.version + 1
    assert old.id in rows[0].supersedes_id or rows[0].chain_id == old.id
    assert "先做 B" in rows[0].content


def test_followup_reuses_legacy_branch_records_without_answer_provenance(client, db_conn):
    from agent.services.onboarding import legacy_followup_field_key

    user_node_id = NodeService(db_conn).get_or_create_user_root().id
    knowledge = KnowledgeService(db_conn)
    legacy = knowledge.create(
        category="user_profile",
        content="追问：旧 问题？\n回答：旧答案",
        node_ids=[user_node_id],
        provenance={"source": "onboarding", "field_key": legacy_followup_field_key("旧 问题？")},
    )
    knowledge.submit(legacy.id)
    knowledge.verify(legacy.id, verified_by="user")
    knowledge.activate(legacy.id)

    client.post(
        "/api/onboarding/submit",
        json=_payload(
            followup_answers=[{"question": "旧问题?", "answer": "旧答案"}]
        ),
    )

    rows = _followup_rows(db_conn)
    assert len(rows) == 1
    assert rows[0].id == legacy.id
    assert rows[0].version == 1
    # 兼容旧记录：复用后补齐答案身份，供后续比较答案使用。
    assert rows[0].provenance.get("followup_answer") == "旧答案"


def _legacy_followup(conn, content: str, question: str):
    """按上一版分支的写法直接落一条追问知识（没有 followup_answer provenance）。"""
    from agent.services.onboarding import legacy_followup_field_key

    user_node_id = NodeService(conn).get_or_create_user_root().id
    knowledge = KnowledgeService(conn)
    item = knowledge.create(
        category="user_profile",
        content=content,
        node_ids=[user_node_id],
        provenance={"source": "onboarding", "field_key": legacy_followup_field_key(question)},
    )
    knowledge.submit(item.id)
    knowledge.verify(item.id, verified_by="user")
    knowledge.activate(item.id)
    return item


def test_followup_resubmit_after_knowledge_page_revision_reuses_that_version(client, db_conn):
    """知识页把答案改成 B 后，再从引导提交 B：必须复用知识页当前版本的 ID。

    回归现场：revise_atomic() 更新正文时继承旧 provenance，其中的
    followup_answer 还是 A；按旧实现会把「正文已经是 B」误判成「答案还是 A」，
    于是同题同答又多建一个版本。
    """
    question = "你最想先解决什么？"
    client.post(
        "/api/onboarding/submit",
        json=_payload(followup_answers=[{"question": question, "answer": "先做 A"}]),
    )
    first = _followup_rows(db_conn)[0]

    revised = client.post(
        f"/api/knowledge/{first.id}/revise",
        json={
            "content": f"追问：{question}\n回答：先做 B",
            "expected_version": first.version,
        },
    ).json()
    current = _followup_rows(db_conn)[0]
    assert current.id == revised["knowledge_id"]
    assert int(current.version) == int(first.version) + 1
    # 知识页保存会继承旧 provenance：这正是多建版本的触发条件。
    assert current.provenance.get("followup_answer") == "先做 A"

    client.post(
        "/api/onboarding/submit",
        json=_payload(followup_answers=[{"question": question, "answer": "先做 B"}]),
    )

    rows = _followup_rows(db_conn)
    assert len(rows) == 1, "同题同答不应因为知识页改过答案而多建版本"
    assert rows[0].id == current.id, "必须复用知识页当前版本的 ID"
    assert int(rows[0].version) == int(current.version), "版本数不应增加"
    assert "先做 B" in rows[0].content
    assert rows[0].provenance.get("followup_answer") == "先做 B", "复用后应刷新过期元数据"

    # 再提交不同答案：只新增一个版本。
    client.post(
        "/api/onboarding/submit",
        json=_payload(followup_answers=[{"question": question, "answer": "先做 C"}]),
    )
    rows = _followup_rows(db_conn)
    assert len(rows) == 1
    assert rows[0].id not in {first.id, current.id}
    assert int(rows[0].version) == int(current.version) + 1
    assert "先做 C" in rows[0].content


def test_followup_legacy_multiline_answer_keeps_internal_answer_marker(client, db_conn):
    """旧版多行答案里另有一行「回答：」：原样提交要复用原 ID，正文完整保留。"""
    question = "你最想先解决什么？"
    answer = "先做 A\n回答：这一行属于答案正文\n最后一行"
    legacy = _legacy_followup(
        db_conn, f"追问：{question}\n回答：{answer}", question
    )

    client.post(
        "/api/onboarding/submit",
        json=_payload(followup_answers=[{"question": question, "answer": answer}]),
    )

    rows = _followup_rows(db_conn)
    assert len(rows) == 1
    assert rows[0].id == legacy.id, "同题同答应复用原 ID"
    assert int(rows[0].version) == 1
    assert rows[0].content == legacy.content, "正文（含多行与重复的「回答：」）必须完整保留"
    assert answer in rows[0].content
    assert rows[0].provenance.get("followup_answer") == answer


def test_followup_free_rewritten_content_does_not_hide_the_change_behind_stale_provenance(
    client, db_conn
):
    """正文被自由改写后，旧 provenance 里的答案不能当作「同答」的依据。"""
    question = "你最想先解决什么？"
    client.post(
        "/api/onboarding/submit",
        json=_payload(followup_answers=[{"question": question, "answer": "先做 A"}]),
    )
    first = _followup_rows(db_conn)[0]
    client.post(
        f"/api/knowledge/{first.id}/revise",
        json={"content": "这条知识已在知识页被整段改写", "expected_version": first.version},
    )

    client.post(
        "/api/onboarding/submit",
        json=_payload(followup_answers=[{"question": question, "answer": "先做 A"}]),
    )

    rows = _followup_rows(db_conn)
    assert len(rows) == 1
    assert rows[0].id != first.id, "正文已经改写，不能沿用旧元数据判定为同答"
    assert int(rows[0].version) == int(first.version) + 2
    # 改写后的那条留在版本链里但不再是当前版本。
    rewritten = KnowledgeService(db_conn).get(first.id)
    assert rewritten is not None and rewritten.state.value != "active"


def test_followup_content_rewritten_to_the_answer_itself_is_still_the_answer(client, db_conn):
    """知识页把正文改成纯答案时，正文本身仍是事实来源：原样提交复用当前版本。"""
    question = "你最想先解决什么？"
    client.post(
        "/api/onboarding/submit",
        json=_payload(followup_answers=[{"question": question, "answer": "先做 A"}]),
    )
    first = _followup_rows(db_conn)[0]
    revised = client.post(
        f"/api/knowledge/{first.id}/revise",
        json={"content": "先做 B", "expected_version": first.version},
    ).json()

    client.post(
        "/api/onboarding/submit",
        json=_payload(followup_answers=[{"question": question, "answer": "先做 B"}]),
    )

    current = KnowledgeService(db_conn).get(revised["knowledge_id"])
    assert current is not None
    assert current.state.value == "active", "同题同答应复用当前版本，而不是再建一版"
    assert int(current.version) == int(first.version) + 1
    assert current.content == "先做 B"

