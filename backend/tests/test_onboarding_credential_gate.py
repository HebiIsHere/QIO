"""首次引导的「已配好模型」判定：必须真的有一把能被主循环选中的凭据。

判定口径（`OnboardingService._usable_credential` → `CredentialPolicy.resolve`）：
启用中、用途含主对话、预算没用完、**并且通过过验证**。任何一条不满足都不算，
否则首次引导会在用户其实用不了模型的情况下宣布「已配置完成」。
"""

from __future__ import annotations

import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from agent.api.server import create_app
from agent.config import Settings
from agent.services.verify import REASON_INVALID_KEY, VerifyResult


@pytest.fixture()
def client(db_conn: sqlite3.Connection, settings: Settings):
    from agent.credentials.store import MemoryKeyring

    app = create_app(settings, db_conn)
    app.state.ctx.credentials._kr = MemoryKeyring()
    with TestClient(app) as c:
        yield c


SECRET = "sk-abcdefghijklmnopqrstuvwxyz0123456789"
BODY = {
    "secret": SECRET,
    "provider": "deepseek",
    "endpoint": "https://api.deepseek.com/v1",
    "default_model": "deepseek-v4-flash",
}


def _status(client) -> dict:
    return client.get("/api/onboarding/status").json()


def test_create_defaults_usage_to_main_loop(client):
    """新建时不选用途 = 主对话（普通用户只需选厂商、填 Key、点保存）。"""
    created = client.post("/api/credentials", json=BODY).json()
    assert created["ok"] is True
    assert created["credential"]["tags"] == ["main-loop"]
    assert created["verify"]["ok"] is True
    assert _status(client)["has_credential"] is True


def test_explicitly_empty_usage_is_refused(client):
    """用户明确提交空用途时给出看得懂的错误，不静默覆盖成主对话。"""
    resp = client.post("/api/credentials", json={**BODY, "tags": []})
    assert resp.status_code == 400
    assert "用途" in resp.json()["detail"]
    assert client.get("/api/credentials").json()["credentials"] == []
    assert _status(client)["has_credential"] is False


def test_unverified_credential_does_not_count(client, fake_verify):
    """保存成功但验证没过：凭据在，但不能算「已配好」，也不会被主循环选中。"""
    fake_verify.set(VerifyResult(False, REASON_INVALID_KEY, "401"))
    created = client.post("/api/credentials", json=BODY).json()
    assert created["saved"] is True
    assert created["verify"]["ok"] is False
    assert created["credential"]["verify_state"] == "failed"
    assert _status(client)["has_credential"] is False

    # 重试成功后就地转正（还是同一条记录）
    fake_verify.set(VerifyResult(True, mode="native"))
    retried = client.post(f"/api/credentials/{created['key_id']}/verify").json()
    assert retried["verify"]["ok"] is True
    assert _status(client)["has_credential"] is True
    assert len(client.get("/api/credentials").json()["credentials"]) == 1


def test_disabled_credential_does_not_count(client):
    created = client.post("/api/credentials", json=BODY).json()
    assert _status(client)["has_credential"] is True

    client.post(f"/api/credentials/{created['key_id']}/disable")
    assert _status(client)["has_credential"] is False


def test_revoked_credential_does_not_count(client):
    created = client.post("/api/credentials", json=BODY).json()
    client.post(f"/api/credentials/{created['key_id']}/revoke")
    assert _status(client)["has_credential"] is False


def test_unverified_special_purpose_credential_does_not_count(client, fake_verify):
    """专项用途的凭据也不能带着「没验证」的状态被当成已配好。

    （专项凭据在**没有**主对话凭据时本来就可以回落给主循环用 —— 这是既有语义，
    见 test_credential_routing.py；但回落的前提同样是「通过过验证」。）
    """
    fake_verify.set(VerifyResult(False, REASON_INVALID_KEY, "401"))
    created = client.post("/api/credentials", json={**BODY, "tags": ["vision"]}).json()
    assert created["credential"]["tags"] == ["vision"]
    assert _status(client)["has_credential"] is False

    fake_verify.set(VerifyResult(True, mode="native"))
    client.post(f"/api/credentials/{created['key_id']}/verify")
    assert _status(client)["has_credential"] is True


# -- 首次必需配置：空库/自动空话题不能跳过模型配置 ----------------------------


