"""R29-A 定向测试：一话题一板（契约 docs/multi-board-20261207-contract.md §2）。

覆盖（A 的定向范围）：

* 迁移 85 草案：只建对象、幂等、补偿可重放；
* 未知话题 / 非话题节点（store 异常与 HTTP 状态各自分开）；
* 幂等解析：同一话题永远同一块板，且绝不落到默认板；
* 并发收敛：两个连接同时解析同一个话题，只建一块板；
* 更名不换板：节点改名后解析仍是同一块板（topicName 如实更新）；
* 归属核对：误用冲突零写入（PUT /state、POST /submissions 都不落库）；
* 未绑定板保留：既有板面内容不动、不推断归属、写入时带话题也不自动绑定；
* 补偿幂等：补偿语句重复重放不报错、不丢绑定，对象缺失时能补回。

只用真实 store 函数与真实 SQLite；HTTP 用例只挂 `interactive_store` 的 router
（不启动主循环、不调用任何模型）。迁移 85 在本分支尚未写入 schema.py，用例显式用
草案模块的 apply() 建对象（它不写 schema_version，与生产路径的语句一致）。
"""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from agent.api import interactive_store
from agent.interactive import board_store, models
from agent.storage import migration_r29_topic_boards as migration
from agent.storage.db import connect

TOPIC_A = "topic_alpha"
TOPIC_B = "topic_beta"
LEGACY_BOARD = "board_legacy"


# ---------------------------------------------------------------------------
# 夹具与工具
# ---------------------------------------------------------------------------


@pytest.fixture()
def conn(db_conn: sqlite3.Connection) -> sqlite3.Connection:
    """模板库克隆 + 显式应用迁移 85 草案（本分支不写 schema.py）。"""
    migration.apply(db_conn)
    return db_conn


@pytest.fixture()
async def client(conn: sqlite3.Connection):
    app = FastAPI()
    app.state.ctx = SimpleNamespace(conn=conn)
    app.include_router(interactive_store.router)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield http


def _stamp() -> str:
    return models.now_iso()


def add_node(conn: sqlite3.Connection, node_id: str, node_type: str, name: str) -> str:
    stamp = _stamp()
    conn.execute(
        "INSERT INTO nodes (id, type, name, meta, created_at, updated_at)"
        " VALUES (?, ?, ?, '{}', ?, ?)",
        (node_id, node_type, name, stamp, stamp),
    )
    return node_id


def add_topic(conn: sqlite3.Connection, topic_id: str = TOPIC_A, name: str = "话题 A") -> str:
    return add_node(conn, topic_id, "topic", name)


def count(conn: sqlite3.Connection, table: str) -> int:
    row = conn.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()
    return int(row["n"])


def empty_state(board_id: str = "", seq: int = 0) -> dict:
    return {
        "boardId": board_id,
        "seq": seq,
        "cards": [],
        "groups": [],
        "links": [],
        "selection": [],
    }


def _db_path(conn: sqlite3.Connection) -> str:
    row = conn.execute("PRAGMA database_list").fetchone()
    path = str(row["file"] or "")
    assert path, "测试库必须落在真实文件上（并发用例需要第二个连接）"
    return path


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
        ).fetchone()
        is not None
    )


def _index_exists(conn: sqlite3.Connection, index: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = ?", (index,)
        ).fetchone()
        is not None
    )


def _board_rows_before(conn: sqlite3.Connection) -> dict[str, int]:
    return {
        table: count(conn, table)
        for table in ("boards", "board_states", "board_state_snapshots", "board_submissions", "topic_boards")
    }


