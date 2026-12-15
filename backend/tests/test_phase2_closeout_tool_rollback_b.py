# -*- coding: utf-8 -*-
"""R2（P1）：工具编辑失败 / 回滚后不得污染对象版本缓存（closeout 定向回归）。

背景（独立验收已确认的根因）：真实工具改卡片走 board.update_card()，它内部调用
normalize_state()；normalize_state() 会 _apply_authoritative_versions() +
_remember_state()，于是 board_store.write_board_cas() 提交之前、甚至外层事务回滚
之后，全局进程缓存 board._BOARD_VERSIONS 就被提前推进了。

本文件只用**真实编辑路径**（board.update_card / board_tools 的 _run_write）构造
场景，并用直接 SQL + json.loads 读库核对：比较缓存时**不调用** load_board /
current_state 等会自动修复缓存的读函数（它们会把缓存刷成库里的值，掩盖污染）。

覆盖验收表：修改正文 / 移动 / 参与状态 / 快照写入失败 / 外层事务回滚 / 修改函数
内部抛错 / 失败后直接重试 / 失败后重新读取再重试 / 过期版本 / 不同板面 / 幂等重放 /
操作记录落账失败。
"""

from __future__ import annotations

import asyncio
import copy
import json

import pytest

from agent.interactive import board, board_store, intent_service, models
from agent.storage.db import transaction

from test_p3_b_support import (
    FakeApp,
    add_visible_card,
    board_tools,
    bound,
    intent_scope,
    intent_spec,
    make_board,
    prepare,
)

BOARD = "board_r2_tool"
OTHER = "board_r2_tool_other"
P3_BOARD = "board_p3"


# --- 直接读库（不经过任何会修复缓存的读函数）--------------------------------


def _raw_row(conn, board_id: str = BOARD) -> tuple[int, dict]:
    """直接 SQL + json.loads 读已保存板面：不触发 models.loads 的观察者。"""
    row = conn.execute(
        "SELECT seq, state FROM board_states WHERE board_id = ?", (board_id,)
    ).fetchone()
    if row is None:
        return 0, {}
    state = json.loads(row["state"])
    if not isinstance(state, dict):
        return int(row["seq"]), {}
    return int(row["seq"]), state


def _db_card(conn, card_id: str, board_id: str = BOARD) -> dict:
    _seq, state = _raw_row(conn, board_id)
    return next(card for card in state["cards"] if str(card.get("id")) == card_id)


def _cached_version(card_id: str, board_id: str = BOARD):
    snapshot = board._BOARD_VERSIONS.get(board_id) or {}
    entry = (snapshot.get("cards") or {}).get(card_id)
    return int(entry[0]) if entry else None


# --- 造数据 -----------------------------------------------------------------


@pytest.fixture(autouse=True)
def _isolated_process_state():
    """进程内版本基线是全局的：用例之间必须隔离（与既有定向用例同一口径）。"""
    board._BOARD_VERSIONS.clear()
    yield
    board._BOARD_VERSIONS.clear()


def _card(cid: str, content: str) -> dict:
    card = models.new_card("text", content)
    card["id"] = cid
    card["checked"] = True
    card["participation"] = models.PARTICIPATION_INCLUDED
    return card


def _state(cards: list[dict], *, board_id: str = BOARD) -> dict:
    return {
        "boardId": board_id,
        "seq": 0,
        "updatedAt": models.now_iso(),
        "cards": cards,
        "groups": [],
        "links": [],
        "selection": [],
        "participationVersion": models.PARTICIPATION_VERSION,
    }


def _seed(conn, *, board_id: str = BOARD) -> dict:
    return board_store.save_board(
        conn,
        board_id,
        _state([_card("c1", "第一张"), _card("c2", "第二张")], board_id=board_id),
        reason="seed",
    )


@pytest.fixture()
def seeded(db_conn):
    first = _seed(db_conn)
    return db_conn, first


# --- 真实工具编辑路径的 mutate（与 board_tools 的 mutate 同形状）-------------


