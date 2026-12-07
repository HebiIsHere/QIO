"""迁移 87（R29-B）：卡片归档 + 消息引用（契约 docs/multi-board-20261207-contract.md §3.1）。

只追加、不改历史迁移：本模块只提供 DDL，由主 Agent 在 storage/schema.py 里登记为
迁移 87，并在 migrate.REQUIRED_OBJECTS 里按对象登记（建议值见本文件末尾）。

表语义
------
interactive_card_archives
* 一行 = 一张卡片在某一版**内容**上的归档。内容版本号由内容哈希决定（见
  interactive/card_references.py）：同一 (board_id, card_id, content_hash) 只允许
  一条归档（唯一索引），内容变化才 +1；位置 / 缩放 / 参与 / 隐藏 / 折叠 / 书签 /
  选择 / display / 对象 version 都不进内容哈希，因此不产生新版本。
* content_version 在 (board_id, card_id) 内单调递增；UNIQUE(board_id, card_id,
  content_version) 防止并发插入同一版本。
* title / kind / content / meta_json / material_json 是归档时的内容快照；删除当前卡
  不清归档（历史仍可读）。
* attachment_id 指向 attachments 里 QIO **真实托管副本**（服务端确认副本文件存在）；
  没有副本（引用本地文件 / 清理后）时为空串，来源事实留在 source_json.file。
* source_json 记录归档来源（board / card / 对象版本 / 文件身份 / 归档入口），
  **不含存储路径**（接口不返回路径）。
* topic_id 可空：旧数据 / 未绑定话题的板面没有真实话题身份，不推断。

interactive_message_card_refs
* 一行 = 一条消息引用一份归档。UNIQUE(message_id, archive_id) 让重复引用幂等
  （重试不重复挂载、不重复归档）。
* state 只有 active / detached：移除引用只改本条 state='detached'，
  不删归档、不影响别的消息。
* 归档与关联由 card_references.archive_card + attach_to_message 在同一事务里写；
  写失败回滚，原消息保留，可整体重试。

迁移纪律：schema.py 把 MIGRATION 追加进 MIGRATIONS（87），补偿 88 重放
COMPENSATION_DDL（纯 CREATE，不改数据）。本模块的 apply() 只给定向测试 /
独立集成方使用，不写 schema_version。
"""

from __future__ import annotations

import sqlite3

from agent.storage.db import transaction

ARCHIVES_TABLE = "interactive_card_archives"
REFS_TABLE = "interactive_message_card_refs"

CARD_ARCHIVES_DDL: list[str] = [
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
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_card_archives_content "
    "ON interactive_card_archives(board_id, card_id, content_hash)",
    "CREATE INDEX IF NOT EXISTS idx_card_archives_card "
    "ON interactive_card_archives(board_id, card_id, content_version DESC)",
]

MESSAGE_CARD_REFS_DDL: list[str] = [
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
    "CREATE INDEX IF NOT EXISTS idx_message_card_refs_message "
    "ON interactive_message_card_refs(message_id)",
    "CREATE INDEX IF NOT EXISTS idx_message_card_refs_archive "
    "ON interactive_message_card_refs(archive_id)",
]

#: 迁移 87 的全部语句（建两张表 + 四个索引；纯 DDL，无数据回填）。
MIGRATION: tuple[int, list[str]] = (
    87,
    list(CARD_ARCHIVES_DDL) + list(MESSAGE_CARD_REFS_DDL),
)

#: 补偿 88 重放的建对象语句（与迁移 87 同一份，全部 IF NOT EXISTS，可重复重放）。
COMPENSATION_DDL: list[str] = list(CARD_ARCHIVES_DDL) + list(MESSAGE_CARD_REFS_DDL)

#: 建议主 Agent 合入 migrate.REQUIRED_OBJECTS 的条目（本模块不改 migrate.py）。
#: 只列「补偿能补回来」的对象；UNIQUE 约束的隐式索引名字不可依赖，不列入。
REQUIRED_OBJECTS: dict[str, tuple[str, ...]] = {
    "tables": (ARCHIVES_TABLE, REFS_TABLE),
    "columns": (),
    "indexes": (
        "idx_card_archives_content",
        "idx_card_archives_card",
        "idx_message_card_refs_message",
        "idx_message_card_refs_archive",
    ),
}


def apply(conn: sqlite3.Connection) -> None:
    """对一条连接执行本迁移（定向测试 / 独立集成用；不写 schema_version）。"""
    with transaction(conn):
        for statement in MIGRATION[1]:
            conn.execute(statement)