def test_dangling_topic_binding_is_repaired_on_existing_board_id_without_remapping(conn: sqlite3.Connection) -> None:
    """绑定行仍在而板面行丢失：确保入口只补同一 board_id，不重建绑定，不落到旧板。"""
    add_topic(conn, TOPIC_A, "话题 A")
    add_topic(conn, TOPIC_B, "话题 B")
    legacy = board_store.ensure_board(conn, board_id=LEGACY_BOARD)["id"]
    board_a = board_store.ensure_topic_board(conn, TOPIC_A)["boardId"]
    board_b = board_store.ensure_topic_board(conn, TOPIC_B)["boardId"]

    # 数据损坏：话题 A 的板面行被手工删除，绑定行仍指向这个 board_id。
    # 这个装置要绕过 board_states 的外键引用约束；SQLite 只能在事务外切换 FK 检查。
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert conn.in_transaction is False
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        conn.execute("DELETE FROM board_states WHERE board_id = ?", (board_a,))
        conn.execute("DELETE FROM boards WHERE id = ?", (board_a,))
    finally:
        conn.execute("PRAGMA foreign_keys = ON")
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1, "装置结束必须恢复外键检查"
    bindings_before = [tuple(row) for row in conn.execute(
        "SELECT topic_id, board_id FROM topic_boards ORDER BY topic_id"
    )]

    read_only = board_store.resolve_topic_board(conn, TOPIC_A)
    assert read_only["bound"] is False and read_only["boardId"] == ""
    assert [tuple(row) for row in conn.execute(
        "SELECT topic_id, board_id FROM topic_boards ORDER BY topic_id"
    )] == bindings_before, "只读解析不得悄悄补板或改绑"

    repaired = board_store.ensure_topic_board(conn, TOPIC_A)
    assert repaired["boardId"] == board_a != legacy, "修复沿用已绑定板 id，不能改用默认板或旧板"
    assert repaired["topicId"] == TOPIC_A
    assert repaired["created"] is False, "补建丢失的板面不是新建绑定"
    assert repaired["board"]["id"] == board_a
    assert board_store.board_of_topic(conn, TOPIC_A) == board_a
    assert board_store.topic_of_board(conn, board_a) == TOPIC_A
    assert board_store.topic_of_board(conn, legacy) is None
    assert board_store.board_of_topic(conn, TOPIC_B) == board_b
    assert [tuple(row) for row in conn.execute(
        "SELECT topic_id, board_id FROM topic_boards ORDER BY topic_id"
    )] == bindings_before, "修复只补板面，不改绑定行"
    assert conn.execute("SELECT seq FROM board_states WHERE board_id = ?", (board_a,)).fetchone()["seq"] == 0
    assert count(conn, "topic_boards") == 2 and count(conn, "boards") == 3

    # 已修好的话题板再 ensure 仍幂等；另一个话题不受影响、内容原样。
    again = board_store.ensure_topic_board(conn, TOPIC_A)
    assert again["boardId"] == board_a and again["created"] is False
    saved_b = board_store.save_board(conn, board_b, empty_state(board_b, 0), reason="existing_b")
    assert saved_b["seq"] == 1
    assert board_store.ensure_topic_board(conn, TOPIC_A)["boardId"] == board_a
    assert board_store.load_board(conn, board_b)["seq"] == 1


# ---------------------------------------------------------------------------
# 迁移 85 草案 + 补偿
# ---------------------------------------------------------------------------


def test_migration_85_creates_only_objects_and_is_idempotent(conn: sqlite3.Connection) -> None:
    assert migration.MIGRATION[0] == 85
    lowered = [" ".join(statement.split()).lower() for statement in migration.MIGRATION[1]]
    assert all(statement.startswith(("create table", "create index")) for statement in lowered)
    # 迁移 85 只建对象：不回填、不改任何既有行
    assert not any(
        statement.startswith(("insert", "update", "delete", "drop")) for statement in lowered
    )
    # 夹具已应用过一次：再调用不重复建对象、不写任何行
    assert migration.apply(conn) == []
    assert _table_exists(conn, "topic_boards")
    assert _index_exists(conn, "idx_topic_boards_board")
    # 建议主 Agent 写入 migrate.REQUIRED_OBJECTS 的条目与实际对象一致
    assert migration.REQUIRED_OBJECTS_SUGGESTION["tables"] == ("topic_boards",)
    assert migration.REQUIRED_OBJECTS_SUGGESTION["indexes"] == ("idx_topic_boards_board",)
    # 契约 §2.1 的列与约束（一个话题一块板、一块板只属于一个话题）
    columns = {
        str(row["name"]): row for row in conn.execute("PRAGMA table_info(topic_boards)")
    }
    assert set(columns) == {"topic_id", "board_id", "created_at", "updated_at"}
    assert int(columns["topic_id"]["pk"]) == 1
    assert int(columns["board_id"]["notnull"]) == 1
    unique_board = any(
        int(row["unique"]) == 1
        and any(
            str(col["name"]) == "board_id"
            for col in conn.execute(f"PRAGMA index_info({row['name']})")
        )
        for row in conn.execute("PRAGMA index_list(topic_boards)")
    )
    assert unique_board, "board_id 必须是唯一的（同一块板不能被两个话题共用）"


