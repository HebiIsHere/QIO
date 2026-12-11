# -*- coding: utf-8 -*-
"""R3-B 回归：写入已应用但意图收不了口（账本键不可见 / 成功轮不对账 / 恢复文案陈旧）。

真实故障（2026-12-10 预览库）：
- 08:43 首轮续作把成果卡写进板面（board_operations applied）后收尾崩（dict 无 mode，已修）；
- 21:05 用户恢复意图后重试：写工具被 scope_limit 挡住（额度按整个意图累计），模型
  改调 board_finish_intent(failed)，但 operation_keys 只能猜（board_inspect 只给计数，
  不给真实 operation_key），返回 unknown_operation_keys；
- 轮次 completed，但意图仍停在 approved：前端如实显示「已确认（等待执行）」，
  已生成的成果卡与意图卡 / 详情同时存在，再点确认只会重复一轮。

本案钉住：
1) board_inspect 的每个意图都带真实操作账本（operation_key/动作/状态/结果 id）；
2) finish_intent 收到猜错的键时，把真实账本键交还给模型（同一轮可改）；
3) 用真实账本键可以正常收口（completed）；
4) 成功轮结束时，「approved/running 且已有 applied 写入」的意图被对账成
   partially_completed，progress 写明「本轮已结束但还没收口」（不伪造完成、不改额度）；
   模型已声明的 failed/partially_completed 不被覆盖；
5) recover 清掉暂停期遗留的 progress 文案。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from agent.interactive import board_store, intent_service, models, submission
from test_p3_b_support import (
    FakeApp,
    add_submission,
    add_visible_card,
    board_tools,
    bound,
    intent_scope,
    intent_spec,
    make_board,
    prepare,
)

BOARD = "board_p3"
SUBMISSION = "sub_p3_1"


@pytest.fixture()
def env(db_conn):
    prepare(db_conn)
    make_board(db_conn)
    add_submission(db_conn)
    add_visible_card(db_conn, content="用户材料")
    app = FakeApp(db_conn)
    return db_conn, app, board_tools(app)


def _approved_intent(conn, *, title: str = "整理材料", max_new_cards: int = 1) -> str:
    proposed = intent_service.propose_intents(
        conn,
        board_id=BOARD,
        submission_id=SUBMISSION,
        intents=[
            intent_spec(
                scope=intent_scope(allowed_actions=["create_card"], max_new_cards=max_new_cards),
                title=title,
            )
        ],
    )
    assert proposed["ok"], proposed
    intent_id = proposed["intents"][0]["intent_id"]
    confirmed = intent_service.confirm_intents(conn, board_id=BOARD, intent_ids=[intent_id])
    assert confirmed["ok"], confirmed
    return intent_id


def _applied_operation(conn, intent_id: str, *, result_id: str = "c_dinner") -> str:
    """落一条真实形状的 applied 账本（故障现场：成果卡已写进板面、意图没收口）。"""
    key = SUBMISSION + ":" + intent_id + ":create-dinner-card-v1"
    stamp = models.now_iso()
    conn.execute(
        "INSERT INTO board_operations"
        " (id, board_id, intent_id, operation_key, request_hash, action, status,"
        "  before, after, result, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, 'create_card', 'applied', ?, ?, ?, ?, ?)",
        (
            "bo_r3b_" + intent_id[-6:],
            BOARD,
            intent_id,
            key,
            "hash-" + key,
            models.dumps({}),
            models.dumps({"id": result_id}),
            models.dumps({"card_id": result_id}),
            stamp,
            stamp,
        ),
    )
    conn.commit()
    return key


def _row(conn, intent_id: str):
    return conn.execute("SELECT * FROM board_intents WHERE id = ?", (intent_id,)).fetchone()


def _progress(conn, intent_id: str) -> dict:
    return models.loads(_row(conn, intent_id)["progress"], {}) or {}


def _snapshot_submission(conn) -> None:
    """board_inspect 读提交快照：把当前板面投影成这次提交的 A 版。"""
    snapshot_state = submission.project_snapshot(board_store.current_state(conn, BOARD))
    conn.execute(
        "UPDATE board_submissions SET visible = ?, after_state = ? WHERE id = ?",
        (models.dumps(snapshot_state), models.dumps(snapshot_state), SUBMISSION),
    )
    conn.commit()


@pytest.mark.anyio
async def test_board_inspect_exposes_real_operation_ledger(env):
    conn, _app, tools = env
    intent_id = _approved_intent(conn)
    # 先拍提交快照（A 版：只有材料卡），再在当前板面写入成果卡 —— 正是真实故障的形状：
    # 成果在提交之后写进板面，A 版永远看不到它。
    _snapshot_submission(conn)
    result_card = add_visible_card(conn, content="## 两套能直接做的")
    key = _applied_operation(conn, intent_id, result_id=result_card)
    with bound(board_id=BOARD, submission_id=SUBMISSION):
        inspected = await tools["board_inspect"].run()
    assert inspected.ok is True, inspected
    entry = next(item for item in inspected.data["intents"] if item["intent_id"] == intent_id)
    ledger = entry["ledger"]
    assert [op["operation_key"] for op in ledger] == [key], ledger
    assert ledger[0]["action"] == "create_card"
    assert ledger[0]["status"] == "applied"
    assert ledger[0]["result_id"] == result_card
    # A 版（cards）里没有成果卡；当前板面的核对视图必须如实说它还在
    assert result_card not in {item["id"] for item in inspected.data["cards"]}
    applied = inspected.data["current_board"]["applied_results"]
    assert len(applied) == 1, applied
    assert applied[0]["intent_id"] == intent_id
    assert applied[0]["operation_key"] == key
    assert applied[0]["result_id"] == result_card
    assert applied[0]["present"] is True


def test_finish_intent_reports_real_ledger_keys_when_guess_is_wrong(env):
    conn, *_ = env
    intent_id = _approved_intent(conn)
    key = _applied_operation(conn, intent_id)
    guessed = intent_id + ":create_dinner_card:v1"  # 真实故障里模型猜的形状
    result = intent_service.finish_intent(
        conn,
        board_id=BOARD,
        intent_id=intent_id,
        expected_version=1,
        outcome="completed",
        summary="按账本收口",
        operation_keys=[guessed],
    )
    assert result["ok"] is False
    assert result["code"] == "unknown_operation_keys"
    # _fail 把 data 合并到顶层（与其它意图服务错误一致）
    assert key in result["applied_operation_keys"]
    assert result["ledger"][0]["operation_key"] == key
    assert key in result["error"], "错误信息必须把真实键交还给模型"


def test_finish_intent_accepts_real_ledger_key(env):
    conn, *_ = env
    intent_id = _approved_intent(conn)
    key = _applied_operation(conn, intent_id)
    result = intent_service.finish_intent(
        conn,
        board_id=BOARD,
        intent_id=intent_id,
        expected_version=1,
        outcome="completed",
        summary="成果卡已在板面上",
        operation_keys=[key],
    )
    assert result["ok"] is True, result
    view = intent_service.get_intent(conn, BOARD, intent_id)
    assert view["status"] == "completed"
    assert view["operations_summary"]["applied"] == 1
    # 完成声明必须把 progress 从「已恢复 / 已暂停」改成真实完成文案
    assert "已完成" in str(_progress(conn, intent_id).get("text") or "")


def _reconcile_like_success_turn(conn, intent_id: str) -> None:
    from agent.services.turn_orchestrator import TurnOrchestrator

    orchestrator = TurnOrchestrator(SimpleNamespace(conn=conn))
    orchestrator._reconcile_applied_writes(
        conn,
        board_id=BOARD,
        intent_ids=[intent_id],
        reason="turn_ended_without_completion",
        progress_text="本轮已结束，已应用 {applied} 项写入但还没有收口（结果在板面上，可按账本 finish_intent）",
        only_statuses=("approved", "running"),
    )


def test_success_turn_reconcile_marks_applied_intent_partially_completed(env):
    conn, *_ = env
    intent_id = _approved_intent(conn)
    _applied_operation(conn, intent_id)
    version_before = int(_row(conn, intent_id)["version"])
    _reconcile_like_success_turn(conn, intent_id)
    view = intent_service.get_intent(conn, BOARD, intent_id)
    assert view["status"] == "partially_completed", view["status"]
    # 不伪造完成、不重置额度、授权版本不变（CAS / 防重复语义不变）
    assert view["operations_summary"]["applied"] == 1
    assert int(_row(conn, intent_id)["version"]) == version_before
    progress = _progress(conn, intent_id)
    assert progress.get("done") == 1
    assert "本轮已结束" in str(progress.get("text") or "")
    assert "1 项写入" in str(progress.get("text") or "")
    assert _row(conn, intent_id)["reason"] == "turn_ended_without_completion"


def test_success_turn_reconcile_does_not_override_declared_failure(env):
    conn, *_ = env
    intent_id = _approved_intent(conn)
    key = _applied_operation(conn, intent_id)
    declared = intent_service.finish_intent(
        conn,
        board_id=BOARD,
        intent_id=intent_id,
        expected_version=1,
        outcome="failed",
        summary="模型已声明失败",
        operation_keys=[key],
    )
    assert declared["ok"] is True, declared
    _reconcile_like_success_turn(conn, intent_id)
    assert intent_service.get_intent(conn, BOARD, intent_id)["status"] == "failed"
    assert "本轮已结束" not in str(_progress(conn, intent_id).get("text") or "")


def test_recover_replaces_stale_pause_progress_text(env):
    conn, *_ = env
    intent_id = _approved_intent(conn)
    _applied_operation(conn, intent_id)
    paused = intent_service.pause_intent(
        conn, board_id=BOARD, intent_id=intent_id, expected_version=1
    )
    assert paused["ok"], paused
    # 真实现场：暂停时 progress 由执行层写成「已暂停：等待你确认继续」
    conn.execute(
        "UPDATE board_intents SET progress = ? WHERE id = ?",
        (models.dumps({"done": 0, "total": 1, "text": "已暂停：等待你确认继续"}), intent_id),
    )
    conn.commit()
    recovered = intent_service.recover_intent(
        conn, board_id=BOARD, intent_id=intent_id, expected_version=2
    )
    assert recovered["ok"], recovered
    progress = _progress(conn, intent_id)
    text = str(progress.get("text") or "")
    assert "已暂停" not in text, text
    assert "已恢复" in text, text
    assert "1 项已应用写入" in text, text
    assert progress.get("done") == 1

def test_self_heal_reconciles_stalled_applied_intent(env):
    """读取清单前自愈：轮已结束、意图还停在 approved、账本已有 applied -> 部分完成。"""
    conn, *_ = env
    intent_id = _approved_intent(conn)
    _applied_operation(conn, intent_id)
    reconciled = intent_service.reconcile_stalled_applied_intents(conn, board_id=BOARD)
    assert [item["intent_id"] for item in reconciled] == [intent_id], reconciled
    view = intent_service.get_intent(conn, BOARD, intent_id)
    assert view["status"] == "partially_completed"
    text = str(_progress(conn, intent_id).get("text") or "")
    assert "本轮已结束" in text and "1 项写入" in text


def test_self_heal_does_not_touch_intent_with_active_turn(env):
    """有活跃 Turn 认领的意图一律不动（避免把正在跑的执行误降级）。"""
    conn, *_ = env
    intent_id = _approved_intent(conn)
    _applied_operation(conn, intent_id)
    from agent.interactive import submission as submission_module

    claimed = submission_module.claim_intent_turns(
        conn, board_id=BOARD, intent_ids=[intent_id], submission_id=SUBMISSION
    )
    assert claimed["ok"], claimed
    submission_module.bind_claimed_turn(conn, intent_ids=[intent_id], turn_id="turn_r3b_active")
    try:
        reconciled = intent_service.reconcile_stalled_applied_intents(conn, board_id=BOARD)
        assert reconciled == [], reconciled
        assert intent_service.get_intent(conn, BOARD, intent_id)["status"] == "approved"
    finally:
        submission_module.release_intent_turns(
            conn, intent_ids=[intent_id], turn_id="turn_r3b_active", status="done"
        )

def test_finish_intent_can_complete_from_partially_completed(env):
    """真实故障的收口路径：意图已 partially_completed + 账本 applied，用真实键声明 completed。"""
    conn, *_ = env
    intent_id = _approved_intent(conn)
    key = _applied_operation(conn, intent_id)
    # 真实现场：recover 把 version 与 authorization.version 一起提到 v3；这里照同样形状构造
    row = _row(conn, intent_id)
    authorization = models.loads(row["authorization"], {}) or {}
    authorization["version"] = 3
    conn.execute(
        "UPDATE board_intents SET status = 'partially_completed', version = 3, authorization = ?"
        " WHERE id = ?",
        (models.dumps(authorization), intent_id),
    )
    conn.commit()
    declared = intent_service.finish_intent(
        conn,
        board_id=BOARD,
        intent_id=intent_id,
        expected_version=3,
        outcome="completed",
        summary="成果卡一直在板面上，按账本收口",
        operation_keys=[key],
    )
    assert declared["ok"] is True, declared
    view = intent_service.get_intent(conn, BOARD, intent_id)
    assert view["status"] == "completed"
    assert "已完成" in str(_progress(conn, intent_id).get("text") or "")