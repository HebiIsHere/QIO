from __future__ import annotations

import sqlite3

import pytest
from fastapi.testclient import TestClient

from agent.api.server import create_app
from agent.config import Settings
from agent.credentials.store import CredentialStore, MemoryKeyring


class _DeleteFailsKeyring:
    """删除时抛错、但密钥仍在：重置必须如实报告「删除失败」。"""

    def __init__(self, data: dict[tuple[str, str], str]) -> None:
        self.data = dict(data)

    def get_password(self, service: str, username: str) -> str | None:
        return self.data.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.data[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        raise RuntimeError("credential store is locked")


class _UnavailableKeyring:
    def get_password(self, service: str, username: str) -> str | None:
        raise RuntimeError("no credential backend")

    def set_password(self, service: str, username: str, password: str) -> None:
        raise RuntimeError("no credential backend")

    def delete_password(self, service: str, username: str) -> None:
        raise RuntimeError("no credential backend")


@pytest.fixture()
def store(db_conn: sqlite3.Connection) -> CredentialStore:
    return CredentialStore(db_conn, keyring_backend=MemoryKeyring())


def _make(store: CredentialStore, key_id: str, secret: str) -> None:
    store.create(key_id, secret, tags=["main-loop"], verify_state="verified")


def test_purge_deletes_every_secret_and_verifies_absence(store: CredentialStore):
    _make(store, "k1", "sk-secret-one")
    _make(store, "k2", "sk-secret-two")

    result = store.purge_secrets_strict()

    assert result["ok"] is True
    assert result["checked"] == 2
    assert result["deleted"] == 2
    assert result["absent"] == 0
    assert result["failed"] == []
    assert store._kr.get_password("qio", "k1") is None
    assert store._kr.get_password("qio", "k2") is None
    # 结果里绝不能出现密钥原文。
    assert "sk-secret" not in str(result)


def test_purge_treats_already_missing_secret_as_success(store: CredentialStore):
    _make(store, "k1", "sk-secret-one")
    store._kr.delete_password("qio", "k1")  # 元数据还在，密钥已不存在

    result = store.purge_secrets_strict()

    assert result["ok"] is True
    assert result["deleted"] == 0
    assert result["absent"] == 1
    assert result["failed"] == []

    # 第二次重试：全部按「已不存在」处理，仍然成功（可安全重试）。
    again = store.purge_secrets_strict()
    assert again["ok"] is True
    assert again["absent"] == 1


def test_purge_reports_delete_failure_without_leaking_the_secret(db_conn: sqlite3.Connection):
    keyring = _DeleteFailsKeyring({("qio", "k1"): "sk-very-secret"})
    store = CredentialStore(db_conn, keyring_backend=keyring)
    # 只插元数据，避免 create 的写入路径被故意失败的 keyring 影响。
    db_conn.execute(
        "INSERT INTO credentials (id, version, tags, status, created_at, updated_at, "
        "verify_state, is_default) VALUES ('k1', 1, '[]', 'active', 't', 't', 'unverified', 0)"
    )

    result = store.purge_secrets_strict()

    assert result["ok"] is False
    assert result["deleted"] == 0
    assert result["absent"] == 0
    assert [item["id"] for item in result["failed"]] == ["k1"]
    assert "sk-very-secret" not in str(result)


def test_purge_reports_unavailable_backend_as_failure(db_conn: sqlite3.Connection):
    store = CredentialStore(db_conn, keyring_backend=_UnavailableKeyring())
    db_conn.execute(
        "INSERT INTO credentials (id, version, tags, status, created_at, updated_at, "
        "verify_state, is_default) VALUES ('k1', 1, '[]', 'active', 't', 't', 'unverified', 0)"
    )

    result = store.purge_secrets_strict()

    assert result["ok"] is False
    assert [item["id"] for item in result["failed"]] == ["k1"]


@pytest.fixture()
def client(db_conn: sqlite3.Connection, settings: Settings):
    app = create_app(settings, db_conn)
    app.state.ctx.credentials._kr = MemoryKeyring()
    with TestClient(app) as c:
        yield c


def test_reset_credentials_endpoint_deletes_secrets_and_returns_no_secret(client):
    store = client.app.state.ctx.credentials
    _make(store, "k1", "sk-endpoint-one")
    _make(store, "k2", "sk-endpoint-two")

    response = client.post("/api/lifecycle/reset-credentials")

    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["checked"] == 2
    assert body["deleted"] == 2
    assert "sk-endpoint" not in response.text
    assert store._kr.get_password("qio", "k1") is None
    assert store._kr.get_password("qio", "k2") is None


def test_reset_credentials_endpoint_with_no_credentials_is_success(client):
    response = client.post("/api/lifecycle/reset-credentials")
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["checked"] == 0
