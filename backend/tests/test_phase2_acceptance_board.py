# -*- coding: utf-8 -*-
"""Phase 2 独立验收（Agent E）：互动板保存 / 版本 / pending 的既有正确行为。

契约来源：直接读实现（board.py / board_store.py / submission.py）与既有定向测试；
这些用例在优化前基线 B 上必须通过，集成版 T 上必须继续通过。只断言**外部可观察**
行为（seq / version / state / pending / snapshots / HTTP 状态），不断言实现细节。

覆盖验收表：单纯移动 / 改正文 / 改参与状态 / 改纯展示属性 / 新增 / 删除 /
改分组成员 / 改连接 / 客户端未带版本 / 进程重启（清空 board._BOARD_VERSIONS）/
撤销重做 / 历史卡迁移 / 过期工具编辑 / 未确认任务影响 / 保存失败 / 未提交重算失败 /
有或无成功提交基准时 pending。
"""

from __future__ import annotations

import copy
import json

import pytest
from fastapi.testclient import TestClient

from agent.api.server import create_app
from agent.credentials.store import MemoryKeyring
from agent.interactive import board, board_store, intents, models, submission
from agent.storage import db as db_module

BOARD = "board_phase2_e"
DEFAULT_BOARD = models.DEFAULT_BOARD_ID


@pytest.fixture(autouse=True)
def _isolated_process_state():
    """进程内版本基线 / 影响确认记录都是全局的：用例之间必须隔离。"""
    board._BOARD_VERSIONS.clear()
    with intents._CONFIRM_CHECK_LOCK:
        intents._CONFIRM_CHECKS.clear()
    yield
    board._BOARD_VERSIONS.clear()
    with intents._CONFIRM_CHECK_LOCK:
        intents._CONFIRM_CHECKS.clear()


@pytest.fixture()
def conn(db_conn):
    board_store.ensure_board(db_conn, board_id=BOARD)
    return db_conn


@pytest.fixture()
def client(db_conn, settings):
    app = create_app(settings, db_conn)
    app.state.ctx.credentials._kr = MemoryKeyring()
    with TestClient(app) as c:
        yield c


# --- 造数据 -----------------------------------------------------------------


def _card(cid: str, content: str = "", *, checked: bool = True, kind: str = "text", **extra) -> dict:
    card = models.new_card(kind, content)
    card["id"] = cid
    card["checked"] = checked
    card.update(extra)
    return card


def _image_card(cid: str = "img", *, display=None) -> dict:
    meta = {"file": {"name": "图.png", "attachmentId": "att_1"}}
    if display is not None:
        meta["display"] = dict(display)
    return _card(cid, kind="file", meta=meta)


def _state(cards=(), groups=(), links=(), selection=(), *, seq: int = 0, board_id: str = BOARD) -> dict:
    return {
        "boardId": board_id,
        "seq": seq,
        "updatedAt": models.now_iso(),
        "cards": list(cards),
        "groups": list(groups),
        "links": list(links),
        "selection": list(selection),
    }


def _save(conn, state: dict, *, reason: str = "acceptance") -> dict:
    return board_store.save_board(conn, BOARD, state, reason=reason)


def _load(conn) -> dict:
    return board_store.load_board(conn, BOARD)["state"]


def _card_of(state: dict, cid: str) -> dict:
    return next(card for card in state["cards"] if str(card["id"]) == cid)


def _version_of(state: dict, cid: str) -> int:
    return int(_card_of(state, cid)["version"])


def _add_succeeded_baseline(conn, board_id: str, state: dict) -> None:
    """落一条「成功提交」基准（与真实成功路径同形状：after_state + content_hash）。"""
    snapshot = submission.project_snapshot(state)
    conn.execute(
        "INSERT OR REPLACE INTO board_submissions"
        " (id, board_id, seq, status, after_state, content_hash, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            "sub_acceptance_baseline",
            board_id,
            1,
            "succeeded",
            models.dumps(snapshot),
            submission.content_fingerprint(snapshot),
            models.now_iso(),
        ),
    )
    conn.commit()


# --- 版本：语义变化才推进 -----------------------------------------------------


