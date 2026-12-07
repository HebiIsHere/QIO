"""迁移 85（R29-A）：话题—板绑定（契约 docs/multi-board-20261207-contract.md §2.1）。

只追加、不改历史迁移。本文件是 **A 的迁移草案**：主 Agent 在 `storage/schema.py` 里
登记 `MIGRATIONS.append(MIGRATION)`，并写补偿入口 86（= 补偿 84 的全部语句 +
`COMPENSATION_DDL`）；A 不直接改 `schema.py` / `migrate.py`。

表语义
------
topic_boards
* 一行 = 「一个真实话题 → 一块板面」的绑定事实；`topic_id` 主键保证一个话题只有一块板。
* `board_id` 唯一：同一块板面不能被两个话题共用（否则两个话题的讨论记录会串板）。
* 既有未绑定板原样保留：本迁移**不回填、不推断、不拆分、不清空**任何既有板面；
  只有真实话题第一次解析时，才按确定性 id 新建属于它的板面（见 board_store.ensure_topic_board）。
* `created_at` / `updated_at` 是绑定行的建立 / 最近一次确认时间；不参与板面内容版本。

迁移纪律：每条迁移在 apply_migrations 的同一个事务里执行（语句 + schema_version 原子落盘）。
本模块的 `apply()` 只给定向测试 / 独立集成方使用，**不写 schema_version**，重复调用幂等。

REQUIRED_OBJECTS 条目建议（主 Agent 写入 `storage/migrate.py`）
------------------------------------------------------------
* tables：`topic_boards`
* indexes：`idx_topic_boards_board`
两项都必须在补偿入口 86 里有一条对应的 `CREATE ... IF NOT EXISTS` 语句，
否则「版本已登记但对象缺失」的存量库补不回来。
"""

from __future__ import annotations

import sqlite3

from agent.storage.db import transaction

TOPIC_BOARDS_TABLE = "topic_boards"
TOPIC_BOARDS_BOARD_INDEX = "idx_topic_boards_board"

#: 建对象语句（纯 CREATE ... IF NOT EXISTS；补偿入口逐条重放，不改任何数据行）。
TOPIC_BOARDS_DDL: list[str] = [
    """
    CREATE TABLE IF NOT EXISTS topic_boards (
        topic_id   TEXT PRIMARY KEY REFERENCES nodes(id),
        board_id   TEXT NOT NULL UNIQUE REFERENCES boards(id),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_topic_boards_board ON topic_boards(board_id)",
]

#: 迁移 85：只建对象；不回填、不改既有板面归属。
MIGRATION: tuple[int, list[str]] = (85, list(TOPIC_BOARDS_DDL))

#: 补偿入口 86 需要重放的建对象语句（与 MIGRATION 的语句一致：纯追加 DDL）。
COMPENSATION_DDL: list[str] = list(TOPIC_BOARDS_DDL)

#: 建议主 Agent 写入 migrate.REQUIRED_OBJECTS 的条目（按对象校验用）。
REQUIRED_OBJECTS_SUGGESTION: dict[str, tuple[str, ...]] = {
    "tables": (TOPIC_BOARDS_TABLE,),
    "indexes": (TOPIC_BOARDS_BOARD_INDEX,),
}


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
    ).fetchone()
    return row is not None


def _index_exists(conn: sqlite3.Connection, index: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = ?", (index,)
    ).fetchone()
    return row is not None


def _complete(conn: sqlite3.Connection) -> bool:
    return _table_exists(conn, TOPIC_BOARDS_TABLE) and _index_exists(
        conn, TOPIC_BOARDS_BOARD_INDEX
    )


def apply(conn: sqlite3.Connection) -> list[str]:
    """幂等应用迁移 85；返回本次真正执行的语句（对象已就位时返回空列表）。

    生产路径由 schema.py 统一应用；这里只给定向测试和被单独引用的集成方使用，
    **不写 schema_version**。重复调用不会重复建对象、也不会改任何数据行。
    """
    if _complete(conn):
        return []
    executed: list[str] = []
    with transaction(conn):
        if not _table_exists(conn, TOPIC_BOARDS_TABLE):
            conn.execute(TOPIC_BOARDS_DDL[0])
            executed.append(TOPIC_BOARDS_DDL[0])
        if not _index_exists(conn, TOPIC_BOARDS_BOARD_INDEX):
            conn.execute(TOPIC_BOARDS_DDL[1])
            executed.append(TOPIC_BOARDS_DDL[1])
    return executed


__all__ = [
    "TOPIC_BOARDS_TABLE",
    "TOPIC_BOARDS_BOARD_INDEX",
    "TOPIC_BOARDS_DDL",
    "MIGRATION",
    "COMPENSATION_DDL",
    "REQUIRED_OBJECTS_SUGGESTION",
    "apply",
]