def _real_mutate(card_id: str, patch: dict, *, before_version: int):
    """真实编辑路径：mutate 里调用 board.update_card（不手工原地改数据）。"""

    def mutate(state: dict) -> tuple[dict, dict]:
        new_state = board.update_card(state, card_id, patch)
        updated = next(
            card for card in new_state["cards"] if str(card.get("id")) == card_id
        )
        snapshot = {
            "id": card_id,
            "version": int(updated.get("version", 1) or 1),
            "content": str(updated.get("content") or ""),
            "participation": models.card_participation(updated),
        }
        return new_state, {
            "after": snapshot,
            "result": {
                "card_id": card_id,
                "card": snapshot,
                "changed": int(snapshot["version"]) != int(before_version),
            },
            "versions": {"cards": {card_id: snapshot["version"]}, "groups": {}, "links": {}},
        }

    return mutate


def _cas(conn, mutate, *, card_id: str = "c1", version: int, board_id: str = BOARD) -> dict:
    return board_store.write_board_cas(
        conn,
        board_id,
        expected_versions={card_id: version},
        mutate=mutate,
        reason="r2_test",
    )


# --- 1. 真实工具修改正文成功：版本正确增加一次 ------------------------------


def test_real_edit_advances_content_version_once(seeded):
    conn, first = seeded
    before = _cached_version("c1")
    saved = _cas(conn, _real_mutate("c1", {"content": "第一张（改）"}, before_version=before), version=before)

    assert saved["ok"] is True, saved.get("conflicts")
    assert saved["seq"] == first["seq"] + 1
    db_card = _db_card(conn, "c1")
    assert db_card["content"] == "第一张（改）"
    assert int(db_card["version"]) == before + 1, "改正文：版本只增加一次"
    assert _cached_version("c1") == int(db_card["version"]), "缓存必须与持久化一致"
    assert int(saved["result"]["result"]["card"]["version"]) == int(db_card["version"])
    assert int(saved["result"]["versions"]["cards"]["c1"]) == int(db_card["version"])
    assert saved["result"]["result"]["changed"] is True
    # 未改动的卡片版本不变
    assert int(_db_card(conn, "c2")["version"]) == 1


# --- 2. 真实工具移动卡片：内容版本不变 --------------------------------------


def test_real_move_keeps_content_version(seeded):
    conn, first = seeded
    before = _cached_version("c1")
    saved = _cas(conn, _real_mutate("c1", {"x": 321.0, "y": -12.5}, before_version=before), version=before)

    assert saved["ok"] is True
    db_card = _db_card(conn, "c1")
    assert float(db_card["x"]) == 321.0
    assert int(db_card["version"]) == before, "纯移动不推进内容版本"
    assert _cached_version("c1") == before
    assert int(saved["result"]["result"]["card"]["version"]) == before


# --- 3. 真实工具修改参与状态：语义版本正确变化 ------------------------------


def test_real_participation_change_bumps_semantic_version(seeded):
    conn, first = seeded
    before = _cached_version("c1")
    saved = _cas(
        conn,
        _real_mutate("c1", {"participation": models.PARTICIPATION_EXCLUDED}, before_version=before),
        version=before,
    )

    assert saved["ok"] is True
    db_card = _db_card(conn, "c1")
    assert db_card["participation"] == models.PARTICIPATION_EXCLUDED
    assert int(db_card["version"]) == before + 1, "参与状态是语义变化"
    assert _cached_version("c1") == int(db_card["version"])


# --- 4. 工具快照写入失败：缓存与持久化保持原值 ------------------------------


def test_failed_snapshot_insert_does_not_pollute_cache(seeded, monkeypatch):
    """真实 board.update_card 路径 + 快照写入失败：缓存不得领先于库。"""
    conn, first = seeded
    baseline = copy.deepcopy(board._BOARD_VERSIONS[BOARD])
    original_new_id = models.new_id

    def flaky(prefix: str) -> str:
        if prefix == "snap":
            raise RuntimeError("快照插入失败（测试注入）")
        return original_new_id(prefix)

    monkeypatch.setattr(models, "new_id", flaky)
    with pytest.raises(RuntimeError):
        _cas(conn, _real_mutate("c1", {"content": "不该落库"}, before_version=1), version=1)
    monkeypatch.setattr(models, "new_id", original_new_id)

    # 先直接 SQL 查库，再比缓存：检查缓存前不得调用会修复缓存的读函数。
    seq, raw = _raw_row(conn)
    assert seq == first["seq"], "失败的写入必须整体回滚"
    assert raw["cards"][0]["content"] == "第一张", "库里的内容必须没变"
    assert int(raw["cards"][0]["version"]) == 1, "库里的版本必须没变"
    assert board._BOARD_VERSIONS[BOARD] == baseline, "快照写入失败不得污染版本缓存"