def test_plain_move_and_resize_keep_card_version(conn):
    _save(conn, _state([_card("a", "甲", checked=True)]))
    before = _load(conn)
    assert _version_of(before, "a") == 1

    moved = board.update_card(before, "a", {"x": 321.0, "y": -12.5, "w": 400.0, "h": 220.0})
    first = _save(conn, moved)
    after = _load(conn)

    assert first["seq"] == 2, "每次保存都推进板面 seq"
    assert _version_of(after, "a") == 1, "纯位置 / 尺寸不改语义版本"
    assert (_card_of(after, "a")["x"], _card_of(after, "a")["w"]) == (321.0, 400.0)

    # 再保存一次内容不变的同版状态：仍不推进对象版本
    _save(conn, copy.deepcopy(after))
    assert _version_of(_load(conn), "a") == 1


def test_editing_content_advances_only_that_card(conn):
    _save(conn, _state([_card("a", "甲"), _card("b", "乙")]))
    before = _load(conn)
    assert (_version_of(before, "a"), _version_of(before, "b")) == (1, 1)

    edited = board.update_card(before, "a", {"content": "甲（改）"})
    _save(conn, edited)
    after = _load(conn)

    assert _version_of(after, "a") == 2
    assert _version_of(after, "b") == 1, "未变化的卡片版本不动"
    assert _card_of(after, "a")["content"] == "甲（改）"
    assert _card_of(after, "b")["content"] == "乙"


def test_participation_change_advances_version_and_mirrors_legacy_flag(conn):
    _save(conn, _state([_card("a", "甲", checked=True)]))
    before = _load(conn)
    assert _card_of(before, "a")["participation"] == models.PARTICIPATION_INCLUDED

    excluded = board.set_participation(before, "a", False)
    _save(conn, excluded)
    after = _load(conn)
    assert _card_of(after, "a")["participation"] == models.PARTICIPATION_EXCLUDED
    assert _card_of(after, "a")["checked"] is False
    assert _version_of(after, "a") == _version_of(before, "a") + 1, "参与状态是语义变化"

    included = board.set_participation(after, "a", True)
    _save(conn, included)
    again = _load(conn)
    assert _card_of(again, "a")["participation"] == models.PARTICIPATION_INCLUDED
    assert _version_of(again, "a") == _version_of(after, "a") + 1


def test_display_only_meta_change_keeps_version_but_content_edit_bumps_it(conn):
    _save(conn, _state([_image_card("img", display={"width": 800, "height": 600})]))
    before = _load(conn)
    base_version = _version_of(before, "img")

    resized = board.update_card(
        before,
        "img",
        {
            "meta": {
                "file": {"name": "图.png", "attachmentId": "att_1"},
                "display": {"width": 1024, "height": 768},
            }
        },
    )
    _save(conn, resized)
    after = _load(conn)
    assert _version_of(after, "img") == base_version, "纯展示比例不推进材料版本"
    assert _card_of(after, "img")["meta"]["display"]["width"] == 1024

    edited = board.update_card(after, "img", {"content": "补充说明"})
    _save(conn, edited)
    assert _version_of(_load(conn), "img") == base_version + 1


def test_added_objects_start_at_one_and_deletion_advances(conn):
    _save(conn, _state([_card("a", "甲")]))
    before = _load(conn)

    added = copy.deepcopy(before)
    added["cards"].append(_card("b", "乙"))
    added["groups"] = [models.new_group("组一", ordered=False, members=["a", "b"])]
    added["links"] = [models.new_link("a", "b", meaning="关系")]
    added["groups"][0]["id"] = "g1"
    added["links"][0]["id"] = "l1"
    _save(conn, added)
    after = _load(conn)

    assert _version_of(after, "b") == 1, "新增对象从版本 1 开始"
    assert after["groups"][0]["version"] == 1
    assert after["links"][0]["version"] == 1

    deleted = board.remove_card(after, "b")
    _save(conn, deleted)
    final = _load(conn)
    gone = _card_of(final, "b")
    assert gone["deleted"] is True, "删除是保留标记（可撤销）"
    assert int(gone["version"]) == 2, "删除是语义变化"