def test_duplicate_binding_is_rejected_by_schema(conn: sqlite3.Connection) -> None:
    add_topic(conn, TOPIC_A)
    add_topic(conn, TOPIC_B)
    board = board_store.ensure_topic_board(conn, TOPIC_A)["boardId"]
    stamp = _stamp()
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO topic_boards (topic_id, board_id, created_at, updated_at) VALUES (?, ?, ?, ?)",
            (TOPIC_A, "board_other", stamp, stamp),  # 一个话题第二块板
        )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO topic_boards (topic_id, board_id, created_at, updated_at) VALUES (?, ?, ?, ?)",
            (TOPIC_B, board, stamp, stamp),  # 同一块板第二个话题
        )


def test_compensation_ddl_is_idempotent_and_preserves_bindings(conn: sqlite3.Connection) -> None:
    add_topic(conn)
    bound = board_store.ensure_topic_board(conn, TOPIC_A)["boardId"]
    # 补偿入口（86）逐条重放建对象语句：重复重放不报错、不丢绑定、不改行
    for _ in range(2):
        for statement in migration.COMPENSATION_DDL:
            conn.execute(statement)
    assert board_store.board_of_topic(conn, TOPIC_A) == bound
    assert count(conn, "topic_boards") == 1
    # 对象被删后补偿能补回来（只建对象，不重建数据）
    conn.execute("DROP INDEX IF EXISTS idx_topic_boards_board")
    for statement in migration.COMPENSATION_DDL:
        conn.execute(statement)
    assert _index_exists(conn, "idx_topic_boards_board")
    assert board_store.board_of_topic(conn, TOPIC_A) == bound
    conn.execute("DROP TABLE IF EXISTS topic_boards")
    for statement in migration.COMPENSATION_DDL:
        conn.execute(statement)
    assert _table_exists(conn, "topic_boards")


# ---------------------------------------------------------------------------
# 未知话题 / 非话题节点
# ---------------------------------------------------------------------------


def test_unknown_topic_is_rejected_without_creating_anything(conn: sqlite3.Connection) -> None:
    before = _board_rows_before(conn)
    with pytest.raises(board_store.TopicNotFound):
        board_store.resolve_topic_board(conn, "topic_missing")
    with pytest.raises(board_store.TopicNotFound):
        board_store.ensure_topic_board(conn, "topic_missing")
    assert _board_rows_before(conn) == before
    assert conn.execute("SELECT 1 FROM boards WHERE id = ?", (models.DEFAULT_BOARD_ID,)).fetchone() is None


def test_non_topic_node_is_rejected(conn: sqlite3.Connection) -> None:
    add_node(conn, "ent_one", "entity", "实体甲")
    add_node(conn, "user_root", "user", "用户")
    before = _board_rows_before(conn)
    for node_id in ("ent_one", "user_root"):
        with pytest.raises(board_store.NotATopic):
            board_store.resolve_topic_board(conn, node_id)
        with pytest.raises(board_store.NotATopic):
            board_store.ensure_topic_board(conn, node_id)
    assert _board_rows_before(conn) == before


async def test_api_unknown_topic_is_404_and_non_topic_is_409(
    client: httpx.AsyncClient, conn: sqlite3.Connection
) -> None:
    missing = await client.get("/api/interactive/topics/topic_missing/board")
    assert missing.status_code == 404
    assert missing.json()["error"] == "topic_not_found"

    add_node(conn, "ent_one", "entity", "实体甲")
    not_topic = await client.get("/api/interactive/topics/ent_one/board")
    assert not_topic.status_code == 409
    assert not_topic.json()["error"] == "not_a_topic"

    # 两个拒绝都没有建板 / 建绑定
    assert count(conn, "boards") == 0
    assert count(conn, "topic_boards") == 0


