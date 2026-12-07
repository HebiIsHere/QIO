# -*- coding: utf-8 -*-
"""R29 演示数据：真实话题 / 每话题一块板 / 卡片引用 / 星球讨论记录。

只写隔离数据目录（默认 D:\\qio-dev\\r29-integrate\\_r29-data），不碰正式数据。
用法：
    $env:QIO_DATA_DIR='D:\\qio-dev\\r29-integrate\\_r29-data'
    python scripts\r29_seed.py
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

DATA_DIR = Path(os.environ.get("QIO_DATA_DIR") or (Path(__file__).resolve().parents[1] / "_r29-data"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend" / "src"))

from agent.interactive import board_store, card_references, models  # noqa: E402
from agent.interactive import text_card as text_card_module  # noqa: E402
from agent.storage.migrate import apply_migrations  # noqa: E402


def now(offset_min: int = 0) -> str:
    return (datetime.now(timezone.utc) + timedelta(minutes=offset_min)).isoformat()


def nid(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def connect() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DATA_DIR / "app.db", timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    apply_migrations(conn)
    return conn


def set_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
        (key, value, now()),
    )


def clear_old(conn: sqlite3.Connection) -> None:
    rows = conn.execute("SELECT id FROM nodes WHERE type='topic' AND name LIKE 'R29-%'").fetchall()
    for row in rows:
        tid = row["id"]
        for frag in conn.execute("SELECT id FROM fragments WHERE topic_id=?", (tid,)).fetchall():
            conn.execute("DELETE FROM messages WHERE fragment_id=?", (frag["id"],))
            conn.execute("DELETE FROM memory_index WHERE fragment_id=?", (frag["id"],))
        conn.execute("DELETE FROM fragments WHERE topic_id=?", (tid,))
        conn.execute("DELETE FROM topic_boards WHERE topic_id=?", (tid,))
        conn.execute("DELETE FROM nodes WHERE id=?", (tid,))
    conn.commit()


def make_topic(conn: sqlite3.Connection, name: str, summary: str, messages: list[tuple[str, str]]):
    stamp = now(-120)
    topic_id = nid("topic")
    conn.execute(
        "INSERT INTO nodes (id, type, name, meta, created_at, updated_at) VALUES (?, 'topic', ?, '{}', ?, ?)",
        (topic_id, name, stamp, stamp),
    )
    frag_id = nid("frag")
    conn.execute(
        "INSERT INTO fragments (id, topic_id, summary, summary_version, created_at, closed_at) "
        "VALUES (?, ?, ?, 1, ?, ?)",
        (frag_id, topic_id, summary, stamp, stamp),
    )
    msg_ids = []
    for index, (role, text) in enumerate(messages):
        mid = nid("msg")
        conn.execute(
            "INSERT INTO messages (id, fragment_id, role, content, content_type, raw, created_at) "
            "VALUES (?, ?, ?, ?, 'text', '{}', ?)",
            (mid, frag_id, role, text, now(-110 + index)),
        )
        conn.execute(
            "INSERT INTO memory_index (id, fragment_id, topic_id, entity_ids, keywords, title, token_estimate, created_at) "
            "VALUES (?, ?, ?, '[]', '[]', ?, ?, ?)",
            (nid("mi"), frag_id, topic_id, summary[:20], 30, now(-110 + index)),
        )
        msg_ids.append(mid)
    return topic_id, frag_id, msg_ids


def make_board(conn: sqlite3.Connection, topic_id: str, cards: list[dict]) -> str:
    resolved = board_store.ensure_topic_board(conn, topic_id, title=None)
    board_id = resolved["boardId"]
    state = models.empty_state(board_id)
    state["cards"] = cards
    board_store.save_board(conn, board_id, state, reason="r29-seed")
    return board_id


def text_card(title: str, body: str, x: float, y: float, w: float = 360, h: float = 210) -> dict:
    card = text_card_module.new_text_card("# " + title + "\n\n" + body, checked=True)
    card["id"] = nid("card")
    card["x"], card["y"], card["w"], card["h"] = x, y, w, h
    card["meta"]["title"] = title
    return card


def main() -> None:
    conn = connect()
    clear_old(conn)
    # 直接进入应用，不强制展开首次引导
    set_setting(conn, "onboarding.done", "1")
    set_setting(conn, "onboarding.wizard_seen", "1")
    set_setting(conn, "onboarding.welcome_version", "0.3.6")

    t1, f1, m1 = make_topic(
        conn,
        "R29-多板与话题转场",
        "同一个话题的普通对话与互动对话共享讨论记录，切换话题时切到对应板面。",
        [
            ("user", "这三张卡怎么串起来？"),
            ("assistant", "一张讲讨论记录，一张讲转场三段，一张讲卡片历史引用。"),
        ],
    )
    t2, f2, m2 = make_topic(
        conn,
        "R29-引用示例",
        "历史引用冻结当时版本，引用侧栏默认打开当时的那一版。",
        [("user", "第 7 版和第 8 版分别是什么？")],
    )
    t3, f3, m3 = make_topic(
        conn,
        "R29-星球导航",
        "星球页继续讨论与话题点投影，沿用既有导航入口。",
        [("user", "从星球继续讨论这个话题。")],
    )

    card_a = text_card("讨论记录", "普通对话与互动对话共用同一话题讨论记录；板面按真实 topic_id 解析。", 180, 160)
    card_b = text_card("转场三段", "旧板收束 800ms → 星球转向 920ms → 目标板展开 800ms，主轨迹非线性。", 620, 160)
    card_c = text_card("卡片历史引用", "引用冻结当时版本，历史版与当前参与状态分别判定。", 180, 460)
    board1 = make_board(conn, t1, [card_a, card_b, card_c])

    card_d = text_card("同名不同副本", "第一份副本：讨论记录里的第 7 版。", 220, 180)
    card_e = text_card("引用侧栏", "默认打开当时版本；文件清理后只显示历史标题。", 660, 180)
    make_board(conn, t2, [card_d, card_e])

    card_f = text_card("星球继续讨论", "沿用既有 continueFrom 与导航 API，不新增切题按钮。", 260, 220)
    make_board(conn, t3, [card_f])

    # 话题 1 的两条消息带真实卡片引用（脱离 UI 也能在接口与胶囊里看到）
    refs = card_references.archive_and_attach(
        conn,
        board_id=board1,
        topic_id=t1,
        message_id=m1[0],
        cards=[card_a, card_b],
        source="model",
    )
    # 话题 2 一条引用，用于星球筛选
    card_references.archive_and_attach(
        conn,
        board_id=board_store.ensure_topic_board(conn, t2)["boardId"],
        topic_id=t2,
        message_id=m2[0],
        cards=[card_d],
        source="model",
    )

    conn.execute("DELETE FROM cursor WHERE anchor_type IN ('active','history')")
    conn.execute(
        "INSERT INTO cursor (id, topic_id, fragment_id, anchor_type, updated_at) VALUES (?, ?, ?, 'active', ?)",
        (nid("cur"), t1, f1, now()),
    )
    conn.commit()
    print(json.dumps({
        "topicIds": [t1, t2, t3],
        "boards": [board1],
        "messages": {"t1": m1, "t2": m2, "t3": m3},
        "fragments": {"t1": f1, "t2": f2, "t3": f3},
        "refs": [r["refId"] for r in refs],
        "dataDir": str(DATA_DIR),
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
