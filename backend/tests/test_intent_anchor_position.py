# -*- coding: utf-8 -*-
"""意图提案 position 锚点（P2）：relative → 视图 anchor；absolute / 前端拖拽 → display 点。

口径（工单 task-4）：
* relative 提案写入 display 列 `{"kind":"relative","relative_to":...,"side":...,"gap":...}`，
  视图返回 `anchor={card_id, side, gap}` 且 display 为 None；
* absolute 提案 / 前端拖拽 `{x, y}` 走既有 display 点，anchor 为 None；
* 拖拽覆盖锚点后，视图只按新写入的点显示，不再回退到旧锚点。
"""

from __future__ import annotations

import json

import pytest

from agent.interactive import intent_service

from test_p3_b_support import (
    add_submission,
    add_visible_card,
    intent_scope,
    intent_spec,
    make_board,
    prepare,
)

BOARD = "board_anchor"
SUBMISSION = "sub_anchor"


@pytest.fixture()
def board_env(db_conn):
    prepare(db_conn)
    make_board(db_conn, board_id=BOARD)
    add_submission(db_conn, board_id=BOARD, submission_id=SUBMISSION)
    add_visible_card(db_conn, board_id=BOARD, content="用户材料一")
    return db_conn


def _propose(conn, position=None):
    spec = intent_spec(scope=intent_scope(allowed_actions=["create_card"], max_new_cards=1))
    if position is not None:
        spec["position"] = position
    result = intent_service.propose_intents(
        conn,
        board_id=BOARD,
        submission_id=SUBMISSION,
        intents=[spec],
    )
    assert result["ok"], result
    view = result["intents"][0]
    return view, str(view["intent_id"])


def _stored_display(conn, intent_id: str) -> dict:
    row = conn.execute(
        "SELECT display FROM board_intents WHERE id = ?", (str(intent_id),)
    ).fetchone()
    assert row is not None
    return json.loads(row["display"])


def _relative_position(card_id: str, *, side: str = "right", gap=None) -> dict:
    position = {"kind": "relative", "relative_to": card_id, "side": side}
    if gap is not None:
        position["gap"] = gap
    return position


def test_relative_proposal_returns_anchor_and_no_display(board_env):
    conn = board_env
    card_id = add_visible_card(conn, board_id=BOARD, content="依据卡")
    view, intent_id = _propose(conn, _relative_position(card_id, side="right", gap=24))

    assert view["anchor"] == {"card_id": card_id, "side": "right", "gap": 24}
    assert view["display"] is None

    stored = _stored_display(conn, intent_id)
    assert stored == {
        "kind": "relative",
        "relative_to": card_id,
        "side": "right",
        "gap": 24.0,
    }

    # 版本快照与视图同源：提案当时的 payload 也带 anchor / display。
    version_row = conn.execute(
        "SELECT payload FROM board_intent_versions WHERE intent_id = ?"
        " ORDER BY version DESC LIMIT 1",
        (intent_id,),
    ).fetchone()
    assert version_row is not None
    payload = json.loads(version_row["payload"])
    assert payload["anchor"] == {"card_id": card_id, "side": "right", "gap": 24}
    assert payload["display"] is None

    listed = intent_service.list_intents_view(conn, BOARD)
    listed_view = next(item for item in listed["intents"] if item["intent_id"] == intent_id)
    assert listed_view["anchor"] == {"card_id": card_id, "side": "right", "gap": 24}
    assert listed_view["display"] is None


def test_relative_proposal_keeps_side_and_gap(board_env):
    conn = board_env
    card_id = add_visible_card(conn, board_id=BOARD, content="依据卡")
    view, intent_id = _propose(conn, _relative_position(card_id, side="below", gap=16))

    assert view["anchor"] == {"card_id": card_id, "side": "below", "gap": 16}
    assert view["display"] is None
    assert _stored_display(conn, intent_id) == {
        "kind": "relative",
        "relative_to": card_id,
        "side": "below",
        "gap": 16.0,
    }


def test_relative_display_defaults_missing_side_and_gap(board_env):
    """旧/半成品 display JSON 缺 side / gap 时按 right / 24 解析，不猜坐标。"""
    conn = board_env
    view, intent_id = _propose(conn)
    conn.execute(
        "UPDATE board_intents SET display = ? WHERE id = ?",
        (json.dumps({"kind": "relative", "relative_to": "c_legacy"}), intent_id),
    )
    got = intent_service.get_intent(conn, BOARD, intent_id)
    assert got["anchor"] == {"card_id": "c_legacy", "side": "right", "gap": 24}
    assert got["display"] is None


def test_absolute_proposal_returns_display_point_without_anchor(board_env):
    conn = board_env
    view, intent_id = _propose(conn, {"kind": "absolute", "x": 120.5, "y": -30})

    assert view["display"] == {"x": 120.5, "y": -30.0}
    assert view["anchor"] is None
    assert _stored_display(conn, intent_id) == {
        "kind": "absolute",
        "x": 120.5,
        "y": -30.0,
    }
    assert intent_service.get_intent(conn, BOARD, intent_id)["anchor"] is None


def test_proposal_without_position_keeps_legacy_shape(board_env):
    conn = board_env
    view, intent_id = _propose(conn)

    assert view["display"] is None
    assert view["anchor"] is None
    assert _stored_display(conn, intent_id) == {}


def test_frontend_drag_overwrites_relative_anchor(board_env):
    """前端拖拽写入 {x, y}（set_intent_display）后，锚点让位于真实拖拽位置。"""
    conn = board_env
    card_id = add_visible_card(conn, board_id=BOARD, content="依据卡")
    view, intent_id = _propose(conn, _relative_position(card_id, side="left", gap=8))
    assert view["anchor"] == {"card_id": card_id, "side": "left", "gap": 8}

    saved = intent_service.set_intent_display(
        conn, board_id=BOARD, intent_id=intent_id, x=33.5, y=-12
    )
    assert saved["ok"] is True
    assert saved["display"] == {"x": 33.5, "y": -12.0}

    after = intent_service.get_intent(conn, BOARD, intent_id)
    assert after["display"] == {"x": 33.5, "y": -12.0}
    assert after["anchor"] is None
    assert _stored_display(conn, intent_id) == {"x": 33.5, "y": -12.0}


def test_invalid_position_is_rejected_before_persisting(board_env):
    """relative 缺 side 由程序拒绝：不落半截意图，也不写 display。"""
    conn = board_env
    bad = intent_spec(scope=intent_scope(allowed_actions=["create_card"], max_new_cards=1))
    bad["position"] = {"kind": "relative", "relative_to": "c_any"}  # 缺 side
    rejected = intent_service.propose_intents(
        conn,
        board_id=BOARD,
        submission_id=SUBMISSION,
        intents=[bad],
    )
    assert rejected["ok"] is False
    assert rejected["code"] == "invalid_intent"
    count = conn.execute("SELECT COUNT(*) AS count FROM board_intents").fetchone()["count"]
    assert count == 0