# ---------------------------------------------------------------------------
# 幂等解析 / 不落默认板 / 更名不换板
# ---------------------------------------------------------------------------


def test_ensure_is_idempotent_and_never_uses_default_board(conn: sqlite3.Connection) -> None:
    add_topic(conn, TOPIC_A)
    first = board_store.ensure_topic_board(conn, TOPIC_A)
    assert first["created"] is True
    assert first["topicId"] == TOPIC_A
    assert first["boardId"] == board_store.topic_board_id(TOPIC_A)
    assert first["boardId"] != models.DEFAULT_BOARD_ID
    assert first["board"]["id"] == first["boardId"]
    assert count(conn, "boards") == 1
    assert count(conn, "topic_boards") == 1
    assert (
        conn.execute("SELECT 1 FROM boards WHERE id = ?", (models.DEFAULT_BOARD_ID,)).fetchone()
        is None
    ), "话题板解析绝不允许顺手建默认板"

    boards_before = count(conn, "boards")
    second = board_store.ensure_topic_board(conn, TOPIC_A)
    assert second["created"] is False
    assert second["boardId"] == first["boardId"]
    assert count(conn, "boards") == boards_before == 1
    assert count(conn, "topic_boards") == 1
    assert board_store.board_of_topic(conn, TOPIC_A) == first["boardId"]
    assert board_store.topic_of_board(conn, first["boardId"]) == TOPIC_A

    # 只读解析：不创建任何行
    rows_before = _board_rows_before(conn)
    resolved = board_store.resolve_topic_board(conn, TOPIC_A)
    assert resolved["topicId"] == TOPIC_A
    assert resolved["topicName"] == "话题 A"
    assert resolved["boardId"] == first["boardId"]
    assert resolved["created"] is False
    assert resolved["bound"] is True
    assert _board_rows_before(conn) == rows_before


def test_resolve_unbound_topic_reports_no_board_without_creating(
    conn: sqlite3.Connection,
) -> None:
    add_topic(conn, TOPIC_A)
    before = _board_rows_before(conn)
    resolved = board_store.resolve_topic_board(conn, TOPIC_A)
    assert resolved["boardId"] == ""
    assert resolved["bound"] is False
    assert resolved["created"] is False
    assert _board_rows_before(conn) == before, "只读解析不许建板或建绑定"


def test_topic_rename_keeps_the_same_board(conn: sqlite3.Connection) -> None:
    add_topic(conn, TOPIC_A, name="旧话题名")
    first = board_store.ensure_topic_board(conn, TOPIC_A)
    conn.execute(
        "UPDATE nodes SET name = ?, updated_at = ? WHERE id = ?",
        ("新话题名", _stamp(), TOPIC_A),
    )
    resolved = board_store.resolve_topic_board(conn, TOPIC_A)
    assert resolved["topicName"] == "新话题名"
    assert resolved["boardId"] == first["boardId"]
    assert count(conn, "topic_boards") == 1
    again = board_store.ensure_topic_board(conn, TOPIC_A)
    assert again["created"] is False
    assert again["boardId"] == first["boardId"]
    assert again["topicName"] == "新话题名"


def test_two_topics_get_two_distinct_boards(conn: sqlite3.Connection) -> None:
    add_topic(conn, TOPIC_A, "话题 A")
    add_topic(conn, TOPIC_B, "话题 B")
    board_a = board_store.ensure_topic_board(conn, TOPIC_A)["boardId"]
    board_b = board_store.ensure_topic_board(conn, TOPIC_B)["boardId"]
    assert board_a != board_b
    assert board_store.board_of_topic(conn, TOPIC_A) == board_a
    assert board_store.board_of_topic(conn, TOPIC_B) == board_b
    assert board_store.topic_of_board(conn, board_b) == TOPIC_B
    assert count(conn, "topic_boards") == 2


# ---------------------------------------------------------------------------
# 并发收敛
# ---------------------------------------------------------------------------