# --- 5. 外层事务回滚：缓存不得领先于 DB -------------------------------------


def test_outer_transaction_rollback_does_not_pollute_cache(seeded):
    conn, first = seeded
    baseline = copy.deepcopy(board._BOARD_VERSIONS[BOARD])

    with pytest.raises(RuntimeError):
        with transaction(conn):
            saved = _cas(
                conn,
                _real_mutate("c1", {"content": "外层会回滚"}, before_version=1),
                version=1,
            )
            assert saved["ok"] is True
            raise RuntimeError("外层回滚（测试注入）")

    seq, raw = _raw_row(conn)
    assert seq == first["seq"]
    assert raw["cards"][0]["content"] == "第一张"
    assert int(raw["cards"][0]["version"]) == 1
    assert board._BOARD_VERSIONS[BOARD] == baseline, "外层回滚后缓存不得领先于库"


# --- 6. 修改函数内部抛错：不保留未提交版本 ----------------------------------


def test_mutation_exception_leaves_no_uncommitted_versions(seeded):
    conn, first = seeded
    baseline = copy.deepcopy(board._BOARD_VERSIONS[BOARD])

    def explode(state: dict) -> tuple[dict, dict]:
        board.update_card(state, "c1", {"content": "中途状态"})
        raise RuntimeError("修改函数内部抛错（测试注入）")

    with pytest.raises(RuntimeError):
        _cas(conn, explode, version=1)

    seq, raw = _raw_row(conn)
    assert seq == first["seq"]
    assert raw["cards"][0]["content"] == "第一张"
    assert board._BOARD_VERSIONS[BOARD] == baseline, "未提交的版本不得进入缓存"


# --- 7. 失败后直接重试（不重新读取板面）-------------------------------------


def test_direct_retry_after_failure_is_consistent(seeded, monkeypatch):
    """失败后保持进程状态直接重试：工具响应、DB、缓存必须一致（不得跳号）。"""
    conn, first = seeded
    baseline = copy.deepcopy(board._BOARD_VERSIONS[BOARD])
    original_new_id = models.new_id

    def flaky(prefix: str) -> str:
        if prefix == "snap":
            raise RuntimeError("快照插入失败（测试注入）")
        return original_new_id(prefix)

    monkeypatch.setattr(models, "new_id", flaky)
    with pytest.raises(RuntimeError):
        _cas(conn, _real_mutate("c1", {"content": "不该落库"}, before_version=1), version=1)
    monkeypatch.setattr(models, "new_id", original_new_id)
    assert board._BOARD_VERSIONS[BOARD] == baseline

    # 不重新读取板面，直接用刚才手上的版本直接重试同一修改。
    saved = _cas(conn, _real_mutate("c1", {"content": "重试的正文"}, before_version=1), version=1)
    assert saved["ok"] is True, saved.get("conflicts")
    db_card = _db_card(conn, "c1")
    assert int(db_card["version"]) == 2, "重试不得跳号（缓存污染会算出 3 / 4）"
    assert int(saved["result"]["result"]["card"]["version"]) == 2, "工具内部返回的版本必须是持久化版本"
    assert int(saved["state"]["cards"][0]["version"]) == 2
    assert _cached_version("c1") == 2, "提交成功后缓存必须与库一致"


# --- 8. 失败后重新读取再重试：正常恢复 --------------------------------------


def test_retry_after_reread_recovers(seeded, monkeypatch):
    conn, first = seeded
    original_new_id = models.new_id

    def flaky(prefix: str) -> str:
        if prefix == "snap":
            raise RuntimeError("快照插入失败（测试注入）")
        return original_new_id(prefix)

    monkeypatch.setattr(models, "new_id", flaky)
    with pytest.raises(RuntimeError):
        _cas(conn, _real_mutate("c1", {"content": "不该落库"}, before_version=1), version=1)
    monkeypatch.setattr(models, "new_id", original_new_id)

    # 重新读取板面（走真实读路径）后再重试：版本按库里的基线推进，不跳号。
    reread = board_store.current_state(conn, BOARD)
    version = int(next(c for c in reread["cards"] if c["id"] == "c1")["version"])
    saved = _cas(conn, _real_mutate("c1", {"content": "重读后重试"}, before_version=version), version=version)
    assert saved["ok"] is True
    assert int(_db_card(conn, "c1")["version"]) == version + 1
    assert int(saved["result"]["result"]["card"]["version"]) == version + 1


