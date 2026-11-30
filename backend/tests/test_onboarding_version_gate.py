from __future__ import annotations

import sqlite3

import pytest
from fastapi.testclient import TestClient

from agent.api.server import create_app
from agent.config import Settings
from agent.storage.settings import SettingsStore


@pytest.fixture()
def client(db_conn: sqlite3.Connection, settings: Settings):
    from agent.credentials.store import MemoryKeyring

    app = create_app(settings, db_conn)
    app.state.ctx.credentials._kr = MemoryKeyring()
    with TestClient(app) as c:
        yield c


def _set_state(
    conn: sqlite3.Connection,
    *,
    welcome_version: str,
    seen: bool = True,
    done: bool = True,
) -> None:
    store = SettingsStore(conn)
    store.set("onboarding.welcome_version", welcome_version)
    store.set("onboarding.wizard_seen", "1" if seen else "0")
    store.set("onboarding.done", "1" if done else "0")


def test_crossing_into_migration_version_shows_once(client, db_conn):
    client.app.version = "0.1.7"
    _set_state(db_conn, welcome_version="0.1.6")

    assert client.get("/api/onboarding/status").json()["show_wizard"] is True
    client.post("/api/onboarding/seen")
    assert client.get("/api/onboarding/status").json()["show_wizard"] is False


def test_later_versions_do_not_pop_again(client, db_conn):
    _set_state(db_conn, welcome_version="0.1.7")
    client.app.version = "0.1.8"
    assert client.get("/api/onboarding/status").json()["show_wizard"] is False

    client.app.version = "0.2.0"
    assert client.get("/api/onboarding/status").json()["show_wizard"] is False


def test_user_far_behind_still_gets_one_popup(client, db_conn):
    client.app.version = "0.1.9"
    _set_state(db_conn, welcome_version="0.1.3")
    assert client.get("/api/onboarding/status").json()["show_wizard"] is True


def test_fresh_install_still_shows(client):
    client.app.version = "0.1.9"
    assert client.get("/api/onboarding/status").json()["show_wizard"] is True


def test_seen_but_first_setup_incomplete_shows_again_after_restart(client, db_conn):
    """#3：wizard_seen 只能说明「欢迎页见过」，不能替代「首次必需配置完成」。"""
    client.app.version = "0.1.9"
    _set_state(db_conn, welcome_version="0.1.9", seen=True, done=False)
    body = client.get("/api/onboarding/status").json()
    assert body["wizard_seen"] is True
    assert body["required_setup_complete"] is False
    assert body["show_wizard"] is True

    # 配好一把可用模型之后才算完成；再次启动不再展开
    created = client.post(
        "/api/credentials",
        json={
            "secret": "sk-abcdefghijklmnopqrstuvwxyz0123456789",
            "provider": "deepseek",
            "endpoint": "https://api.deepseek.com/v1",
            "default_model": "deepseek-v4-flash",
        },
    )
    assert created.json()["verify"]["ok"] is True
    body = client.get("/api/onboarding/status").json()
    assert body["required_setup_complete"] is True
    assert body["show_wizard"] is False
