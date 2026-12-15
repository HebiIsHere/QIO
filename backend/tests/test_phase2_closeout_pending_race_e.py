# -*- coding: utf-8 -*-
"""E 独立收尾回归：R3 两个连接交错保存时，旧 pending 不得覆盖较新结果。

任务书 6.3 的确定性复现（不依赖随机 sleep）：
  1. 连接 A 改第一张卡；2. A 保存 → seq=2；3. A 算完未提交差异后停住；
  4. 连接 B 保留 A 的改动、再改第二张；5. B 保存 → seq=3；6. B 写入两项 pending；
  7. 放行 A 继续它原本的 board_pending 写入。
正确结果：最终 seq=3、最终 pending 仍是 B 的 2 项（不是 A 计算的 1 项）。

同时覆盖：尚无 pending 行时旧版本不得插入、已有行时不得被旧版本更新、
成功提交基准在计算期间改变、无基准首次保存、重算失败不撤销保存、
纯位置变化不产生内容改动、读取接口与库一致、条件写入不无限重算、
正常保存不重读整板。

运行（在 backend 目录）：
  $env:PYTHONIOENCODING='utf-8'
  & .venv/Scripts/python.exe -m pytest tests/test_phase2_closeout_pending_race_e.py -q
"""

from __future__ import annotations

import json
import threading

import pytest

from agent.interactive import board, board_store, models, submission

from test_p3_b_support import make_board, prepare

BOARD = "board_closeout_r3"


@pytest.fixture(autouse=True)
def _clean_cache():
    board._BOARD_VERSIONS.clear()
    yield
    board._BOARD_VERSIONS.clear()


# ---------------------------------------------------------------------------
# 造数据（直接 SQL / 公开保存接口）
# ---------------------------------------------------------------------------


def _card(cid: str, content: str) -> dict:
    card = models.new_card("text", content)
    card["id"] = cid
    card["checked"] = True
    card["participation"] = models.PARTICIPATION_INCLUDED
    return card


def _seed(conn, *, with_baseline: bool = True) -> dict:
    prepare(conn)
    make_board(conn, board_id=BOARD)
    state = {
        "boardId": BOARD,
        "seq": 0,
        "updatedAt": models.now_iso(),
        "cards": [_card("c1", "第一张"), _card("c2", "第二张")],
        "groups": [],
        "links": [],
        "selection": [],
        "participationVersion": models.PARTICIPATION_VERSION,
    }
    saved = board_store.save_board(conn, BOARD, state, reason="r3_seed")
    if with_baseline:
        snapshot = submission.project_snapshot(saved["state"])
        conn.execute(
            "INSERT OR REPLACE INTO board_submissions"
            " (id, board_id, seq, status, after_state, content_hash, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                "sub_r3_baseline",
                BOARD,
                1,
                "succeeded",
                models.dumps(snapshot),
                submission.content_fingerprint(snapshot),
                models.now_iso(),
            ),
        )
        conn.commit()
    return saved


def _db_state(conn) -> tuple[int, dict]:
    row = conn.execute(
        "SELECT seq, state FROM board_states WHERE board_id = ?", (BOARD,)
    ).fetchone()
    return int(row["seq"]), json.loads(row["state"])


def _db_pending(conn) -> dict | None:
    row = conn.execute(
        "SELECT baseline_seq, expressions FROM board_pending WHERE board_id = ?",
        (BOARD,),
    ).fetchone()
    if row is None:
        return None
    return {
        "baselineSeq": row["baseline_seq"],
        "expressions": json.loads(row["expressions"]),
    }


def _pending_signature(pending: dict | None) -> list[tuple[str, str]]:
    if not pending:
        return []
    return sorted(
        (str(item.get("kind") or ""), str(item.get("content") or ""))
        for item in pending.get("expressions") or []
    )


def _edit(state: dict, cid: str, content: str) -> None:
    for card in state["cards"]:
        if card["id"] == cid:
            card["content"] = content
            return
    raise AssertionError(f"card not found: {cid}")


