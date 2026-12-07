# -*- coding: utf-8 -*-
"""R29 独立验收：真实数据种子（只写真实表 / 真实服务，不是假 UI 数据）。

在隔离数据目录里建：
* 两个真实话题（各一个开放片段 + 真实消息）；
* 每话题一块真实板面（文字卡 + 文件卡；文字卡有 8 个内容版本）；
* 通过 interactive/card_references 真实归档 + 关联引用：
  - 历史卡第 7 版引用（第 8 版是当前卡、不参与）；
  - 同名不同副本两张卡各自引用；
  - 文件卡 readable；另一个文件卡清理后 cleaned。
输出 docs/r29-evidence/seed-facts.json 供浏览器验收脚本使用。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend" / "src"))
DATA_DIR = ROOT / "_evidence-data"
os.environ["QIO_DATA_DIR"] = str(DATA_DIR)

from fastapi.testclient import TestClient  # noqa: E402

from agent.api.server import create_app  # noqa: E402
from agent.config import Settings  # noqa: E402
from agent.credentials.store import MemoryKeyring  # noqa: E402
from agent.interactive import board_store, card_references, models  # noqa: E402
from agent.storage.db import connect  # noqa: E402
from agent.storage.migrate import apply_migrations  # noqa: E402

OUT = ROOT / "docs" / "r29-evidence" / "seed-facts.json"


def main() -> int:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    (DATA_DIR / "attachments").mkdir(parents=True, exist_ok=True)
    settings = Settings(data_dir=DATA_DIR)
    conn = connect(settings.db_path)
    apply_migrations(conn)
    app = create_app(settings, conn)
    facts: dict = {"dataDir": str(DATA_DIR), "topics": {}, "boards": {}, "messages": {},
                   "cards": {}, "refs": []}
    with TestClient(app) as client:
        ctx = client.app.state.ctx
        ctx.credentials._kr = MemoryKeyring()

        def new_topic(name: str) -> str:
            return ctx.topics.nodes.create_topic(name).id

        def say(topic_id: str, role: str, content: str) -> str:
            mid, _closed = ctx.memory.append_message(topic_id=topic_id, role=role, content=content)
            return mid

        def text_card(card_id: str, title: str, content: str, *, x: float, y: float,
                      participation: str = "included") -> dict:
            card = models.new_card("text", content, id=card_id, participation=participation)
            card["meta"] = {"title": title}
            card["x"], card["y"] = x, y
            card["w"], card["h"] = 260.0, 150.0
            return card

        def save(board_id: str, cards: list[dict]) -> dict:
            state = models.empty_state(board_id)
            state["cards"] = cards
            return board_store.save_board(conn, board_id, state, reason="r29-acceptance-seed")["state"]

        def archive(board_id: str, topic_id: str, card_id: str, state: dict) -> dict:
            return card_references.archive_card(
                conn, board_id=board_id, topic_id=topic_id, card_id=card_id,
                state=state, source="model", attachments=ctx.attachments,
            )

        def attach(msg_id: str, board_id: str, topic_id: str, archive_id: str) -> dict:
            rows = card_references.attach_to_message(
                conn, message_id=msg_id, board_id=board_id, topic_id=topic_id,
                archives=[archive_id], source="model", attachments=ctx.attachments,
            )
            facts["refs"].append({"messageId": msg_id, "archiveId": archive_id,
                                  "refId": rows[0]["refId"], "cardId": rows[0]["cardId"],
                                  "version": rows[0]["version"]})
            return rows[0]

        def file_card(card_id: str, title: str, attachment, *, content: str,
                      x: float, y: float) -> dict:
            card = models.new_card("file", content, id=card_id, participation="included")
            card["meta"] = {"title": title, "file": {
                "name": attachment.original_name,
                "size": int(attachment.size_bytes),
                "attachmentId": attachment.id,
            }}
            card["x"], card["y"] = x, y
            card["w"], card["h"] = 240.0, 140.0
            return card

        # ---- 话题甲 ----
        topic_a = new_topic("R29 验收话题甲")
        board_a = board_store.ensure_topic_board(conn, topic_a)["boardId"]
        msg_a_user = say(topic_a, "user", "这条消息讨论历史说明卡：请读第 7 版。")
        msg_a_assistant = say(topic_a, "assistant", "我读到的第 7 版内容如下；第 8 版当前不参与。")

        # 历史卡 8 个内容版本（第 7 版挂到真实消息；第 8 版是当前卡、不参与）
        history_versions: list[dict] = []
        for version in range(1, 9):
            content = "历史说明卡：第%d版正文（版本%d，真实内容不同）" % (version, version)
            state = save(board_a, [text_card("c_history", "历史说明卡", content,
                                             x=40.0, y=40.0,
                                             participation="excluded" if version == 8 else "included")])
            archived = archive(board_a, topic_a, "c_history", state)
            history_versions.append({"version": archived["version"],
                                     "archiveId": archived["archiveId"],
                                     "content": content})
        attach(msg_a_user, board_a, topic_a, history_versions[6]["archiveId"])
        attach(msg_a_assistant, board_a, topic_a, history_versions[6]["archiveId"])

        # 同名不同副本：标题相同、正文不同，各自独立归档
        for card_id, content, x in (("c_copy_a", "同名卡副本 A：月相观测记录", 340.0),
                                    ("c_copy_b", "同名卡副本 B：潮汐观测记录", 640.0)):
            state = save(board_a, [text_card(card_id, "同名观测卡", content, x=x, y=40.0)])
            archived = archive(board_a, topic_a, card_id, state)
            target_msg = say(topic_a, "assistant", "讨论到了「同名观测卡」的一个副本：%s" % content)
            attach(target_msg, board_a, topic_a, archived["archiveId"])

        # 文件卡：readable
        source_file = DATA_DIR / "验收材料-alpha.txt"
        source_file.write_text("R29 验收真实文件卡内容 alpha\n", encoding="utf-8")
        prepared = ctx.attachments.prepare(str(source_file), topic_id=topic_a)
        ready = ctx.attachments.run_prepare(prepared.id)
        assert ready.state == "ready", ready.state
        file_card_ok = file_card("c_file_ok", "验收材料卡", ready,
                                 content="这张文件材料用于验收引用侧栏", x=40.0, y=240.0)
        state = save(board_a, [file_card_ok])
        archived_file = archive(board_a, topic_a, "c_file_ok", state)
        msg_a_file = say(topic_a, "assistant", "我把这份文件材料归档到了引用里。")
        attach(msg_a_file, board_a, topic_a, archived_file["archiveId"])

        # 文件卡：清理后只剩标题（cleaned）
        clean_source = DATA_DIR / "验收材料-cleaned.txt"
        clean_source.write_text("R29 待清理文件内容 beta\n", encoding="utf-8")
        prepared_clean = ctx.attachments.prepare(str(clean_source), topic_id=topic_a)
        ready_clean = ctx.attachments.run_prepare(prepared_clean.id)
        assert ready_clean.state == "ready", ready_clean.state
        clean_card = file_card("c_file_clean", "已清理材料卡", ready_clean,
                               content="清理后应只显示历史标题", x=340.0, y=240.0)
        state = save(board_a, [clean_card])
        archived_clean = archive(board_a, topic_a, "c_file_clean", state)
        msg_a_clean = say(topic_a, "assistant", "这份材料后来被清理了，只剩历史标题。")
        attach(msg_a_clean, board_a, topic_a, archived_clean["archiveId"])
        ctx.attachments.delete(ready_clean.id)

        # 最终板面：历史卡第 8 版（不参与）+ 两个副本 + 文件卡
        final_cards = [
            text_card("c_history", "历史说明卡", "历史说明卡：第8版正文（当前卡、未参与）",
                      x=40.0, y=40.0, participation="excluded"),
            text_card("c_copy_a", "同名观测卡", "同名卡副本 A：月相观测记录", x=340.0, y=40.0),
            text_card("c_copy_b", "同名观测卡", "同名卡副本 B：潮汐观测记录", x=640.0, y=40.0),
            file_card_ok,
            clean_card,
        ]
        final_state = save(board_a, final_cards)

        facts["topics"]["A"] = {"id": topic_a, "name": "R29 验收话题甲"}
        facts["boards"]["A"] = board_a
        facts["messages"]["A"] = {
            "user": msg_a_user, "assistant": msg_a_assistant,
            "file": msg_a_file, "cleaned": msg_a_clean,
        }
        facts["cards"]["historyVersions"] = history_versions
        facts["cards"]["fileReadable"] = {"cardId": "c_file_ok", "attachmentId": ready.id}
        facts["cards"]["fileCleaned"] = {"cardId": "c_file_clean", "attachmentId": ready_clean.id}
        facts["historyCardCurrentContent"] = "历史说明卡：第8版正文（当前卡、未参与）"

        # ---- 话题乙 ----
        topic_b = new_topic("R29 验收话题乙")
        board_b = board_store.ensure_topic_board(conn, topic_b)["boardId"]
        msg_b = say(topic_b, "user", "乙话题的讨论从这里开始。")
        state_b = save(board_b, [
            text_card("c_b1", "乙话题卡", "乙话题板的真实正文", x=60.0, y=60.0),
        ])
        archived_b = archive(board_b, topic_b, "c_b1", state_b)
        attach(msg_b, board_b, topic_b, archived_b["archiveId"])
        facts["topics"]["B"] = {"id": topic_b, "name": "R29 验收话题乙"}
        facts["boards"]["B"] = board_b
        facts["messages"]["B"] = {"user": msg_b}

        # 真实服务端回读核对（不是自己造一份假摘要）
        page = client.get("/api/fragments/%s/messages" % _fragment_of(conn, msg_a_user)).json()
        facts["serverCheck"] = {
            "topicAMessageCount": len(page.get("messages", [])),
            "firstCardRefs": [m.get("cardRefs") for m in page.get("messages", []) if m.get("cardRefs")],
            "stateVersionA": final_state.get("seq"),
            "cleanAvailability": card_references.reference_detail(
                conn, facts["refs"][-1]["refId"], attachments=ctx.attachments)["availability"],
        }

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(facts, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"ok": True, "facts": str(OUT),
                      "topics": facts["topics"], "boards": facts["boards"]},
                     ensure_ascii=False))
    return 0


def _fragment_of(conn, message_id: str) -> str:
    row = conn.execute("SELECT fragment_id FROM messages WHERE id = ?", (message_id,)).fetchone()
    return str(row["fragment_id"])


if __name__ == "__main__":
    raise SystemExit(main())