def _topic_origin_default(client, name: str = "默认话题") -> str:
    ctx = client.app.state.ctx
    topic_id = ctx.current_topic()
    row = ctx.conn.execute("SELECT name, meta FROM nodes WHERE id = ?", (topic_id,)).fetchone()
    assert row["name"] == name
    assert json.loads(row["meta"])["origin"] == "system_default"
    return topic_id


def test_empty_database_cannot_skip_credential_or_finish(client):
    body = _status(client)
    assert body["has_content"] is False
    assert body["can_skip_credential"] is False
    assert body["required_setup_complete"] is False

    # 不能绕过前端按钮直接完成首次设置
    assert client.post("/api/onboarding/complete").status_code == 400
    assert client.post("/api/onboarding/submit", json={"name": "祠莎"}).status_code == 400
    assert _status(client)["done"] is False
    assert client.get("/api/knowledge").json()["knowledge"] == []


def test_auto_default_topic_does_not_unlock_skip_or_finish(client):
    _topic_origin_default(client)
    body = _status(client)
    assert body["has_content"] is False
    assert body["can_skip_credential"] is False
    assert body["required_setup_complete"] is False
    assert client.post("/api/onboarding/complete").status_code == 400


def test_legacy_real_content_allows_skip_and_finish(client, db_conn):
    from agent.graph.nodes import NodeService

    topic = NodeService(db_conn).create_topic("旧库里的真实话题")
    db_conn.execute(
        "INSERT INTO fragments (id, topic_id, created_at, summary_version, meta) "
        "VALUES ('frag_legacy', ?, '2026-01-01T00:00:00+00:00', 0, '{}')",
        (topic.id,),
    )
    body = _status(client)
    assert body["has_content"] is True
    assert body["can_skip_credential"] is True
    assert body["required_setup_complete"] is True
    assert client.post("/api/onboarding/complete").json()["done"] is True


def test_usable_credential_completes_required_setup(client):
    created = client.post("/api/credentials", json=BODY).json()
    assert created["ok"] is True
    body = _status(client)
    assert body["has_credential"] is True
    assert body["required_setup_complete"] is True
    # 有可用模型时「跳过」没有意义，但也不允许再把首次设置卡住
    assert client.post("/api/onboarding/complete").json()["done"] is True


def test_submit_and_complete_after_credential_and_first_reply(client, fake_verify):
    """首次必需配置完成 → 提交设置 → fake provider 能收到第一条回复。"""
    import time
    from unittest.mock import AsyncMock

    from agent.adapters.base import ChatMessage, Completion

    assert client.post("/api/credentials", json=BODY).json()["verify"]["ok"] is True
    submitted = client.post(
        "/api/onboarding/submit",
        json={"name": "祠莎", "goals": ["验证第一条回复"]},
    )
    assert submitted.status_code == 200, submitted.text
    assert client.post("/api/onboarding/complete").json()["done"] is True
    body = _status(client)
    assert body["required_setup_complete"] is True

    class _FakeProvider:
        mode = "text"
        model = "fake-r20-b"
        supports_stream = False

        async def complete(self, messages, tools, **kwargs):
            return Completion(
                message=ChatMessage(role="assistant", content="第一条回复：设置已完成。")
            )

    client.app.state.ctx.build_adapter = AsyncMock(return_value=_FakeProvider())
    resp = client.post("/api/turns", json={"message": "你好"})
    assert resp.status_code in (200, 201, 202), (resp.status_code, resp.text)
    turn_id = str(resp.json()["turn_id"])

    end = None
    deadline = time.time() + 20
    while time.time() < deadline:
        for event in client.app.state.ctx.bus._history:
            if event.type.value == "TURN_END" and str(event.data.get("turn_id")) == turn_id:
                end = event.data
                break
        if end is not None:
            break
        time.sleep(0.02)
    assert end is not None, "没有等到 TURN_END"
    assert "第一条回复" in str(end.get("final_content") or "")


def test_unverified_credential_still_cannot_finish(client, fake_verify):
    fake_verify.set(VerifyResult(False, REASON_INVALID_KEY, "401"))
    client.post("/api/credentials", json=BODY)
    body = _status(client)
    assert body["has_credential"] is False
    assert body["required_setup_complete"] is False
    assert client.post("/api/onboarding/complete").status_code == 400