# ---------------------------------------------------------------------------
# 确定性交错装置：A 在 diff_states 算完后暂停
# ---------------------------------------------------------------------------


class _Interleave:
    def __init__(self, conn_a, conn_b):
        self.conn_a = conn_a
        self.conn_b = conn_b
        self.results: dict = {}
        self.pause_hook = None  # callable(conn_b, b_state, b_saved) -> None

    def run(self, a_edit, b_edit):
        results = self.results
        a_diff_done = threading.Event()
        allow_a_write = threading.Event()
        state = {"paused": False, "diff_calls": 0, "a_diff_len": None}
        original = submission.diff_states

        def hooked(before, after):
            value = original(before, after)
            state["diff_calls"] += 1
            if threading.current_thread().name == "conn-a" and not state["paused"]:
                state["paused"] = True
                state["a_diff_len"] = len(value)
                a_diff_done.set()
                if not allow_a_write.wait(timeout=30):
                    raise RuntimeError("等待连接 B 保存超时（R3 装置）")
            return value

        def run_a():
            try:
                _seq, board_state = _db_state(self.conn_a)
                a_edit(board_state)
                saved = board_store.save_board(
                    self.conn_a, BOARD, board_state, reason="race_a"
                )
                results["a"] = {
                    "seq": int(saved["seq"]),
                    "pending": saved.get("pending") or {},
                }
            except Exception as exc:  # noqa: BLE001 - 如实带回主线程断言
                results["a_error"] = repr(exc)

        submission.diff_states = hooked
        try:
            thread = threading.Thread(target=run_a, name="conn-a")
            thread.start()
            assert a_diff_done.wait(timeout=30), "连接 A 未完成未提交差异计算"
            assert state["paused"] is True
            _seq, b_state = _db_state(self.conn_b)
            b_edit(b_state)
            b_saved = board_store.save_board(
                self.conn_b, BOARD, b_state, reason="race_b"
            )
            results["b"] = {
                "seq": int(b_saved["seq"]),
                "pending": b_saved.get("pending") or {},
            }
            results["b_db_pending"] = _db_pending(self.conn_b)
            if self.pause_hook is not None:
                self.pause_hook(self.conn_b, b_state, b_saved)
            allow_a_write.set()
            thread.join(timeout=30)
            assert not thread.is_alive(), "连接 A 的写入未在超时内结束（疑似无限重试/死锁）"
        finally:
            submission.diff_states = original
        results["diff_calls"] = state["diff_calls"]
        results["a_diff_len"] = state["a_diff_len"]
        return results


@pytest.fixture()
def two_connections(db_conn, tmp_path):
    """独立文件的第二条连接（同库同构；不用 :memory:）。"""
    from pathlib import Path as _Path
    from agent.storage.db import connect

    saved = _seed(db_conn)
    path = _Path(db_conn.execute("PRAGMA database_list").fetchone()[2])
    conn_b = connect(path)
    yield db_conn, conn_b, saved
    conn_b.close()


# ---------------------------------------------------------------------------
# 1. 6.3 核心：旧 pending 不得覆盖较新 pending
# ---------------------------------------------------------------------------


def test_interleaved_save_keeps_newer_pending(two_connections):
    conn_a, conn_b, _saved = two_connections
    runner = _Interleave(conn_a, conn_b)
    runner.run(
        lambda state: _edit(state, "c1", "第一张（A 修改）"),
        lambda state: _edit(state, "c2", "第二张（B 修改）"),
    )
    assert "a_error" not in runner.results, runner.results.get("a_error")
    assert runner.results["a"]["seq"] == 2
    assert runner.results["b"]["seq"] == 3
    assert runner.results["a_diff_len"] == 1
    assert len((runner.results["b"]["pending"] or {}).get("expressions") or []) == 2

    final_seq, final_state = _db_state(conn_a)
    final_pending = _db_pending(conn_a)
    assert final_seq == 3
    assert {card["id"]: card["content"] for card in final_state["cards"]} == {
        "c1": "第一张（A 修改）",
        "c2": "第二张（B 修改）",
    }
    assert final_pending is not None, "最终必须仍有一份未提交改动"
    assert len(final_pending["expressions"]) == 2, (
        "旧连接 A 的 1 项 pending 覆盖了较新的 2 项结果："
        f"{_pending_signature(final_pending)}"
    )
    assert _pending_signature(final_pending) == sorted(
        [("note_edited", "第一张（A 修改）"), ("note_edited", "第二张（B 修改）")]
    )