# --- 9. 过期版本编辑：正确返回冲突 ------------------------------------------


def test_stale_edit_is_rejected_without_touching_cache(seeded):
    conn, first = seeded
    baseline = copy.deepcopy(board._BOARD_VERSIONS[BOARD])
    saved = _cas(conn, _real_mutate("c1", {"content": "过期写入"}, before_version=1), version=999)

    assert saved["ok"] is False and saved["conflict"] is True
    assert saved["code"] == "version_conflict"
    _seq, raw = _raw_row(conn)
    assert raw["cards"][0]["content"] == "第一张"
    assert board._BOARD_VERSIONS[BOARD] == baseline, "被拒绝的写入不得改动缓存"


# --- 10. 不同板面连续编辑：版本互不影响 -------------------------------------


def test_boards_do_not_share_isolated_versions(db_conn, monkeypatch):
    first = _seed(db_conn)
    other = _seed(db_conn, board_id=OTHER)
    other_baseline = copy.deepcopy(board._BOARD_VERSIONS[OTHER])
    board_baseline = copy.deepcopy(board._BOARD_VERSIONS[BOARD])

    original_new_id = models.new_id

    def flaky(prefix: str) -> str:
        if prefix == "snap":
            raise RuntimeError("快照插入失败（测试注入）")
        return original_new_id(prefix)

    monkeypatch.setattr(models, "new_id", flaky)
    with pytest.raises(RuntimeError):
        _cas(db_conn, _real_mutate("c1", {"content": "不该落库"}, before_version=1), version=1)
    monkeypatch.setattr(models, "new_id", original_new_id)

    assert board._BOARD_VERSIONS[BOARD] == board_baseline
    assert board._BOARD_VERSIONS[OTHER] == other_baseline, "别的板面缓存不得被牵连"
    assert int(_db_card(db_conn, "c1", OTHER)["version"]) == 1
    assert first["seq"] == other["seq"] == 1


# --- 11. 隔离上下文本身：作用域、嵌套与异常恢复 -----------------------------


def test_isolated_version_context_is_scoped_and_restored(seeded):
    """工具条件写入用的版本上下文：只影响当前板面、异常自动丢弃、退出不泄漏。"""
    conn, first = seeded
    baseline = copy.deepcopy(board._BOARD_VERSIONS[BOARD])
    previous = board._state_version_snapshot(
        board._normalize_state_data(_raw_row(conn)[1])
    )
    edited = board.normalize_state(_raw_row(conn)[1])
    edited["cards"][0]["content"] = "上下文里改的"

    with pytest.raises(RuntimeError):
        with board.isolated_version_context(BOARD, previous, seq=first["seq"]):
            board.normalize_state(edited)
            assert board._BOARD_VERSIONS[BOARD] == baseline, "上下文内不得提前更新全局缓存"
            raise RuntimeError("上下文异常退出（测试注入）")
    assert board._BOARD_VERSIONS[BOARD] == baseline, "异常退出后不得泄漏局部版本"

    # 同一板面可以嵌套：内层退出后外层基线仍然有效。
    with board.isolated_version_context(BOARD, previous, seq=first["seq"]) as outer:
        assert outer.board_id == BOARD
        with board.isolated_version_context(BOARD, previous, seq=first["seq"]):
            board.normalize_state(edited)
            assert board._BOARD_VERSIONS[BOARD] == baseline
        board.normalize_state(edited)
        assert board._BOARD_VERSIONS[BOARD] == baseline
    assert board._BOARD_VERSIONS[BOARD] == baseline

    # 别的板面不受影响：上下文只对当前 board_id 生效。
    with board.isolated_version_context(BOARD, previous, seq=first["seq"]):
        board.remember_committed_state(
            {**edited, "boardId": OTHER, "seq": 1},
            board._state_version_snapshot({**edited, "boardId": OTHER, "seq": 1}),
            seq=1,
        )
        assert OTHER in board._BOARD_VERSIONS, "显式提交发布的缓存不受其它板面上下文影响"
    assert OTHER in board._BOARD_VERSIONS

    # 嵌套不同板面：内层只对其自己的 board_id 生效，外层板面的隔离仍然有效。
    board._BOARD_VERSIONS.pop(OTHER, None)
    other_edited = {**edited, "boardId": OTHER}
    with board.isolated_version_context(BOARD, previous, seq=first["seq"]):
        with board.isolated_version_context(OTHER, {}, seq=1):
            board.normalize_state(other_edited)
            board.normalize_state(edited)
            assert OTHER not in board._BOARD_VERSIONS, "嵌套的内层板面同样不得提前发布"
            assert board._BOARD_VERSIONS[BOARD] == baseline
        board.normalize_state(edited)
        assert board._BOARD_VERSIONS[BOARD] == baseline, "内层退出后外层板面的隔离仍然有效"
    assert OTHER not in board._BOARD_VERSIONS