def test_concurrent_ensure_converges_to_one_board(conn: sqlite3.Connection) -> None:
    add_topic(conn, TOPIC_A)
    db_path = Path(_db_path(conn))
    start = threading.Barrier(2)
    results: list[str] = []
    errors: list[BaseException] = []

    def worker() -> None:
        worker_conn = connect(db_path)
        try:
            start.wait(timeout=10)
            results.append(board_store.ensure_topic_board(worker_conn, TOPIC_A)["boardId"])
        except BaseException as exc:  # noqa: BLE001 - 线程内异常带回主线程断言
            errors.append(exc)
        finally:
            worker_conn.close()

    threads = [threading.Thread(target=worker, daemon=True) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
        assert not thread.is_alive(), "并发解析没有在超时内结束"

    assert not errors, f"并发解析报错：{errors!r}"
    assert len(results) == 2
    assert len(set(results)) == 1, f"并发解析收敛失败，得到了不同的板面：{results!r}"
    assert results[0] == board_store.topic_board_id(TOPIC_A)
    assert count(conn, "topic_boards") == 1
    assert count(conn, "boards") == 1


# ---------------------------------------------------------------------------
# 归属核对（只读规则）
# ---------------------------------------------------------------------------


def test_board_topic_conflict_rules(conn: sqlite3.Connection) -> None:
    add_topic(conn, TOPIC_A, "话题 A")
    add_topic(conn, TOPIC_B, "话题 B")
    board = board_store.ensure_topic_board(conn, TOPIC_A)["boardId"]
    assert board_store.board_topic_conflict(conn, board, TOPIC_A) is None
    # 板已绑定但请求没带话题：兼容旧客户端，放行（不推断）
    assert board_store.board_topic_conflict(conn, board, None) is None
    assert board_store.board_topic_conflict(conn, board, "") is None
    reason = board_store.board_topic_conflict(conn, board, TOPIC_B)
    assert reason, "板已绑定而带的是别的话题必须返回冲突原因"
    assert TOPIC_A in reason and TOPIC_B in reason
    # 未绑定板 / 未知板：放行（既有未绑定板原样保留）
    legacy = board_store.ensure_board(conn, board_id=LEGACY_BOARD)
    assert board_store.board_topic_conflict(conn, legacy["id"], TOPIC_B) is None
    assert board_store.board_topic_conflict(conn, "board_missing", TOPIC_B) is None


async def test_put_state_rejects_topic_mismatch_with_zero_writes(
    client: httpx.AsyncClient, conn: sqlite3.Connection
) -> None:
    add_topic(conn, TOPIC_A, "话题 A")
    add_topic(conn, TOPIC_B, "话题 B")
    board = board_store.ensure_topic_board(conn, TOPIC_A)["boardId"]
    seq_before = board_store.saved_seq(conn, board)
    assert seq_before == 0
    rows_before = _board_rows_before(conn)

    rejected = await client.put(
        f"/api/interactive/boards/{board}/state",
        json={"state": empty_state(board, 0), "reason": "op", "topicId": TOPIC_B},
    )
    assert rejected.status_code == 409
    detail = rejected.json()["detail"]
    assert detail["error"] == "board_topic_mismatch"
    assert detail["boardId"] == board
    assert detail["boundTopicId"] == TOPIC_A
    assert detail["topicId"] == TOPIC_B
    assert isinstance(detail.get("reason"), str) and detail["reason"]
    # 零写入：版本、快照、板面行都没有变
    assert board_store.saved_seq(conn, board) == seq_before
    assert _board_rows_before(conn) == rows_before
    assert count(conn, "board_state_snapshots") == 0

    allowed = await client.put(
        f"/api/interactive/boards/{board}/state",
        json={"state": empty_state(board, 0), "reason": "op", "topicId": TOPIC_A},
    )
    assert allowed.status_code == 200, allowed.text
    assert allowed.json()["seq"] == 1
    assert board_store.saved_seq(conn, board) == 1


async def test_submission_rejects_topic_mismatch_with_zero_writes(
    client: httpx.AsyncClient, conn: sqlite3.Connection
) -> None:
    add_topic(conn, TOPIC_A, "话题 A")
    add_topic(conn, TOPIC_B, "话题 B")
    board = board_store.ensure_topic_board(conn, TOPIC_A)["boardId"]
    rows_before = _board_rows_before(conn)

    rejected = await client.post(
        f"/api/interactive/boards/{board}/submissions", json={"topicId": TOPIC_B}
    )
    assert rejected.status_code == 409
    detail = rejected.json()["detail"]
    assert detail["error"] == "board_topic_mismatch"
    assert detail["boundTopicId"] == TOPIC_A
    assert _board_rows_before(conn) == rows_before
    assert count(conn, "board_submissions") == 0
    assert board_store.saved_seq(conn, board) == 0


# ---------------------------------------------------------------------------
# 未绑定板保留
# ---------------------------------------------------------------------------


async def test_unbound_board_is_preserved_and_never_auto_bound(
    client: httpx.AsyncClient, conn: sqlite3.Connection
) -> None:
    legacy = board_store.ensure_board(conn, board_id=LEGACY_BOARD, title="旧板")
    card = models.new_card("text", "旧板正文")
    card["id"] = "card_legacy"
    saved = board_store.save_board(
        conn,
        legacy["id"],
        {
            **empty_state(legacy["id"], 0),
            "cards": [card],
        },
        reason="before_r29",
    )
    add_topic(conn, TOPIC_A, "话题 A")

    resolved = await client.get(f"/api/interactive/topics/{TOPIC_A}/board")
    assert resolved.status_code == 200
    body = resolved.json()
    assert body["boardId"] != LEGACY_BOARD
    assert body["boardId"] == board_store.topic_board_id(TOPIC_A)
    assert body["topicId"] == TOPIC_A

    # 旧板原样：内容与版本不变、没有被推断归属
    loaded = board_store.load_board(conn, LEGACY_BOARD)
    assert board_store.topic_of_board(conn, LEGACY_BOARD) is None
    assert loaded["seq"] == saved["seq"]
    assert [item["id"] for item in loaded["state"]["cards"]] == ["card_legacy"]

    # 旧客户端往未绑定板保存时带了话题：放行（不推断），也**不自动绑定**
    saved_again = await client.put(
        f"/api/interactive/boards/{LEGACY_BOARD}/state",
        json={
            "state": {**empty_state(LEGACY_BOARD, saved["seq"]), "cards": [card]},
            "reason": "op",
            "topicId": TOPIC_A,
        },
    )
    assert saved_again.status_code == 200, saved_again.text
    assert board_store.topic_of_board(conn, LEGACY_BOARD) is None
    assert board_store.board_of_topic(conn, TOPIC_A) == body["boardId"]
    assert count(conn, "topic_boards") == 1
    assert count(conn, "boards") == 2


# ---------------------------------------------------------------------------
# HTTP 解析入口
# ---------------------------------------------------------------------------


async def test_topic_board_endpoint_resolves_without_returning_board_content(
    client: httpx.AsyncClient, conn: sqlite3.Connection
) -> None:
    add_topic(conn, TOPIC_A, "话题甲")
    first = await client.get(f"/api/interactive/topics/{TOPIC_A}/board")
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["topicId"] == TOPIC_A
    assert body["topicName"] == "话题甲"
    assert body["boardId"] == board_store.topic_board_id(TOPIC_A)
    assert body["created"] is True
    assert body["stateVersion"] == 0
    assert "state" not in body, "解析入口不返回整板内容（整板仍走 /state）"

    second = await client.get(f"/api/interactive/topics/{TOPIC_A}/board")
    assert second.status_code == 200
    assert second.json()["created"] is False
    assert second.json()["boardId"] == body["boardId"]
    assert count(conn, "topic_boards") == 1

    # 保存一次后 stateVersion 跟着这块板面自己的版本走
    saved = await client.put(
        f"/api/interactive/boards/{body['boardId']}/state",
        json={"state": empty_state(body["boardId"], 0), "topicId": TOPIC_A},
    )
    assert saved.status_code == 200, saved.text
    third = await client.get(f"/api/interactive/topics/{TOPIC_A}/board")
    assert third.json()["stateVersion"] == 1
    assert third.json()["created"] is False
