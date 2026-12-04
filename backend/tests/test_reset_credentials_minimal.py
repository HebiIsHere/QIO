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


def _run_reset_raw(data_dir: Path, **env: str) -> subprocess.CompletedProcess:
    """按 Windows 控制台的真实形态取**原始字节**：不解码、不替子进程擦屁股。"""
    return subprocess.run(
        [sys.executable, str(MAIN), "--reset-credentials"],
        capture_output=True,
        env=_env(QIO_DATA_DIR=str(data_dir), **env),
        timeout=120.0,
    )


def _one_line_ascii_json(proc: subprocess.CompletedProcess) -> dict:
    """子进程协议：stdout 恰好一行、可被 cp1252 控制台写出的 ASCII JSON。"""
    # 先按 ASCII 解码：出现任何非 ASCII 字节都说明传输层依赖了控制台编码。
    stdout = proc.stdout.decode("ascii")
    lines = stdout.splitlines()
    assert len(lines) == 1, f"stdout 必须恰好一行，实际 {len(lines)} 行：{stdout!r}"
    assert lines[0].strip(), "stdout 不能是空行"
    return json.loads(lines[0])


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


def test_reset_credentials_cp1252_console_keeps_chinese_result_intact(tmp_path):
    """Windows 子进程 stdout 是 cp1252 时，中文结果仍要能完整送达壳。

    协议只允许 stdout 出现 ASCII（中文用 \\uXXXX 转义），接收端解析 JSON 后
    必须拿回完整中文；同时这条最小路径不能把正常后端服务拉起来。
    """
    data_dir = tmp_path / "qio-data"  # 不存在：detail 是中文
    proc = _run_reset_raw(data_dir, PYTHONIOENCODING="cp1252")

    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    result = _one_line_ascii_json(proc)
    assert result["ok"] is True
    assert result["checked"] == 0
    assert "旧数据库不存在" in result["detail"], result["detail"]
    # 正常后端服务没有启动：不建数据库，也不建数据目录。
    assert not (data_dir / "app.db").exists()
    assert not data_dir.exists()


def test_reset_credentials_business_failure_keeps_exit_two_under_cp1252(tmp_path):
    """业务失败（旧库损坏）仍返回退出码 2，并且中文失败原因能解析。"""
    data_dir = tmp_path / "qio-data"
    data_dir.mkdir()
    (data_dir / "app.db").write_bytes(b"not a sqlite database")
    proc = _run_reset_raw(data_dir, PYTHONIOENCODING="cp1252")

    assert proc.returncode == 2, proc.stderr.decode("utf-8", "replace")
    result = _one_line_ascii_json(proc)
    assert result["ok"] is False
    assert "无法读取旧数据库" in result["detail"], result["detail"]
    # 失败时壳必须保留旧库（重置由外壳决定是否继续），最小路径只读。
    assert (data_dir / "app.db").read_bytes() == b"not a sqlite database"