# --- 真实 board_tools._run_write() 集成级故障测试 ---------------------------


def _prepare_env(conn) -> dict:
    """复用 P3-B 定向测试的工具装置（真实 _run_write 路径，不走手工 mutate）。"""
    prepare(conn)
    make_board(conn, P3_BOARD)
    conn.execute(
        "INSERT OR IGNORE INTO board_submissions (id, board_id, seq, status, created_at)"
        " VALUES (?, ?, 1, 'accepted', ?)",
        ("sub_p3_1", P3_BOARD, models.now_iso()),
    )
    card = add_visible_card(conn, P3_BOARD, content="用户材料一")
    app = FakeApp(conn)
    tools = board_tools(app)
    return {"conn": conn, "app": app, "tools": tools, "card": card}


def _approved_intent(conn, card_id: str) -> dict:
    spec = intent_spec(
        "a",
        scope=intent_scope(
            read_card_ids=[card_id],
            write_card_ids=[card_id],
            allowed_actions=["update_card"],
        ),
    )
    proposed = intent_service.propose_intents(
        conn, board_id=P3_BOARD, submission_id="sub_p3_1", intents=[spec]
    )
    assert proposed["ok"], proposed
    intent_id = proposed["intents"][0]["intent_id"]
    confirmed = intent_service.confirm_intents(conn, board_id=P3_BOARD, intent_ids=[intent_id])
    assert confirmed["ok"], confirmed
    return proposed["intents"][0]


def _ledger_operation(conn, intent_id: str, operation_key: str) -> dict:
    ledger = intent_service.ledger_operations(conn, board_id=P3_BOARD, intent_id=intent_id)
    return next(
        op for op in ledger["operations"] if str(op.get("operation_key")) == operation_key
    )


async def test_real_tool_write_keeps_response_db_cache_and_ledger_in_sync(db_conn):
    env = _prepare_env(db_conn)
    conn, tools, card = env["conn"], env["tools"], env["card"]
    view = _approved_intent(conn, card)
    version = int(_db_card(conn, card, P3_BOARD)["version"])

    with bound(board_id=P3_BOARD):
        first = await tools["board_update_card"].run(
            intent_id=view["intent_id"],
            operation_key="u_sync_1",
            card_id=card,
            expected_version=version,
            patch={"content": "用户材料一（整理后）"},
        )
    assert first.ok is True, first.error
    db_card = _db_card(conn, card, P3_BOARD)
    final_version = int(db_card["version"])
    assert final_version == version + 1
    assert int(first.data["result"]["card"]["version"]) == final_version
    assert int(first.data["after"]["version"]) == final_version
    assert int(first.data["versions"]["cards"][card]) == final_version
    # 提交成功后版本缓存与库一致（外层事务提交后才发布）
    assert _cached_version(card, P3_BOARD) == final_version
    # 幂等重放返回已提交的正确版本
    with bound(board_id=P3_BOARD):
        replay = await tools["board_update_card"].run(
            intent_id=view["intent_id"],
            operation_key="u_sync_1",
            card_id=card,
            expected_version=version,
            patch={"content": "用户材料一（整理后）"},
        )
    assert replay.ok is True and replay.data["replayed"] is True
    assert int(replay.data["result"]["card"]["version"]) == final_version
    # 操作落账（complete_operation）保存的 after / result 与持久化一致
    operation = _ledger_operation(conn, view["intent_id"], "u_sync_1")
    assert operation["status"] == intent_service.OP_APPLIED
    assert int(operation["after"]["version"]) == final_version
    assert int(operation["result"]["card"]["version"]) == final_version