def test_group_membership_and_link_meaning_changes_advance_versions(conn):
    _save(conn, _state([_card("a", "甲"), _card("b", "乙")]))
    state = _load(conn)
    state = board.create_group(state, ["a"], "组一")
    _save(conn, state)
    state = _load(conn)
    gid = state["groups"][0]["id"]
    assert state["groups"][0]["version"] == 1

    state = board.join_group(state, "b", gid)
    _save(conn, state)
    state = _load(conn)
    assert state["groups"][0]["members"] == ["a", "b"]
    assert state["groups"][0]["version"] == 2, "组成员变化推进组版本"

    state = board.add_link(state, "a", "b", False, "原关系")
    _save(conn, state)
    state = _load(conn)
    lid = state["links"][0]["id"]
    assert state["links"][0]["version"] == 1
    state = board.update_link(state, lid, {"meaning": "新关系"})
    _save(conn, state)
    state = _load(conn)
    assert state["links"][0]["meaning"] == "新关系"
    assert state["links"][0]["version"] == 2
    # 组版本不受连线影响
    assert state["groups"][0]["version"] == 2


def test_client_without_versions_uses_saved_baseline(conn):
    _save(conn, _state([_card("a", "甲")]))
    state = _load(conn)
    state = board.update_card(state, "a", {"content": "甲2"})
    _save(conn, state)
    assert _version_of(_load(conn), "a") == 2

    # 客户端丢掉 version（普通保存路径）
    stripped = copy.deepcopy(_load(conn))
    stripped["cards"][0].pop("version", None)
    stripped["cards"][0]["content"] = "甲3"
    _save(conn, stripped)
    assert _version_of(_load(conn), "a") == 3

    # 客户端带旧 version（缓存 1）也不能把服务端版本拉回去
    stale = copy.deepcopy(_load(conn))
    stale["cards"][0]["version"] = 1
    stale["cards"][0]["content"] = "甲4"
    _save(conn, stale)
    final = _load(conn)
    assert _version_of(final, "a") == 4
    assert _card_of(final, "a")["content"] == "甲4"


def test_restart_in_memory_baseline_cleared_still_advances_from_database(conn):
    _save(conn, _state([_card("a", "甲")]))
    state = _load(conn)
    state = board.update_card(state, "a", {"content": "甲2"})
    _save(conn, state)
    assert _version_of(_load(conn), "a") == 2

    board._BOARD_VERSIONS.clear()  # 模拟进程重启：进程内基线全丢

    stripped = copy.deepcopy(_load(conn))
    stripped["cards"][0].pop("version", None)
    stripped["cards"][0]["content"] = "甲3"
    _save(conn, stripped)
    final = _load(conn)
    assert _version_of(final, "a") == 3, "重启后仍以数据库上一份已保存状态为基线"


def test_undo_and_redo_restore_content_without_rolling_versions_back(conn):
    _save(conn, _state([_card("a", "A")]))
    snapshot1 = copy.deepcopy(_load(conn))
    _save(conn, board.update_card(snapshot1, "a", {"content": "B"}))
    snapshot2 = copy.deepcopy(_load(conn))
    _save(conn, board.update_card(snapshot2, "a", {"x": 50}))
    version_after_three = _version_of(_load(conn), "a")
    assert version_after_three == 2

    snapshots = board_store.list_board_states(conn, BOARD, limit=10)
    assert [item["seq"] for item in snapshots[:3]] == [3, 2, 1], "快照新的在前"

    # 撤销 = 把旧快照作为新状态保存（客户端带当前 seq）
    undo = copy.deepcopy(snapshot1)
    undo["seq"] = board_store.saved_seq(conn, BOARD)
    _save(conn, undo)
    undone = _load(conn)
    assert _card_of(undone, "a")["content"] == "A"
    assert _version_of(undone, "a") > version_after_three, "撤销不能把版本倒回旧值"

    # 重做 = 把撤销前的状态再保存
    redo = copy.deepcopy(snapshot2)
    redo["seq"] = board_store.saved_seq(conn, BOARD)
    _save(conn, redo)
    redone = _load(conn)
    assert _card_of(redone, "a")["content"] == "B"
    assert _version_of(redone, "a") > _version_of(undone, "a")