def test_stale_write_cannot_insert_pending_when_row_absent(two_connections):
    """较新的保存已落库但 pending 行尚未写出：旧版本不得抢先插入旧结果。"""
    conn_a, conn_b, _saved = two_connections
    runner = _Interleave(conn_a, conn_b)

    def drop_pending(conn, _state, _saved_b):
        conn.execute("DELETE FROM board_pending WHERE board_id = ?", (BOARD,))
        conn.commit()

    runner.pause_hook = drop_pending
    runner.run(
        lambda state: _edit(state, "c1", "第一张（A 修改）"),
        lambda state: _edit(state, "c2", "第二张（B 修改）"),
    )
    assert "a_error" not in runner.results, runner.results.get("a_error")
    final_pending = _db_pending(conn_a)
    assert final_pending is not None, "板面已保存但 pending 未完成时必须补齐（不得留空/留旧）"
    assert len(final_pending["expressions"]) == 2, _pending_signature(final_pending)
    assert _pending_signature(final_pending) == sorted(
        [("note_edited", "第一张（A 修改）"), ("note_edited", "第二张（B 修改）")]
    )


def test_stale_write_cannot_update_existing_pending(two_connections):
    """已有 pending 行时：旧版本的写入不得把它改回旧结果。"""
    conn_a, conn_b, _saved = two_connections
    runner = _Interleave(conn_a, conn_b)
    runner.run(
        lambda state: _edit(state, "c1", "第一张（A 修改）"),
        lambda state: _edit(state, "c2", "第二张（B 修改）"),
    )
    assert "a_error" not in runner.results, runner.results.get("a_error")
    newer = runner.results["b_db_pending"]
    final_pending = _db_pending(conn_a)
    assert _pending_signature(final_pending) == _pending_signature(newer)
    assert len(final_pending["expressions"]) == 2


def test_baseline_change_during_computation_is_not_ignored(two_connections):
    """差异计算期间「成功提交基准」变了：不得写回按旧基准算出的旧结果。"""
    conn_a, conn_b, _saved = two_connections
    runner = _Interleave(conn_a, conn_b)

    def new_baseline(conn, b_state, _saved_b):
        # B 保存后，用户完成了一次提交：基准推进到 seq=2，快照就是当前已保存板面。
        snapshot = submission.project_snapshot(b_state)
        conn.execute(
            "INSERT OR REPLACE INTO board_submissions"
            " (id, board_id, seq, status, after_state, content_hash, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                "sub_r3_baseline2",
                BOARD,
                2,
                "succeeded",
                models.dumps(snapshot),
                submission.content_fingerprint(snapshot),
                models.now_iso(),
            ),
        )
        conn.commit()

    runner.pause_hook = new_baseline
    runner.run(
        lambda state: _edit(state, "c1", "第一张（A 修改）"),
        lambda state: _edit(state, "c2", "第二张（B 修改）"),
    )
    assert "a_error" not in runner.results, runner.results.get("a_error")
    final_pending = _db_pending(conn_a)
    assert final_pending is not None
    assert final_pending["baselineSeq"] == 2, (
        "计算期间基准已推进到 2，写回的却是旧基准："
        f"{final_pending['baselineSeq']}"
    )
    assert final_pending["expressions"] == [], (
        "与最新成功提交一致时不得留下旧基准算出的改动："
        f"{_pending_signature(final_pending)}"
    )


