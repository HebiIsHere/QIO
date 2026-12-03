from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

from agent.credentials.store import CredentialStore, MemoryKeyring
from agent.services.reset_credentials import purge_credentials_from_db

BACKEND = Path(__file__).resolve().parents[1]
SRC = BACKEND / "src"
MAIN = SRC / "agent" / "main.py"


def _seed_db(path: Path, keyring: MemoryKeyring) -> None:
    conn = sqlite3.connect(path)
    try:
        conn.execute(
            "CREATE TABLE credentials (id TEXT PRIMARY KEY, version INTEGER, tags TEXT, "
            "endpoint TEXT, default_model TEXT, budget REAL, budget_used REAL, status TEXT, "
            "created_at TEXT, updated_at TEXT, note TEXT, kind TEXT, verify_state TEXT, "
            "verified_at TEXT, is_default INTEGER)"
        )
        conn.execute(
            "CREATE TABLE credential_audit (id TEXT PRIMARY KEY, credential_id TEXT, "
            "action TEXT, from_version INTEGER, to_version INTEGER, triggered_by TEXT, "
            "created_at TEXT)"
        )
        conn.commit()
        store = CredentialStore(conn, keyring_backend=keyring)
        store.create("k1", "sk-secret-one", tags=["main-loop"], verify_state="verified")
        store.create("k2", "sk-secret-two", tags=["main-loop"], verify_state="verified")
    finally:
        conn.close()


def test_minimal_purge_reads_only_the_old_db_and_deletes_credentials(tmp_path):
    db = tmp_path / "app.db"
    keyring = MemoryKeyring()
    _seed_db(db, keyring)

    result = purge_credentials_from_db(db, keyring_backend=keyring)

    assert result["ok"] is True
    assert result["checked"] == 2
    assert result["deleted"] == 2
    assert keyring.get_password("qio", "k1") is None
    assert keyring.get_password("qio", "k2") is None
    assert "sk-secret" not in json.dumps(result)


def test_minimal_purge_missing_db_is_success_without_creating_one(tmp_path):
    db = tmp_path / "missing.db"
    result = purge_credentials_from_db(db, keyring_backend=MemoryKeyring())
    assert result["ok"] is True
    assert result["checked"] == 0
    assert not db.exists()


def _env(**extra: str) -> dict:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(SRC) + os.pathsep + env.get("PYTHONPATH", "")
    env.update(extra)
    return env


def test_reset_credentials_mode_exits_without_starting_the_service(tmp_path):
    data_dir = tmp_path / "qio-data"
    proc = subprocess.run(
        [sys.executable, str(MAIN), "--reset-credentials"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=_env(QIO_DATA_DIR=str(data_dir)),
        timeout=120.0,
    )
    assert proc.returncode == 0, proc.stderr
    result = json.loads(proc.stdout.strip().splitlines()[-1])
    assert result["ok"] is True
    assert result["checked"] == 0
    # 最小路径不得创建数据库 / 启动正常服务。
    assert not (data_dir / "app.db").exists()
