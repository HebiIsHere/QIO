# -*- coding: utf-8 -*-
"""task-6 回归：续作/重试轮收尾崩溃（dict 无 mode）、暂停仍重试、已应用写入对账、
turn_traces 收口、程序轮队列快照脱敏。

真实故障（2026-12-10 预览库）：意图确认后连续 7 次续作轮全部以
reason="AttributeError: 'dict' object has no attribute 'mode'" 失败；turn_traces 停在 running。
根因：interactive/submission.py:1814 的续作轮绑定触发 turn_orchestrator.build_context 里
「互动提交材料读授权」分支，该分支把话题判定变量 decision 覆盖成授权结果 dict；
收尾 finish() 读 decision.mode 时抛 AttributeError（整轮已跑完模型与工具，写入已应用，
但没有 finish_intent → 额度被已应用操作永久占住）。

本案钉住：
1. 真实编排链路里「带材料附件的互动提交轮」能正常完成（根因）；
2. 收尾 trace 注解遇到非 TopicDecision 不得崩掉一轮；
3. paused 意图的自动 / 手动重试都被拒绝并给真实原因；
4. 失败轮里已应用的写入被对账（partially_completed / paused 保留），额度不重置，
   下轮可按已应用账本 finish_intent 收口；
5. 失败轮的 turn_traces 收口（status=failed、ended_at、duration_ms、error）；
6. 程序轮（续作轮）队列快照只给 kind/label/display，不输出内部指令原文；普通轮不变。
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent.api.bus import EventBus
from agent.config import Settings
from agent.core.turn import TurnContext, TurnManager
from agent.credentials.store import MemoryKeyring
from agent.interactive import intent_service, records, submission
from agent.services.app import AppContext
from agent.storage.db import connect
from agent.storage.migrate import apply_migrations
from agent.trace.recorder import TurnTracer
from agent.trace.store import TraceStore

from pm_qio032_submit_first_round_materials import (
    BOARD as FIRST_ROUND_BOARD,
    _CapturingAdapter,
    _seed_board,
    app_ctx,
)
from test_p3_b_support import add_submission, intent_scope, intent_spec, make_board, prepare

BOARD = "board_task6"
SUBMISSION = "sub_task6"
TOPIC = "topic-task6"


def _models_dumps(value) -> str:
    from agent.interactive import models

    return models.dumps(value)


def _seed_board_env(conn) -> None:
    prepare(conn)
    make_board(conn, board_id=BOARD)
    add_submission(conn, board_id=BOARD, submission_id=SUBMISSION)
    conn.execute(
        "UPDATE board_submissions SET resume_state = ? WHERE id = ?",
        (_models_dumps({"kind": "submission", "topicId": TOPIC}), SUBMISSION),
    )


def _approved_intent(conn, *, title: str = "整理材料") -> str:
    proposed = intent_service.propose_intents(
        conn,
        board_id=BOARD,
        submission_id=SUBMISSION,
        intents=[
            intent_spec(
                scope=intent_scope(allowed_actions=["create_card"], max_new_cards=1),
                title=title,
            )
        ],
    )
    assert proposed["ok"], proposed
    intent_id = proposed["intents"][0]["intent_id"]
    confirmed = intent_service.confirm_intents(conn, board_id=BOARD, intent_ids=[intent_id])
    assert confirmed["ok"], confirmed
    return intent_id


def _add_applied_operation(conn, intent_id: str, *, operation_key: str = "task6-create-card-v1") -> None:
    """直接落一条真实形状的 applied 账本（故障现场：写入已应用、轮次随后失败）。"""
    from agent.interactive import models

    stamp = models.now_iso()
    conn.execute(
        "INSERT INTO board_operations"
        " (id, board_id, intent_id, operation_key, request_hash, action, status,"
        "  before, after, result, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, 'create_card', 'applied', ?, ?, ?, ?, ?)",
        (
            "bo_task6_" + intent_id[-6:],
            BOARD,
            intent_id,
            operation_key,
            "hash-" + operation_key,
            _models_dumps({}),
            _models_dumps({"id": "c_task6"}),
            _models_dumps({"card_id": "c_task6"}),
            stamp,
            stamp,
        ),
    )
    conn.commit()


class FakeTurn:
    def __init__(self, turn_id: str, message: str = "", topic_id: str | None = None) -> None:
        self.turn_id = turn_id
        self.message = message
        self.topic_id = topic_id


class FakeTurns:
    """真实 TurnManager 之外的受理替身：记录提交、返回带 turn_id 的轮次。"""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def submit(self, message: str, topic_id: str | None = None, **kwargs):
        turn = FakeTurn(f"turn_fake_{len(self.calls) + 1}", message, topic_id)
        self.calls.append({"message": message, "topicId": topic_id, "turn": turn})
        return turn


@pytest.fixture()
def board_env(db_conn):
    _seed_board_env(db_conn)
    return db_conn


# ---------------------------------------------------------------------------
# 1. 根因：真实编排链路里的互动提交轮（带材料附件）必须能正常收尾
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_interactive_submission_turn_with_material_attachment_completes(app_ctx):
    """旧代码在这条路径上 100% 崩：收尾 finish() 的 plan.decision 是授权结果 dict。

    _seed_board 里有两份真实附件，提交快照允许读取 → 触发互动提交材料读授权分支
    （正是它覆盖了话题判定变量）。断言：整轮 completed、无 error、turn_traces 收口、
    回答真的落库。
    """
    ctx = app_ctx
    seeded = _seed_board(ctx, Path(ctx.settings.data_dir).parent)
    assert seeded["txt"].id and seeded["png"].id
    topic = ctx.topics.nodes.create_topic("互动提交收尾").id
    adapter = _CapturingAdapter()

    async def _return(value):
        return value

    ctx.build_adapter = lambda: _return(adapter)  # type: ignore[assignment]

    holder: dict = {}

    def accept(**kwargs) -> dict:
        turn = ctx.turns.submit(str(kwargs.get("message") or ""), topic)
        turn.mode = "interactive"
        turn.board_id = str(kwargs.get("board_id") or "")
        turn.board_submission_id = str(kwargs.get("submission_id") or "")
        turn.board_topic_id = str(topic)
        turn.board_attempt = 1
        holder["turn"] = turn
        return {"ok": True, "turnId": turn.turn_id, "topicId": topic}

    result = await submission.submit_board(
        ctx.conn, FIRST_ROUND_BOARD, turn_acceptor=accept
    )
    assert result["status"] == "succeeded", result
    turn_id = str(result["turnId"])
    turn_result = await ctx.turns.wait(turn_id, timeout=90)

    turn = holder["turn"]
    assert turn_result is not None, "本轮没有结果"
    assert turn_result.get("ok") is True, turn_result
    assert turn.status == "completed", (turn.status, turn.error)
    assert not turn.error, turn.error
    assert adapter.calls, "模型没有被调用（说明早就在装配阶段炸了）"
    trace = ctx.trace_store.get(turn_id)
    assert trace is not None, "turn_traces 没有这一轮"
    assert trace["status"] == "done" and trace["ended_at"], trace


# ---------------------------------------------------------------------------
# 2. 收尾 trace 注解不得成为整轮失败点
# ---------------------------------------------------------------------------


def test_finish_tolerates_non_topic_decision():
    """即使 decision 类型意外（历史 / 未来接线错误），已经跑完的一轮不许在收尾崩。"""
    from agent.services.turn_orchestrator import TurnOrchestrator

    topics: list[dict] = []
    finished: list[dict] = []

    class _Tracer:
        def topic(self, **info):
            topics.append(info)

    class _Store:
        def finish(self, turn_id, status, **kwargs):
            finished.append({"turn_id": turn_id, "status": status, **kwargs})

    app = SimpleNamespace(
        bindings=SimpleNamespace(mark_status=lambda *a, **k: None),
        trace_store=_Store(),
    )
    orchestrator = TurnOrchestrator(app)
    ctx = SimpleNamespace(turn_id="turn_task6_finish", trace=_Tracer())
    plan = SimpleNamespace(
        topic="topic-a",
        decision={"verdict": "allow"},  # 触发故障的形状：不是 TopicDecision
        prediction=SimpleNamespace(scores={}, backend_used="rules"),
        new_topic_candidate=False,
    )
    result = SimpleNamespace(final_content="回答正文", final_annotation=None)

    orchestrator.finish(ctx, plan, result, "topic-a")

    assert finished and finished[-1]["status"] == "done", finished
    assert topics and topics[-1].get("operation") == "none", topics
    assert ctx.result["ok"] is True


# ---------------------------------------------------------------------------
# 3. paused 意图：自动 / 手动重试必须拒绝启动并给真实原因
# ---------------------------------------------------------------------------


def test_paused_intent_manual_retry_is_refused_with_real_reason(board_env):
    conn = board_env
    intent_id = _approved_intent(conn)
    view = intent_service.get_intent(conn, BOARD, intent_id)
    paused = intent_service.pause_intent(
        conn, board_id=BOARD, intent_id=intent_id, expected_version=int(view["version"])
    )
    assert paused["ok"] is True, paused

    turns = FakeTurns()
    started = submission.start_interactive_turn(
        conn,
        turn_submitter=turns.submit,
        board_id=BOARD,
        intent_ids=[intent_id],
        submission_id=SUBMISSION,
        source="manual_retry",
    )
    assert started["ok"] is False, started
    assert started["code"] == "intent_paused", started
    assert "暂停" in str(started["reason"]), started
    assert started["turnId"] is None
    assert turns.calls == [], "暂停意图不得再创建续作轮"
    assert submission.active_intent_turn(conn, intent_id) is None


def test_paused_intent_is_not_scheduled_for_auto_retry(board_env):
    from agent.services.turn_orchestrator import TurnOrchestrator

    conn = board_env
    intent_id = _approved_intent(conn)
    # 先有一次真实可恢复失败（会排自动重试），再把意图暂停：已排的重试也不许再开轮。
    intent_service.record_retry_failure(
        conn, board_id=BOARD, intent_ids=[intent_id], reason="temporary timeout"
    )
    assert intent_service.pending_auto_retries(conn, board_id=BOARD), "前置：应有一次待自动重试"
    view = intent_service.get_intent(conn, BOARD, intent_id)
    intent_service.pause_intent(
        conn, board_id=BOARD, intent_id=intent_id, expected_version=int(view["version"])
    )
    assert intent_service.pending_auto_retries(conn, board_id=BOARD) == [], (
        "暂停的意图不得被自动重试排轮"
    )

    turns = FakeTurns()
    app = SimpleNamespace(conn=conn, turns=turns)
    orchestrator = TurnOrchestrator(app)
    ctx = SimpleNamespace(
        mode="interactive",
        notify=False,
        board_id=BOARD,
        board_intent_ids=(intent_id,),
        status="failed",
        error="temporary timeout",
        cancelled=False,
        turn_id="turn_task6_paused",
    )
    orchestrator._finish_interactive_turn(ctx, failed=True)
    assert turns.calls == [], "暂停意图在轮末也不得被自动重试拉起"
    assert intent_service.get_intent(conn, BOARD, intent_id)["status"] == "paused"


# ---------------------------------------------------------------------------
# 4. 已应用写入的对账：不重置额度、不伪造完成、暂停保持暂停
# ---------------------------------------------------------------------------


def test_failed_turn_reconciles_applied_write_and_can_finish(board_env):
    from agent.services.turn_orchestrator import TurnOrchestrator

    conn = board_env
    intent_id = _approved_intent(conn)
    before = intent_service.get_intent(conn, BOARD, intent_id)
    _add_applied_operation(conn, intent_id)
    used_before = intent_service.new_objects_used(conn, intent_id)
    assert used_before["cards"] == 1

    turns = FakeTurns()
    orchestrator = TurnOrchestrator(SimpleNamespace(conn=conn, turns=turns))
    ctx = SimpleNamespace(
        mode="interactive",
        notify=False,
        board_id=BOARD,
        board_intent_ids=(intent_id,),
        status="failed",
        error="AttributeError: 'dict' object has no attribute 'mode'",
        cancelled=False,
        turn_id="turn_task6_applied",
    )
    orchestrator._finish_interactive_turn(ctx, failed=True)

    after = intent_service.get_intent(conn, BOARD, intent_id)
    assert after["status"] == "partially_completed", after
    assert after["version"] == before["version"], "对账不得推进意图版本（CAS / record_key 稳定）"
    # 额度保留：已应用的写入继续占额度，绝不用「重置额度」绕过防重复语义。
    assert intent_service.new_objects_used(conn, intent_id)["cards"] == 1
    assert after["scope"]["max_new_cards"] == 1
    row = conn.execute(
        "SELECT progress FROM board_intents WHERE id = ?", (intent_id,)
    ).fetchone()
    progress = json.loads(row["progress"])
    assert "已应用 1 项写入" in progress["text"], progress

    # 下一轮可按已应用账本收口（允许 finish，而不是永远被 running 卡住）。
    finished = intent_service.finish_intent(
        conn,
        board_id=BOARD,
        intent_id=intent_id,
        expected_version=int(after["version"]),
        outcome="completed",
        summary="按已应用写入完成",
        operation_keys=["task6-create-card-v1"],
    )
    assert finished["ok"] is True, finished
    assert finished["status"] == "completed", finished


def test_failed_turn_keeps_paused_intent_paused_but_records_applied_facts(board_env):
    from agent.services.turn_orchestrator import TurnOrchestrator

    conn = board_env
    intent_id = _approved_intent(conn)
    view = intent_service.get_intent(conn, BOARD, intent_id)
    intent_service.pause_intent(
        conn, board_id=BOARD, intent_id=intent_id, expected_version=int(view["version"])
    )
    paused = intent_service.get_intent(conn, BOARD, intent_id)
    _add_applied_operation(conn, intent_id)

    turns = FakeTurns()
    orchestrator = TurnOrchestrator(SimpleNamespace(conn=conn, turns=turns))
    ctx = SimpleNamespace(
        mode="interactive",
        notify=False,
        board_id=BOARD,
        board_intent_ids=(intent_id,),
        status="failed",
        error="turn_failed",
        cancelled=False,
        turn_id="turn_task6_paused_applied",
    )
    orchestrator._finish_interactive_turn(ctx, failed=True)

    after = intent_service.get_intent(conn, BOARD, intent_id)
    assert after["status"] == "paused", "暂停是用户 / 系统的有意状态，对账不得放行"
    assert after["version"] == paused["version"], "对账不得推进版本"
    row = conn.execute(
        "SELECT progress FROM board_intents WHERE id = ?", (intent_id,)
    ).fetchone()
    progress = json.loads(row["progress"])
    assert "已应用 1 项写入" in progress["text"], progress
    assert turns.calls == [], "暂停意图不得被自动重试拉起"


# ---------------------------------------------------------------------------
# 5. turn_traces 在失败时必须收口
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_failed_turn_closes_trace(tmp_path):
    conn = connect(tmp_path / "trace.db")
    apply_migrations(conn)
    ctx = AppContext(Settings(data_dir=tmp_path), conn, EventBus())
    ctx.credentials._kr = MemoryKeyring()
    trace_store: TraceStore = ctx.trace_store

    async def failing_runner(turn_ctx):
        tracer = TurnTracer(trace_store, turn_ctx.turn_id)
        turn_ctx.trace = tracer
        trace_store.ensure_started(turn_ctx.turn_id, initial_topic="topic-x")
        with tracer.phase("agent_loop"):
            pass
        raise AttributeError("'dict' object has no attribute 'mode'")

    ctx.turns.set_runner(failing_runner)
    turn = ctx.turns.submit("触发失败的一轮")
    result = await ctx.turns.wait(turn.turn_id, timeout=30)

    assert result is not None
    assert result.get("ok") is False, result
    row = trace_store.get(turn.turn_id)
    assert row is not None, "turn_traces 没有这一轮"
    assert row["status"] == "failed", row
    assert row["ended_at"], row
    assert row["duration_ms"] is not None, row
    assert "AttributeError" in str(row["error"]), row
    phases = json.loads(row["phases"]) if isinstance(row["phases"], str) else row["phases"]
    assert phases and phases.get("spans"), phases


# ---------------------------------------------------------------------------
# 6. 程序轮队列快照脱敏（续作轮不得把内部指令原文交给前端）
# ---------------------------------------------------------------------------


def test_continuation_turn_is_marked_and_queue_snapshot_hides_internal_text(board_env):
    conn = board_env
    intent_id = _approved_intent(conn)

    class _RealTurnManager(FakeTurns):
        """真实 TurnContext + 真实队列快照，但不真的执行（仅验证快照形状）。"""

        def __init__(self) -> None:
            super().__init__()
            self.manager = TurnManager()

        def submit(self, message: str, topic_id: str | None = None, **kwargs):
            turn = TurnContext(
                turn_id=f"turn_fake_{len(self.calls) + 1}",
                message=message,
                initial_topic=topic_id,
                current_topic=topic_id,
            )
            self.calls.append({"message": message, "topicId": topic_id, "turn": turn})
            return turn

    turns = _RealTurnManager()
    started = submission.start_interactive_turn(
        conn,
        turn_submitter=turns.submit,
        board_id=BOARD,
        intent_ids=[intent_id],
        submission_id=SUBMISSION,
        source="manual_retry",
        retry_attempt=7,
        retry_limit=3,
        attempt=7,
    )
    assert started["ok"] is True, started
    turn = turns.calls[0]["turn"]
    assert turn.message_kind == records.KIND_INTENT_EXECUTION
    assert turn.message_label == "提交成果 · 程序续作"
    assert turn.message_display == "按已确认范围继续执行"
    assert "【互动意图续作】" in turn.message, "模型侧 / journal 的原文不受影响"

    manager = turns.manager
    manager._active = turn
    snapshot = manager.snapshot()
    running = snapshot["running"]
    assert running["kind"] == records.KIND_INTENT_EXECUTION
    assert running["label"] == "提交成果 · 程序续作"
    assert running["display"] == "按已确认范围继续执行"
    assert running["state"] == "running"
    assert "message" not in running, "程序轮不得把内部指令原文交给前端"
    dumped = json.dumps(snapshot, ensure_ascii=False)
    for leaked in (BOARD, SUBMISSION, intent_id, "尝试：第", "授权版本"):
        assert leaked not in dumped, f"队列快照泄露内部数据：{leaked}"

    # 普通用户轮保持既有形状（message 前 120 字），行为不变。
    normal = TurnContext(turn_id="turn_user_1", message="帮我整理这张卡")
    manager._pending = [normal]
    assert manager.snapshot()["queued"] == [
        {"turn_id": "turn_user_1", "message": "帮我整理这张卡"}
    ]
    long_normal = TurnContext(turn_id="turn_user_2", message="x" * 300)
    assert manager.queue_entry(long_normal, "queued")["message"] == "x" * 120

    # 取消记录同样按类型脱敏。
    manager._record_cancelled(turn)
    cancelled = manager.snapshot()["cancelled"][-1]
    assert cancelled["kind"] == records.KIND_INTENT_EXECUTION
    assert "message" not in cancelled
