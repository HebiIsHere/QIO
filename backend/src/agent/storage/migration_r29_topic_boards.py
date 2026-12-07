# -*- coding: utf-8 -*-
"""R29-A：话题—板绑定（迁移 85 + 补偿 86 的建对象部分）。

契约：docs/multi-board-20261207-contract.md §2.1。

只追加：一个真实话题最多一块板，`topic_id` 为主键、`board_id` 唯一。
既有未绑定板保持原样（本迁移不写入任何数据行）。
"""

from __future__ import annotations

MIGRATION: tuple[int, list[str]] = (
    85,
    [
        """
        CREATE TABLE IF NOT EXISTS topic_boards (
            topic_id   TEXT PRIMARY KEY REFERENCES nodes(id),
            board_id   TEXT NOT NULL UNIQUE REFERENCES boards(id),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_topic_boards_board ON topic_boards(board_id)",
    ],
)

#: 补偿迁移只重放建对象语句（不改数据）。
COMPENSATION_DDL: list[str] = [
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
