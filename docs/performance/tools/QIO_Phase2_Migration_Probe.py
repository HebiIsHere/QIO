# -*- coding: utf-8 -*-
"""QIO Phase 2 migration 93/94 probe: prepare on a schema-92 checkout, upgrade on T.

Usage (two processes; run each with the target checkout's venv/python and PYTHONPATH):

  python QIO_Phase2_Migration_Probe.py prepare --repo-root <B-92> --db <db> --messages 50000 --out <prep.json>
  python QIO_Phase2_Migration_Probe.py upgrade --repo-root <T-94> --db <db> --out <upg.json>

The data rows are generated deterministically (same shape as QIO_Phase2_Probe.py's
history fixture: 200-char content, 10 messages per fragment, every 5 messages share
a timestamp).  prepare only creates the DB; upgrade measures apply_migrations(92->94),
the pure index build on a clone of the pre-upgrade DB, index bytes, and a data digest
before/after.  It never writes into the checkout.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.dont_write_bytecode = True


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["prepare", "upgrade"], required=True)
    parser.add_argument("--repo-root", type=Path, required=True)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--messages", type=int, default=50000)
    parser.add_argument("--out", type=Path, required=True)
    return parser.parse_args()


ARGS = parse_args()
ROOT = ARGS.repo_root.resolve()
SRC = ROOT / "backend" / "src"
if not (SRC / "agent").is_dir():
    raise SystemExit(f"not a QIO worktree: {ROOT}")
sys.path.insert(0, str(SRC))
from agent.storage.db import connect  # noqa: E402
from agent.storage.migrate import apply_migrations  # noqa: E402


def stamp(seconds: int) -> str:
    return datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")


def history_content(index: int, chars: int = 200) -> str:
    text = f"第 {index:06d} 条消息：" + ("历史迁移基准正文，包含讨论、事实与结论。" * 30)
    return (text + "补" * chars)[:chars]


def columns(conn: sqlite3.Connection, table: str) -> list[str]:
    return [str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})").fetchall()]


def insert_rows(conn: sqlite3.Connection, table: str, rows: list[dict]) -> None:
    if not rows:
        return
    available = set(columns(conn, table))
    keys = [key for key in rows[0].keys() if key in available]
    sql = "INSERT INTO {} ({}) VALUES ({})".format(
        table, ", ".join(keys), ", ".join("?" for _ in keys)
    )
    conn.executemany(sql, [tuple(row.get(key) for key in keys) for row in rows])


def seed(conn: sqlite3.Connection, messages: int) -> None:
    base = 1767225600
    topic = "t_migrate"
    frag_size = 10
    insert_rows(conn, "nodes", [{
        "id": topic, "type": "topic", "name": "迁移基准", "meta": "{}",
        "created_at": stamp(base), "updated_at": stamp(base),
    }])
    fragments: list[dict] = []
    rows: list[dict] = []
    frag_count = max(1, (messages + frag_size - 1) // frag_size)
    for frag_index in range(frag_count):
        first = frag_index * frag_size
        last = min(messages - 1, first + frag_size - 1)
        if last < first:
            continue
        fragment_id = f"f{frag_index:07d}"
        fragments.append({
            "id": fragment_id, "topic_id": topic,
            "start_message_id": f"m{first:09d}",
            "end_message_id": f"m{last:09d}",
            "summary": None, "summary_model": None, "summary_version": 0,
            "created_at": stamp(base + first // 5),
            "closed_at": None if frag_index == frag_count - 1 else stamp(base + last // 5),
            "meta": "{}",
        })
        for index in range(first, last + 1):
            rows.append({
                "id": f"m{index:09d}", "fragment_id": fragment_id,
                "role": "user" if index % 2 == 0 else "assistant",
                "content": history_content(index), "content_type": "text",
                "model": None, "raw": "{}",
                "created_at": stamp(base + index // 5),
                "storage_tier": "hot", "turn_id": f"turn{index // 10:09d}",
            })
    insert_rows(conn, "fragments", fragments)
    insert_rows(conn, "messages", rows)


def data_digest(conn: sqlite3.Connection) -> str:
    digest = hashlib.sha256()
    for table in ("nodes", "fragments", "messages"):
        names = columns(conn, table)
        query = "SELECT " + ", ".join(names) + f" FROM {table} ORDER BY rowid"
        for row in conn.execute(query):
            payload = json.dumps([table, [row[name] for name in names]],
                                 ensure_ascii=False, separators=(",", ":"), default=str)
            digest.update(payload.encode("utf-8"))
    return digest.hexdigest()


def table_counts(conn: sqlite3.Connection) -> dict:
    return {
        table: int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
        for table in ("nodes", "fragments", "messages")
    }


def db_bytes(conn: sqlite3.Connection) -> int:
    return int(conn.execute("PRAGMA page_count").fetchone()[0]) * int(
        conn.execute("PRAGMA page_size").fetchone()[0]
    )


def schema_version(conn: sqlite3.Connection) -> int:
    return int(conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0])


def index_info(conn: sqlite3.Connection) -> dict:
    rows = conn.execute(
        "SELECT name, tbl_name, sql FROM sqlite_master WHERE type='index'"
        " AND tbl_name IN ('messages','fragments') ORDER BY name"
    ).fetchall()
    out = {}
    for row in rows:
        size = None
        try:
            size = int(conn.execute("SELECT SUM(pgsize) FROM dbstat WHERE name=?", (row["name"],)).fetchone()[0] or 0)
        except sqlite3.Error:
            size = None
        out[str(row["name"])] = {
            "table": str(row["tbl_name"]),
            "size_bytes": size,
            "sql": str(row["sql"] or ""),
        }
    return out


def total_index_bytes(info: dict) -> int:
    return sum(int(item.get("size_bytes") or 0) for item in info.values())


def do_prepare() -> dict:
    db = ARGS.db
    if db.exists():
        raise SystemExit(f"refuse to overwrite existing DB: {db}")
    db.parent.mkdir(parents=True, exist_ok=True)
    logging.disable(logging.CRITICAL)
    try:
        conn = connect(db)
        try:
            version = apply_migrations(conn)
            conn.execute("PRAGMA synchronous=OFF")
            conn.execute("BEGIN")
            seed(conn, ARGS.messages)
            conn.execute("COMMIT")
            conn.execute("PRAGMA synchronous=FULL")
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            result = {
                "mode": "prepare",
                "repo": str(ROOT),
                "sha": None,
                "db": str(db),
                "messages": ARGS.messages,
                "schema_version": schema_version(conn),
                "apply_migrations_return": version,
                "counts": table_counts(conn),
                "data_digest": data_digest(conn),
                "db_bytes": db_bytes(conn),
                "indexes": index_info(conn),
            }
        finally:
            conn.close()
    finally:
        logging.disable(logging.NOTSET)
    return result


def do_upgrade() -> dict:
    db = ARGS.db
    if not db.exists():
        raise SystemExit(f"DB not found: {db}")
    pure_db = db.with_name(db.name + ".pure-index")
    if pure_db.exists():
        pure_db.unlink()
    # copy before migration for a pure index-build measurement
    import shutil
    shutil.copy2(db, pure_db)
    logging.disable(logging.CRITICAL)
    try:
        conn = connect(db)
        try:
            before = {
                "schema_version": schema_version(conn),
                "counts": table_counts(conn),
                "data_digest": data_digest(conn),
                "db_bytes": db_bytes(conn),
                "indexes": index_info(conn),
            }
            started = time.perf_counter_ns()
            returned = apply_migrations(conn)
            upgrade_ms = (time.perf_counter_ns() - started) / 1e6
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            after = {
                "schema_version": schema_version(conn),
                "counts": table_counts(conn),
                "data_digest": data_digest(conn),
                "db_bytes": db_bytes(conn),
                "indexes": index_info(conn),
                "integrity_check": conn.execute("PRAGMA integrity_check").fetchone()[0],
                "foreign_key_violations": len(conn.execute("PRAGMA foreign_key_check").fetchall()),
            }
        finally:
            conn.close()
        # pure index build on the pre-upgrade clone (same DDL as migration 93)
        pure = connect(pure_db)
        try:
            pure.execute("PRAGMA synchronous=OFF")
            started = time.perf_counter_ns()
            pure.execute(
                "CREATE INDEX IF NOT EXISTS idx_messages_fragment_created_id "
                "ON messages(fragment_id, created_at DESC, id DESC)"
            )
            pure_build_ms = (time.perf_counter_ns() - started) / 1e6
            pure.commit()
            pure.execute("PRAGMA synchronous=FULL")
            pure.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            pure_index = index_info(pure).get("idx_messages_fragment_created_id") or {}
            pure_db_bytes = db_bytes(pure)
        finally:
            pure.close()
        pure_db.unlink(missing_ok=True)
    finally:
        logging.disable(logging.NOTSET)
    return {
        "mode": "upgrade",
        "repo": str(ROOT),
        "db": str(db),
        "messages": ARGS.messages,
        "before": before,
        "after": after,
        "apply_migrations_return": returned,
        "upgrade_ms": round(upgrade_ms, 3),
        "pure_index_build_ms": round(pure_build_ms, 3),
        "pure_index_size_bytes": pure_index.get("size_bytes"),
        "pure_index_db_bytes": pure_db_bytes,
        "data_digest_same": before["data_digest"] == after["data_digest"],
        "data_counts_same": before["counts"] == after["counts"],
        "index_delta_bytes": total_index_bytes(after["indexes"]) - total_index_bytes(before["indexes"]),
    }


def main() -> int:
    if ARGS.mode == "prepare":
        result = do_prepare()
    else:
        result = do_upgrade()
    ARGS.out.parent.mkdir(parents=True, exist_ok=True)
    ARGS.out.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({key: result[key] for key in result if key not in ("before", "after", "indexes", "data_digest")}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