# --- 历史卡迁移 / 保存失败 / 工具编辑 / 任务影响 --------------------------------


def test_legacy_code_and_url_cards_migrate_once_on_load(conn):
    legacy_board = "board_phase2_e_legacy"
    board_store.ensure_board(conn, board_id=legacy_board)
    code = models.new_card("code", "print(1)", meta={"language": "python"})
    code["id"] = "legacy_code"
    code.pop("version", None)
    url = models.new_card("url", "https://a.example", meta={"url": {"href": "https://a.example"}})
    url["id"] = "legacy_url"
    url.pop("version", None)
    legacy_state = models.empty_state(legacy_board)
    legacy_state["cards"] = [code, url]
    legacy_state["seq"] = 7
    conn.execute(
        "UPDATE board_states SET seq = ?, state = ?, reason = ?, updated_at = ? WHERE board_id = ?",
        (7, models.dumps(legacy_state), "legacy", models.now_iso(), legacy_board),
    )
    conn.commit()

    loaded = board_store.load_board(conn, legacy_board)
    assert loaded["migratedFromSeq"] == 7, "调用方据此知道本次操作实际基于迁移前版本"
    assert loaded["seq"] == 8, "迁移保存推进一次 seq"
    assert [card["kind"] for card in loaded["state"]["cards"]] == ["text", "text"]
    assert all(card["content"] for card in loaded["state"]["cards"])
    versions = [int(card["version"]) for card in loaded["state"]["cards"]]

    snap = conn.execute(
        "SELECT seq, reason FROM board_state_snapshots WHERE board_id = ? ORDER BY seq",
        (legacy_board,),
    ).fetchall()
    assert [(row["seq"], row["reason"]) for row in snap] == [(8, "text_card_migration")]

    # 第二次加载不再迁移、不再写库
    again = board_store.load_board(conn, legacy_board)
    assert again["migratedFromSeq"] is None
    assert again["seq"] == 8
    assert [int(card["version"]) for card in again["state"]["cards"]] == versions
    assert conn.execute(
        "SELECT COUNT(*) AS n FROM board_state_snapshots WHERE board_id = ?", (legacy_board,)
    ).fetchone()["n"] == 1


def test_stale_tool_edit_is_rejected_and_does_not_write(conn):
    _save(conn, _state([_card("a", "甲")]))
    before = _load(conn)
    assert _version_of(before, "a") == 1

    # 过期工具编辑：expected_versions 与真实版本不一致 → 冲突、零写入
    conflicted = board_store.write_board_cas(
        conn,
        BOARD,
        expected_versions={"a": 2},
        mutate=lambda state: (state, {"should": "not land"}),
    )
    assert conflicted["ok"] is False and conflicted["conflict"] is True
    assert conflicted["code"] == "version_conflict"
    assert conflicted["conflicts"][0]["id"] == "a"
    assert board_store.saved_seq(conn, BOARD) == 1
    assert _card_of(_load(conn), "a")["content"] == "甲"

    # 正确版本 → 放行；纯函数 mutate 未改语义时对象版本不动
    saved = board_store.write_board_cas(
        conn,
        BOARD,
        expected_versions={"a": 1},
        mutate=lambda state: (state, {"landed": True}),
    )
    assert saved["ok"] is True and saved["conflict"] is False
    assert saved["seq"] == 2
    assert _version_of(_load(conn), "a") == 1


