"""「重置 QIO」的最小凭据清理路径。

只做一件事：打开**已有** SQLite（只读），列出当前数据域的 QIO 凭据标识，
通过系统凭据存储删除并核验。不启动 FastAPI/uvicorn，不跑迁移、审批恢复、
互动任务恢复、记忆维护或自动化调度，也不写数据库。

壳在停止正常后端之后调用；即使旧数据库仍在，也不会把正常服务拉起来。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any


def _empty_result(detail: str) -> dict[str, Any]:
    return {
        "ok": True,
        "checked": 0,
        "deleted": 0,
        "absent": 0,
        "failed": [],
        "detail": detail,
    }


def _readonly_connection(path: Path) -> sqlite3.Connection:
    """只读打开；WAL 缺少 -shm 等只读限制时退回普通只读查询连接。

    不跑迁移、不建业务表、不写数据库；普通连接只在只读模式打不开时使用，
    仍然只执行 SELECT，并且壳会在随后删除整个数据库。
    """
    try:
        uri = "file:" + path.as_posix() + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    except sqlite3.OperationalError:
        conn = sqlite3.connect(str(path), timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def purge_credentials_from_db(
    db_path: Path | str, *, keyring_backend: Any | None = None
) -> dict[str, Any]:
    """清理这个数据库里记录的全部 QIO 凭据；数据库不存在视为「已不存在」。"""
    path = Path(db_path)
    if not path.exists():
        return _empty_result("旧数据库不存在，没有需要清理的 QIO 凭据")

    conn: sqlite3.Connection | None = None
    try:
        conn = _readonly_connection(path)
        from agent.credentials.store import CredentialStore

        store = CredentialStore(conn, keyring_backend=keyring_backend)
        return store.purge_secrets_strict()
    except Exception as exc:  # noqa: BLE001 - 失败必须如实返回给壳，不能继续销毁数据库
        from agent.trace.redact import redact_text

        return {
            "ok": False,
            "checked": 0,
            "deleted": 0,
            "absent": 0,
            "failed": [],
            "detail": "无法读取旧数据库或清理系统凭据："
            + redact_text(f"{type(exc).__name__}: {exc}")[:300],
        }
    finally:
        if conn is not None:
            conn.close()