async def test_real_tool_write_snapshot_failure_keeps_cache_and_db(db_conn, monkeypatch):
    """真实 _run_write 路径注入快照写入失败：库与缓存都保持原值，重试正常。"""
    env = _prepare_env(db_conn)
    conn, tools, card = env["conn"], env["tools"], env["card"]
    view = _approved_intent(conn, card)
    version = int(_db_card(conn, card, P3_BOARD)["version"])
    baseline = copy.deepcopy(board._BOARD_VERSIONS[P3_BOARD])
    seq_before, raw_before = _raw_row(conn, P3_BOARD)

    original_new_id = models.new_id

    def flaky(prefix: str) -> str:
        if prefix == "snap":
            raise RuntimeError("快照插入失败（测试注入）")
        return original_new_id(prefix)

    monkeypatch.setattr(models, "new_id", flaky)
    with bound(board_id=P3_BOARD):
        failed = await tools["board_update_card"].run(
            intent_id=view["intent_id"],
            operation_key="u_fail_1",
            card_id=card,
            expected_version=version,
            patch={"content": "不该落库"},
        )
    monkeypatch.setattr(models, "new_id", original_new_id)

    assert failed.ok is False, "快照写入失败必须如实失败"
    seq_after, raw_after = _raw_row(conn, P3_BOARD)
    assert seq_after == seq_before
    assert raw_after == raw_before, "失败的写入必须整体回滚"
    assert int(_db_card(conn, card, P3_BOARD)["version"]) == version
    assert board._BOARD_VERSIONS[P3_BOARD] == baseline, "工具写入失败不得污染版本缓存"

    # 同一进程状态直接重试：版本只增加一次，工具响应 / DB / 缓存一致。
    with bound(board_id=P3_BOARD):
        retried = await tools["board_update_card"].run(
            intent_id=view["intent_id"],
            operation_key="u_fail_2",
            card_id=card,
            expected_version=version,
            patch={"content": "重试后的正文"},
        )
    assert retried.ok is True, retried.error
    db_version = int(_db_card(conn, card, P3_BOARD)["version"])
    assert db_version == version + 1, "重试不得跳号"
    assert int(retried.data["result"]["card"]["version"]) == db_version
    assert _cached_version(card, P3_BOARD) == db_version
    assert _db_card(conn, card, P3_BOARD)["content"] == "重试后的正文"


async def test_real_tool_ledger_failure_keeps_board_and_cache_consistent(db_conn, monkeypatch):
    """工具操作记录落账失败（同一外层事务内）：板面回滚，缓存不得领先。"""
    env = _prepare_env(db_conn)
    conn, tools, card = env["conn"], env["tools"], env["card"]
    view = _approved_intent(conn, card)
    version = int(_db_card(conn, card, P3_BOARD)["version"])
    seq_before, raw_before = _raw_row(conn, P3_BOARD)
    baseline = copy.deepcopy(board._BOARD_VERSIONS[P3_BOARD])

    original_complete = intent_service.complete_operation

    def explode(*args, **kwargs):
        raise RuntimeError("落账失败（测试注入）")

    monkeypatch.setattr(intent_service, "complete_operation", explode)
    with bound(board_id=P3_BOARD):
        failed = await tools["board_update_card"].run(
            intent_id=view["intent_id"],
            operation_key="u_ledger_1",
            card_id=card,
            expected_version=version,
            patch={"content": "落账失败不该保留"},
        )
    monkeypatch.setattr(intent_service, "complete_operation", original_complete)

    assert failed.ok is False
    seq_after, raw_after = _raw_row(conn, P3_BOARD)
    assert seq_after == seq_before
    assert raw_after == raw_before
    assert board._BOARD_VERSIONS[P3_BOARD] == baseline, "落账失败回滚后缓存不得领先于库"


# --- 12. 缓存不在读取时被“修复”掩盖：失败后直接 SQL 与缓存同时为原值 --------


def test_cache_baseline_matches_raw_db_after_failed_write(seeded, monkeypatch):
    conn, first = seeded
    baseline = copy.deepcopy(board._BOARD_VERSIONS[BOARD])
    original_new_id = models.new_id

    def flaky(prefix: str) -> str:
        if prefix == "snap":
            raise RuntimeError("快照插入失败（测试注入）")
        return original_new_id(prefix)

    monkeypatch.setattr(models, "new_id", flaky)
    with pytest.raises(RuntimeError):
        _cas(conn, _real_mutate("c1", {"content": "不该落库"}, before_version=1), version=1)
    monkeypatch.setattr(models, "new_id", original_new_id)

    _seq, raw = _raw_row(conn)
    db_versions = {card["id"]: int(card["version"]) for card in raw["cards"]}
    cached_versions = {
        cid: int(entry[0]) for cid, entry in (board._BOARD_VERSIONS[BOARD]["cards"]).items()
    }
    assert cached_versions == db_versions, "缓存版本必须等于库里的实际版本"
    assert baseline["seq"] == board._BOARD_VERSIONS[BOARD]["seq"]