def test_interleaved_recompute_is_bounded(two_connections):
    """条件写入未生效时只做有限重算，不无限循环、不长占写锁。"""
    conn_a, conn_b, _saved = two_connections
    runner = _Interleave(conn_a, conn_b)
    runner.run(
        lambda state: _edit(state, "c1", "第一张（A 修改）"),
        lambda state: _edit(state, "c2", "第二张（B 修改）"),
    )
    assert "a_error" not in runner.results, runner.results.get("a_error")
    assert runner.results["diff_calls"] <= 8, (
        f"未提交差异被重复计算 {runner.results['diff_calls']} 次（疑似无限重试）"
    )


# ---------------------------------------------------------------------------
# 2. 常规路径（不涉及并发）的 pending 语义
# ---------------------------------------------------------------------------


def test_first_save_without_baseline_reports_all_notes(db_conn):
    _seed(db_conn, with_baseline=False)
    pending = _db_pending(db_conn)
    assert pending is not None
    assert pending["baselineSeq"] is None
    assert _pending_signature(pending) == sorted(
        [("note_added", "第一张"), ("note_added", "第二张")]
    )


def test_recompute_failure_does_not_undo_saved_board(db_conn, monkeypatch):
    _seed(db_conn)
    _seq, state = _db_state(db_conn)
    _edit(state, "c1", "第二版正文")

    seam = (
        "refresh_pending_from_state"
        if hasattr(submission, "refresh_pending_from_state")
        else "refresh_pending"
    )

    def _boom(*_args, **_kwargs):
        raise RuntimeError("pending 重算失败（R3 收尾测试注入）")

    monkeypatch.setattr(submission, seam, _boom)
    saved = board_store.save_board(db_conn, BOARD, state, reason="recompute_fail")
    database_seq, database_state = _db_state(db_conn)
    assert database_seq == saved["seq"] == 2
    assert {card["id"]: card["content"] for card in database_state["cards"]}["c1"] == (
        "第二版正文"
    )
    assert "pending 重算失败" in str((saved.get("pending") or {}).get("error") or "")


def test_layout_only_change_does_not_create_content_edits(db_conn):
    _seed(db_conn)
    _seq, state = _db_state(db_conn)
    for card in state["cards"]:
        if card["id"] == "c1":
            card["x"] = float(card.get("x") or 0) + 120.0
    board_store.save_board(db_conn, BOARD, state, reason="layout")
    pending = _db_pending(db_conn)
    assert pending is not None
    kinds = [item["kind"] for item in pending["expressions"]]
    assert kinds == ["layout_only"], kinds


def test_load_pending_returns_the_stored_final_pending(two_connections):
    conn_a, conn_b, _saved = two_connections
    runner = _Interleave(conn_a, conn_b)
    runner.run(
        lambda state: _edit(state, "c1", "第一张（A 修改）"),
        lambda state: _edit(state, "c2", "第二张（B 修改）"),
    )
    stored = _db_pending(conn_a)
    api = board_store.load_pending(conn_a, BOARD)
    assert api["baselineSeq"] == stored["baselineSeq"]
    assert _pending_signature(api) == _pending_signature(stored)
    assert len(api["expressions"]) == 2


def test_normal_save_never_rereads_the_whole_board(db_conn, monkeypatch):
    """正常保存路径不得再整板重读（load_board 0 次）。"""

    def _explode(*_args, **_kwargs):
        raise AssertionError("正常保存不应重新整板读取（load_board）")

    monkeypatch.setattr(board_store, "load_board", _explode)
    _seed(db_conn)
    _seq, state = _db_state(db_conn)
    _edit(state, "c1", "正常保存正文")
    saved = board_store.save_board(db_conn, BOARD, state, reason="no_reread")
    assert saved["seq"] == 2
    assert len((saved.get("pending") or {}).get("expressions") or []) == 1