def test_unconfirmed_material_impact_blocks_save_until_confirmed(client):
    ctx = client.app.state.ctx
    conn = ctx.conn
    current = client.get(f"/api/interactive/boards/{DEFAULT_BOARD}/state").json()
    card = _card("cA", "材料甲")
    state = current["state"]
    state["cards"] = [card]
    state["seq"] = current["seq"]
    seeded = client.put(
        f"/api/interactive/boards/{DEFAULT_BOARD}/state", json={"state": state, "reason": "seed"}
    )
    assert seeded.status_code == 200, seeded.text[:400]
    seeded_seq = seeded.json()["seq"]

    inserted = intents._insert_intent(
        conn,
        board_id=DEFAULT_BOARD,
        title="整理材料",
        status="pending",
        preview={"cards": [{"id": "cA"}]},
        material_refs=["cA"],
    )
    conn.commit()
    intent_id = inserted["id"]
    approved = intents.approve_intent(conn, intent_id)
    assert approved.get("ok") is True and approved["intent"]["status"] == "running"

    current = client.get(f"/api/interactive/boards/{DEFAULT_BOARD}/state").json()
    candidate = copy.deepcopy(current["state"])
    candidate["seq"] = current["seq"]
    candidate["cards"][0]["content"] = "材料甲（改）"

    rejected = client.put(
        f"/api/interactive/boards/{DEFAULT_BOARD}/state",
        json={"state": candidate, "reason": "edit"},
    )
    assert rejected.status_code == 409, rejected.text[:500]
    detail = rejected.json()["detail"]
    assert detail["error"] == "impact_confirmation_required"
    assert [item["intentId"] for item in detail["affectedTasks"]] == [intent_id]

    # 拒绝时零写入：seq / 内容都不变
    after_reject = client.get(f"/api/interactive/boards/{DEFAULT_BOARD}/state").json()
    assert after_reject["seq"] == seeded_seq
    assert after_reject["state"]["cards"][0]["content"] == "材料甲"

    impact = client.post(
        f"/api/interactive/boards/{DEFAULT_BOARD}/impact-check",
        json={"stateVersion": after_reject["seq"], "changeSet": {"state": candidate}},
    ).json()
    assert impact["ok"] is True and impact["impactConfirmationRequired"] is True

    saved = client.put(
        f"/api/interactive/boards/{DEFAULT_BOARD}/state",
        json={
            "state": candidate,
            "reason": "edit",
            "confirm": {"checkId": impact["checkId"], "stateVersion": impact["stateVersion"]},
        },
    )
    assert saved.status_code == 200, saved.text[:500]
    assert saved.json()["seq"] == seeded_seq + 1
    assert saved.json()["state"]["cards"][0]["content"] == "材料甲（改）"
    assert [item["intentId"] for item in saved.json()["materialImpact"]["paused"]] == [intent_id]
    row = conn.execute("SELECT status FROM board_intents WHERE id = ?", (intent_id,)).fetchone()
    assert row["status"] == "paused", "保存生效后真实受影响任务暂停并保留进度"


def test_failed_save_leaves_database_unchanged_and_retry_works(conn, monkeypatch):
    _save(conn, _state([_card("a", "A")]))
    before = _load(conn)
    assert _version_of(before, "a") == 1
    snapshot_count = conn.execute(
        "SELECT COUNT(*) AS n FROM board_state_snapshots WHERE board_id = ?", (BOARD,)
    ).fetchone()["n"]
    changed = board.update_card(before, "a", {"content": "B"})

    def _boom(_conn):
        raise RuntimeError("simulated database failure")

    monkeypatch.setattr(db_module, "transaction", _boom)
    with pytest.raises(RuntimeError, match="simulated database failure"):
        _save(conn, changed)
    monkeypatch.undo()

    assert board_store.saved_seq(conn, BOARD) == 1, "失败的保存不推进已保存版本"
    unchanged = _load(conn)
    assert _card_of(unchanged, "a")["content"] == "A"
    assert _version_of(unchanged, "a") == 1
    assert conn.execute(
        "SELECT COUNT(*) AS n FROM board_state_snapshots WHERE board_id = ?", (BOARD,)
    ).fetchone()["n"] == snapshot_count

    # 同一份改动重试：仍然可以落库，版本只增不减（基线存在失败时版本跳号的历史行为，
    # 这里只钉住数据库一致性与单调性，不把跳号本身当契约）。
    retried = _save(conn, changed)
    after = _load(conn)
    assert retried["seq"] == 2
    assert _card_of(after, "a")["content"] == "B"
    assert _version_of(after, "a") >= _version_of(unchanged, "a") + 1


