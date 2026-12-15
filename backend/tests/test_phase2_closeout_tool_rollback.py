# -*- coding: utf-8 -*-
"""E 独立收尾回归：R2 工具修改卡片失败 / 外层回滚不得污染版本缓存。

真实路径：board_tools.board_update_card -> _run_write -> board_store.write_board_cas
-> mutate（内部调用真实 board.update_card，它会经 normalize_state 推进进程缓存）。

断言纪律（与任务书一致）：
* 检查缓存前**不调用** load_board / current_state / models.loads 等可能修复缓存的读函数；
* 持久化事实只用直接 SQL + json.loads 读 board_states；
* 工具返回的 version / versions / after 与持久化后的权威版本一致；
* 失败路径后缓存必须回到与数据一致（缓存不得领先于库）。

运行（在 backend 目录）：
  $env:PYTHONIOENCODING='utf-8'
  & .venv/Scripts/python.exe -m pytest tests/test_phase2_closeout_tool_rollback.py -q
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
    add_submission,
    board_tools,
    bound,
    intent_scope,
    intent_spec,
    make_board,
    prepare,
)

BOARD = "board_closeout_r2"
OTHER_BOARD = "board_closeout_r2_other"
SUBMISSION = "sub_closeout_r2"


@pytest.fixture(autouse=True)
def _clean_cache():
    board._BOARD_VERSIONS.clear()
    yield
    board._BOARD_VERSIONS.clear()


# ---------------------------------------------------------------------------
# 造数据 / 直读数据库（不经过任何可能修复缓存的读函数）
# ---------------------------------------------------------------------------


def _card(cid: str, content: str) -> dict:
    card = models.new_card("text", content)
    card["id"] = cid
    card["checked"] = True
    card["participation"] = models.PARTICIPATION_INCLUDED
    return card


def _state(board_id: str, cards: list[dict]) -> dict:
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


def _seed(conn, board_id: str = BOARD, card_ids=("c1", "c2")) -> dict:
    prepare(conn)
    make_board(conn, board_id=board_id)
    if board_id == BOARD:
        add_submission(conn, board_id=board_id, submission_id=SUBMISSION)
    cards = [_card(cid, "初始正文 " + cid) for cid in card_ids]
    saved = board_store.save_board(conn, board_id, _state(board_id, cards), reason="seed")
    return saved


def _db_facts(conn, board_id: str) -> dict:
    row = conn.execute(
        "SELECT seq, state FROM board_states WHERE board_id = ?", (board_id,)
    ).fetchone()
    state = json.loads(row["state"])
    return {
        "seq": int(row["seq"]),
        "cards": {
            str(card["id"]): int(card["version"]) for card in state.get("cards") or []
        },
        "contents": {
            str(card["id"]): str(card.get("content") or "")
            for card in state.get("cards") or []
        },
    }


def _cache_facts(board_id: str) -> dict:
    """只读进程缓存本身，不触发任何读库/修复逻辑。"""
    snapshot = board._BOARD_VERSIONS.get(board_id) or {}
    return {
        "seq": int(snapshot.get("seq") or 0),
        "cards": {
            str(cid): int(entry[0])
            for cid, entry in (snapshot.get("cards") or {}).items()
        },
    }


def _make_intent(conn, card_ids) -> str:
    proposed = intent_service.propose_intents(
        conn,
        board_id=BOARD,
        submission_id=SUBMISSION,
        intents=[
            intent_spec(
                "r2",
                title="改卡片",
                scope=intent_scope(
                    read_card_ids=list(card_ids),
                    write_card_ids=list(card_ids),
                    allowed_actions=["update_card"],
                ),
            )
        ],
    )
    assert proposed.get("ok") is True, proposed
    intent_id = str(proposed["intents"][0]["intent_id"])
    confirmed = intent_service.confirm_intents(conn, board_id=BOARD, intent_ids=[intent_id])
    assert confirmed.get("ok") is True, confirmed
    return intent_id


def _tools(conn) -> dict:
    return board_tools(FakeApp(conn))


def _run_update(tools, intent_id, key, card_id, version, content):
    return asyncio.run(
        tools["board_update_card"].run(
            intent_id=intent_id,
            operation_key=key,
            card_id=card_id,
            expected_version=version,
            patch={"content": content},
        )
    )


class _SnapshotFailure:
    """故障注入：board_store 为快照要 id 时抛错（真实写入接缝，不是 CAS 之前就抛）。"""

    def __init__(self, monkeypatch=None) -> None:
        self._monkeypatch = monkeypatch
        self._inner = None
        self.fired = 0

    def __enter__(self):
        original = models.new_id

        def flaky(prefix):
            if prefix == "snap":
                self.fired += 1
                raise RuntimeError("快照插入失败（R2 收尾测试注入）")
            return original(prefix)

        self._inner = pytest.MonkeyPatch()
        self._inner.setattr(models, "new_id", flaky)
        return self

    def __exit__(self, *exc_info):
        self._inner.undo()
        return False


def _mutate_edit(card_id: str, patch: dict):
    def mutate(state_in):
        new_state = board.update_card(state_in, card_id, patch)
        updated = next(card for card in new_state["cards"] if card["id"] == card_id)
        snapshot = dict(updated)
        # 与真实 board_tools.BoardUpdateCardTool 的 mutate 形状一致：
        # after 是卡片快照本身（顶层带 version），result.card 是同一份快照。
        payload = {
            "after": snapshot,
            "result": {
                "card_id": card_id,
                "card": snapshot,
                "changed": True,
            },
            "versions": {"cards": {card_id: updated["version"]}, "groups": {}, "links": {}},
        }
        return new_state, payload

    return mutate


# ---------------------------------------------------------------------------
# 1. 真实工具路径：快照写入失败 / 外层回滚 / 落账失败
# ---------------------------------------------------------------------------


def test_real_tool_snapshot_failure_keeps_cache_equal_to_database(db_conn, monkeypatch):
    saved = _seed(db_conn)
    intent_id = _make_intent(db_conn, ["c1"])
    tools = _tools(db_conn)
    version = int(saved["state"]["cards"][0]["version"])

    with bound(turn_id="turn_r2_snap", board_id=BOARD, submission_id=SUBMISSION):
        with _SnapshotFailure(monkeypatch) as failure:
            result = _run_update(tools, intent_id, "snap_fail", "c1", version, "不应落库")
        assert failure.fired >= 1, "故障注入没有命中真实写入接缝"
        assert result.ok is False

        # 先取缓存与库（顺序很重要：不能先调用任何读函数）
        cache = _cache_facts(BOARD)
        database = _db_facts(db_conn, BOARD)

    assert database["seq"] == saved["seq"], "失败写入不得落库"
    assert database["contents"]["c1"] == "初始正文 c1"
    assert cache["cards"]["c1"] == database["cards"]["c1"], (
        f"缓存被失败写入提前推进：缓存 {cache['cards']} / 库 {database['cards']}"
    )
    assert all(cache["cards"][cid] == database["cards"][cid] for cid in database["cards"])


def test_real_tool_outer_transaction_rollback_keeps_cache_equal_to_database(db_conn):
    saved = _seed(db_conn)
    intent_id = _make_intent(db_conn, ["c1"])
    tools = _tools(db_conn)
    version = int(saved["state"]["cards"][0]["version"])

    with bound(turn_id="turn_r2_outer", board_id=BOARD, submission_id=SUBMISSION):
        with pytest.raises(RuntimeError):
            with transaction(db_conn):
                result = _run_update(
                    tools, intent_id, "outer_rb", "c1", version, "外层回滚"
                )
                assert result.ok is True, result.code
                raise RuntimeError("外层事务回滚（R2 收尾测试注入）")

        cache = _cache_facts(BOARD)
        database = _db_facts(db_conn, BOARD)

    assert database["seq"] == saved["seq"]
    assert database["contents"]["c1"] == "初始正文 c1"
    assert cache["cards"]["c1"] == database["cards"]["c1"], (
        f"外层回滚后缓存领先于库：缓存 {cache['cards']} / 库 {database['cards']}"
    )


def test_real_tool_complete_operation_failure_rolls_back_without_cache_pollution(
    db_conn, monkeypatch
):
    saved = _seed(db_conn)
    intent_id = _make_intent(db_conn, ["c1"])
    tools = _tools(db_conn)
    version = int(saved["state"]["cards"][0]["version"])

    def _boom(*_args, **_kwargs):
        raise RuntimeError("complete_operation 落账失败（注入）")

    monkeypatch.setattr(intent_service, "complete_operation", _boom)
    with bound(turn_id="turn_r2_ledger", board_id=BOARD, submission_id=SUBMISSION):
        result = _run_update(tools, intent_id, "ledger_fail", "c1", version, "不应落库")
        cache = _cache_facts(BOARD)
        database = _db_facts(db_conn, BOARD)

    assert result.ok is False
    assert database["seq"] == saved["seq"], "落账失败必须回滚板面写入"
    assert database["contents"]["c1"] == "初始正文 c1"
    assert cache["cards"]["c1"] == database["cards"]["c1"]
    applied = db_conn.execute(
        "SELECT status FROM board_operations WHERE operation_key = 'ledger_fail'"
    ).fetchall()
    assert [row["status"] for row in applied if row["status"] == "applied"] == []


# ---------------------------------------------------------------------------
# 2. 真实 CAS + 真实 board.update_card：内部抛错 / 失败后不重读直接重试
# ---------------------------------------------------------------------------


def test_internal_mutation_error_does_not_pollute_cache(db_conn):
    saved = _seed(db_conn)
    version = int(saved["state"]["cards"][0]["version"])

    def mutate(state_in):
        # 先做一次真实改动（会经 normalize_state 推进缓存），再抛错让事务回滚。
        board.update_card(state_in, "c1", {"content": "内部抛错前改的"})
        raise RuntimeError("mutate 内部抛错（R2 收尾测试注入）")

    with pytest.raises(RuntimeError):
        board_store.write_board_cas(
            db_conn,
            BOARD,
            expected_versions={"c1": version},
            mutate=mutate,
        )

    cache = _cache_facts(BOARD)
    database = _db_facts(db_conn, BOARD)
    assert database["seq"] == saved["seq"]
    assert cache["cards"]["c1"] == database["cards"]["c1"]


def test_retry_without_reread_returns_persisted_version(db_conn, monkeypatch):
    saved = _seed(db_conn)
    version = int(saved["state"]["cards"][0]["version"])

    with _SnapshotFailure(monkeypatch) as failure:
        with pytest.raises(RuntimeError):
            board_store.write_board_cas(
                db_conn,
                BOARD,
                expected_versions={"c1": version},
                mutate=_mutate_edit("c1", {"content": "失败内容"}),
            )
    assert failure.fired >= 1

    cache_after_failure = _cache_facts(BOARD)
    database_after_failure = _db_facts(db_conn, BOARD)

    # 保持进程状态（不调用任何读函数），直接再次条件写入。
    retried = board_store.write_board_cas(
        db_conn,
        BOARD,
        expected_versions={"c1": version},
        mutate=_mutate_edit("c1", {"content": "重试成功"}),
    )
    cache_after_retry = _cache_facts(BOARD)
    database_after_retry = _db_facts(db_conn, BOARD)
    payload_card = next(
        card for card in retried["state"]["cards"] if card["id"] == "c1"
    )
    # write_board_cas 的 result 就是 mutate 返回的 payload：{"after","result","versions"}；
    # 与 board_tools._run_write 读取工具结果的口径一致。
    mutate_payload = retried.get("result") or {}
    mutate_result = mutate_payload.get("result") or {}
    mutate_version = int((mutate_result.get("card") or {}).get("version") or 0)
    mutate_versions = (mutate_payload.get("versions") or {}).get("cards") or {}
    mutate_after_version = int((mutate_payload.get("after") or {}).get("version") or 0)

    assert retried["ok"] is True
    db_version = database_after_retry["cards"]["c1"]
    assert db_version == 2, database_after_retry
    # 先核对「工具/账本可见的版本 == 落库版本」（R2 任务书的核心断言），再核对缓存污染。
    assert mutate_version == db_version, (
        f"工具/账本可见的 mutate 返回版本 {mutate_version} != 持久化版本 {db_version}"
    )
    assert int(mutate_versions.get("c1") or 0) == db_version
    assert mutate_after_version == db_version, (
        f"工具结果 after 版本 {mutate_after_version} != 持久化版本 {db_version}"
    )
    assert payload_card["version"] == db_version, (
        f"落库 payload 版本 {payload_card['version']} != 库 {db_version}"
    )
    assert cache_after_retry["cards"]["c1"] == db_version
    assert cache_after_failure["cards"]["c1"] == database_after_failure["cards"]["c1"], (
        f"失败写入污染了缓存：缓存 {cache_after_failure['cards']} / 库 {database_after_failure['cards']}"
    )


def test_retry_after_explicit_reread_is_consistent(db_conn, monkeypatch):
    saved = _seed(db_conn)
    version = int(saved["state"]["cards"][0]["version"])

    with _SnapshotFailure(monkeypatch) as failure:
        with pytest.raises(RuntimeError):
            board_store.write_board_cas(
                db_conn,
                BOARD,
                expected_versions={"c1": version},
                mutate=_mutate_edit("c1", {"content": "失败内容"}),
            )
    assert failure.fired >= 1

    # 显式重新读取一次（允许它修复缓存），再用同一期望版本重试。
    current = board_store.current_state(db_conn, BOARD)
    assert int(current["cards"][0]["version"]) == version
    retried = board_store.write_board_cas(
        db_conn,
        BOARD,
        expected_versions={"c1": version},
        mutate=_mutate_edit("c1", {"content": "重试成功"}),
    )
    database = _db_facts(db_conn, BOARD)
    cache = _cache_facts(BOARD)
    payload_card = next(card for card in retried["state"]["cards"] if card["id"] == "c1")
    assert retried["ok"] is True
    assert payload_card["version"] == database["cards"]["c1"] == 2
    assert cache["cards"]["c1"] == database["cards"]["c1"]


# ---------------------------------------------------------------------------
# 3. 过期版本冲突 / 多板面独立 / 幂等重放 / 成功写入处处一致
# ---------------------------------------------------------------------------


def test_stale_expected_version_conflict_writes_nothing(db_conn):
    saved = _seed(db_conn)
    version = int(saved["state"]["cards"][0]["version"])
    edited = board_store.write_board_cas(
        db_conn,
        BOARD,
        expected_versions={"c1": version},
        mutate=_mutate_edit("c1", {"content": "第一次成功"}),
    )
    assert edited["ok"] is True
    before = _db_facts(db_conn, BOARD)

    stale = board_store.write_board_cas(
        db_conn,
        BOARD,
        expected_versions={"c1": version},
        mutate=_mutate_edit("c1", {"content": "不应落地"}),
    )
    after = _db_facts(db_conn, BOARD)
    cache = _cache_facts(BOARD)

    assert stale["ok"] is False and stale["conflict"] is True
    assert after["seq"] == before["seq"]
    assert after["contents"]["c1"] == "第一次成功"
    assert cache["cards"]["c1"] == after["cards"]["c1"]


def test_failure_on_one_board_does_not_touch_another_board(db_conn, monkeypatch):
    _seed(db_conn)
    _seed(db_conn, board_id=OTHER_BOARD, card_ids=("o1",))
    other_before = _db_facts(db_conn, OTHER_BOARD)
    other_cache_before = _cache_facts(OTHER_BOARD)
    version = _db_facts(db_conn, BOARD)["cards"]["c1"]

    with _SnapshotFailure(monkeypatch) as failure:
        with pytest.raises(RuntimeError):
            board_store.write_board_cas(
                db_conn,
                BOARD,
                expected_versions={"c1": version},
                mutate=_mutate_edit("c1", {"content": "失败内容"}),
            )
    assert failure.fired >= 1

    other_after = _db_facts(db_conn, OTHER_BOARD)
    other_cache_after = _cache_facts(OTHER_BOARD)
    own_cache = _cache_facts(BOARD)
    own_db = _db_facts(db_conn, BOARD)
    assert other_after == other_before
    assert other_cache_after == other_cache_before, "其它板面的缓存不得被本板面的失败影响"
    assert own_cache["cards"]["c1"] == own_db["cards"]["c1"]


def test_idempotent_replay_returns_committed_version(db_conn):
    saved = _seed(db_conn)
    intent_id = _make_intent(db_conn, ["c1"])
    tools = _tools(db_conn)
    version = int(saved["state"]["cards"][0]["version"])

    with bound(turn_id="turn_r2_replay", board_id=BOARD, submission_id=SUBMISSION):
        first = _run_update(tools, intent_id, "replay_key", "c1", version, "改一次")
        assert first.ok is True, first.error
        db_after_first = _db_facts(db_conn, BOARD)
        replay = _run_update(tools, intent_id, "replay_key", "c1", version, "改一次")
        assert replay.ok is True
        assert replay.code == "replayed"
        assert (replay.data or {}).get("replayed") is True
        db_after_replay = _db_facts(db_conn, BOARD)
        cache = _cache_facts(BOARD)
        committed = int(
            (((replay.data or {}).get("result") or {}).get("card") or {}).get("version") or 0
        )

    assert db_after_replay["seq"] == db_after_first["seq"], "重放不得再写一次板面"
    assert committed == db_after_first["cards"]["c1"]
    assert cache["cards"]["c1"] == db_after_first["cards"]["c1"]


def test_successful_tool_edit_versions_are_consistent_everywhere(db_conn):
    saved = _seed(db_conn)
    intent_id = _make_intent(db_conn, ["c1"])
    tools = _tools(db_conn)
    version = int(saved["state"]["cards"][0]["version"])

    with bound(turn_id="turn_r2_ok", board_id=BOARD, submission_id=SUBMISSION):
        result = _run_update(tools, intent_id, "ok_key", "c1", version, "成功改")
        cache = _cache_facts(BOARD)
        database = _db_facts(db_conn, BOARD)
        ledger = db_conn.execute(
            "SELECT status, result FROM board_operations WHERE operation_key = 'ok_key'"
        ).fetchone()

    assert result.ok is True, result.error
    data = result.data or {}
    payload_card = (data.get("result") or {}).get("card") or {}
    data_versions = data.get("versions") or {}
    db_version = database["cards"]["c1"]
    assert db_version == version + 1
    assert int(payload_card.get("version") or 0) == db_version
    assert int((data_versions.get("cards") or {}).get("c1") or 0) == db_version
    assert int((data.get("after") or {}).get("version") or 0) == db_version
    assert cache["cards"]["c1"] == db_version
    assert ledger is not None and ledger["status"] == "applied"
    ledger_result = json.loads(ledger["result"] or "{}")
    assert int((ledger_result.get("card") or {}).get("version") or 0) == db_version


