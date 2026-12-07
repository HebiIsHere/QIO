# -*- coding: utf-8 -*-
"""R29-B：卡片归档版本与消息引用关联（迁移 87 + 补偿 88 的建对象部分）。

契约：docs/multi-board-20261207-contract.md §3.1。

只追加：归档保存当时可显示的内容版本；消息关联保存真实 message_id 与归档版本。
同一 (board, card, content_version) 唯一；同一消息同一归档唯一（重复引用去重）。
"""

from __future__ import annotations

MIGRATION: tuple[int, list[str]] = (
    87,
    [
        """
        CREATE TABLE IF NOT EXISTS interactive_card_archives (
            id               TEXT PRIMARY KEY,
            board_id         TEXT NOT NULL,
            topic_id         TEXT,
            card_id          TEXT NOT NULL,
            content_version  INTEGER NOT NULL,
            title            TEXT NOT NULL,
            kind             TEXT NOT NULL,
            content          TEXT NOT NULL DEFAULT '',
            meta_json        TEXT NOT NULL DEFAULT '{}',
            material_json    TEXT NOT NULL DEFAULT '{}',
            content_hash     TEXT NOT NULL,
            attachment_id    TEXT,
            source_json      TEXT NOT NULL DEFAULT '{}',
            archived_at      TEXT NOT NULL,
            UNIQUE (board_id, card_id, content_version)
        )
        """,
        """
        CREATE UNIQUE INDEX IF NOT EXISTS idx_card_archives_content
            ON interactive_card_archives(board_id, card_id, content_hash)
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_card_archives_card
            ON interactive_card_archives(board_id, card_id, content_version DESC)
        """,
        """
        CREATE TABLE IF NOT EXISTS interactive_message_card_refs (
            id         TEXT PRIMARY KEY,
            message_id TEXT NOT NULL REFERENCES messages(id),
            archive_id TEXT NOT NULL REFERENCES interactive_card_archives(id),
            board_id   TEXT NOT NULL,
            topic_id   TEXT,
            source     TEXT NOT NULL DEFAULT 'model',
            state      TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL,
            UNIQUE (message_id, archive_id)
        )
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_message_card_refs_message
            ON interactive_message_card_refs(message_id)
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_message_card_refs_archive
            ON interactive_message_card_refs(archive_id)
        """,
    ],
)

COMPENSATION_DDL: list[str] = list(MIGRATION[1])