def test_pending_without_and_with_successful_baseline(conn):
    saved = _save(conn, _state([_card("p1", "P")]))
    pending = saved["pending"]
    assert pending["baselineSeq"] is None, "还没有成功提交时没有基准"
    assert [(item["kind"], item["content"]) for item in pending["expressions"]] == [
        ("note_added", "P")
    ], "没有基准时 pending = 全部可见内容相对空快照的新增"

    _add_succeeded_baseline(conn, BOARD, _load(conn))
    resaved = _save(conn, _load(conn), reason="resave")
    assert resaved["pending"]["baselineSeq"] == 1
    assert resaved["pending"]["expressions"] == [], "与成功提交基准一致时没有未提交改动"

    moved = board.update_card(_load(conn), "p1", {"x": 321.0, "y": 12.0})
    _save(conn, moved)
    moved_pending = board_store.load_pending(conn, BOARD)
    assert moved_pending["baselineSeq"] == 1
    assert [item["kind"] for item in moved_pending["expressions"]] == ["layout_only"]

    edited = board.update_card(_load(conn), "p1", {"content": "P2"})
    _save(conn, edited)
    edited_pending = board_store.load_pending(conn, BOARD)
    assert edited_pending["baselineSeq"] == 1
    assert [(item["kind"], item["content"]) for item in edited_pending["expressions"]] == [
        ("note_edited", "P2")
    ]


def test_pending_recompute_failure_does_not_fail_save(conn, monkeypatch):
    _save(conn, _state([_card("a", "A")]))

    def _boom(*_args, **_kwargs):
        raise RuntimeError("pending recompute boom")

    # 保存主路径的真实接缝：B 调 refresh_pending；T（A6 起）改调
    # refresh_pending_from_state。只 patch 真实接缝，不靠“两个都 patch”蒙混。
    main_seam = (
        "refresh_pending_from_state"
        if hasattr(submission, "refresh_pending_from_state")
        else "refresh_pending"
    )
    monkeypatch.setattr(submission, main_seam, _boom)
    changed = board.update_card(_load(conn), "a", {"content": "B"})
    result = _save(conn, changed)

    assert result["seq"] == 2, "重算失败不能让保存失败"
    after = _load(conn)
    assert _card_of(after, "a")["content"] == "B"
    assert result["pending"]["expressions"] == []
    assert result["pending"]["baselineSeq"] is None
    assert "pending recompute boom" in result["pending"]["error"]
    assert board_store.saved_seq(conn, BOARD) == 2


def test_pending_recompute_failure_on_compat_path_also_degrades(conn, monkeypatch):
    """兼容入口（没有刚保存 payload、必须重新读库）失败时同样只降级。"""
    _save(conn, _state([_card("a", "A")]))

    def _boom(*_args, **_kwargs):
        raise RuntimeError("compat recompute boom")

    # 这条路径就是 _refresh_pending(conn, board_id)（不带 state）：B 与 T 都会落到
    # submission.refresh_pending；异常必须被 board_store 捕获并给出 error。
    monkeypatch.setattr(submission, "refresh_pending", _boom)
    result = board_store._refresh_pending(conn, BOARD)

    assert result["baselineSeq"] is None
    assert result["expressions"] == []
    assert "compat recompute boom" in result["error"]


def test_save_query_count_does_not_grow_with_card_count(conn):
    """保存路径不能因为卡片多就逐卡查库（N+1）。"""
    _save(conn, _state([_card("a", "A"), _card("b", "B")]))

    statements: list[str] = []

    def _count_save(state):
        statements.clear()
        conn.set_trace_callback(lambda sql: statements.append(sql))
        try:
            _save(conn, state)
        finally:
            conn.set_trace_callback(None)
        return len(statements)

    state = _load(conn)
    few = _count_save(state)

    state = _load(conn)
    for index in range(58):
        state["cards"].append(_card("bulk" + str(index), "批量 " + str(index)))
    many = _count_save(state)

    assert few >= 1
    assert many <= few + 2, "保存的查询次数不能随卡片数增长（N+1）"
    assert len(_load(conn)["cards"]) == 60