# --- 13. 结果版本校准：mutate 阶段算出的版本不得与落库版本不一致（方案二）---


def test_tool_result_versions_are_calibrated_to_persisted_payload(seeded):
    """mutate 内部返回的快照版本即使和最终落库不同，结果也统一成落库版本。"""
    conn, first = seeded
    before = _cached_version("c1")

    def mutate(state: dict) -> tuple[dict, dict]:
        new_state = board.update_card(state, "c1", {"content": "改后正文"})
        snap = {"id": "c1", "version": 999, "content": "改后正文"}
        return new_state, {
            "after": snap,
            "result": {
                "card_id": "c1",
                "card": snap,
                "changed": False,
            },
            "versions": {"cards": {"c1": 999}, "groups": {}, "links": {}},
        }

    saved = _cas(conn, mutate, version=before)
    assert saved["ok"] is True
    db_version = int(_db_card(conn, "c1")["version"])
    assert db_version == before + 1
    payload = saved["result"]
    assert int(payload["versions"]["cards"]["c1"]) == db_version
    assert int(payload["after"]["version"]) == db_version
    assert int(payload["result"]["card"]["version"]) == db_version
    assert payload["result"]["changed"] is True, "changed 按落库版本重算"
    assert payload["after"] is payload["result"]["card"], "校准不改变 after / card 的共享关系"
    assert _cached_version("c1") == db_version


# --- 14. 并行独立任务：各自上下文互不串台（ContextVar 按任务隔离）-----------


async def test_parallel_tasks_have_independent_version_contexts(seeded):
    conn, first = seeded
    baseline = copy.deepcopy(board._BOARD_VERSIONS[BOARD])
    raw = _raw_row(conn)[1]
    previous = board._state_version_snapshot(board._normalize_state_data(raw))
    edited = board.normalize_state(raw)
    edited["cards"][0]["content"] = "并行任务里改的"
    seen: dict[str, int] = {}

    async def worker(name: str, yield_first: bool) -> int:
        with board.isolated_version_context(BOARD, previous, seq=first["seq"]):
            board.normalize_state(edited)
            if yield_first:
                await asyncio.sleep(0)
            result = board.normalize_state(edited)
            seen[name] = int(result["cards"][0]["version"])
            return seen[name]

    versions = await asyncio.gather(worker("a", True), worker("b", False))
    assert versions == [2, 2], "两个并行任务各自按数据库基线算出 +1，不叠加也不串台"
    assert seen == {"a": 2, "b": 2}
    assert board._BOARD_VERSIONS[BOARD] == baseline, "并行上下文都不得写全局缓存"


# --- 15. 工具写在外层事务里：外层回滚后缓存也不得领先 ------------------------


async def test_real_tool_write_inside_outer_transaction_does_not_publish(db_conn):
    env = _prepare_env(db_conn)
    conn, tools, card = env["conn"], env["tools"], env["card"]
    view = _approved_intent(conn, card)
    version = int(_db_card(conn, card, P3_BOARD)["version"])
    baseline = copy.deepcopy(board._BOARD_VERSIONS[P3_BOARD])
    seq_before, raw_before = _raw_row(conn, P3_BOARD)

    with pytest.raises(RuntimeError):
        with transaction(conn):
            with bound(board_id=P3_BOARD):
                result = await tools["board_update_card"].run(
                    intent_id=view["intent_id"],
                    operation_key="u_outer_1",
                    card_id=card,
                    expected_version=version,
                    patch={"content": "外层事务里改的"},
                )
            assert result.ok is True, result.error
            raise RuntimeError("外层回滚（测试注入）")

    seq_after, raw_after = _raw_row(conn, P3_BOARD)
    assert seq_after == seq_before
    assert raw_after == raw_before
    assert board._BOARD_VERSIONS[P3_BOARD] == baseline, "外层事务回滚后缓存不得领先于库"
