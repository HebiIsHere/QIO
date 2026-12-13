# -*- coding: utf-8 -*-
"""QIO 0.3.8 #6：「立即整理」只说「已启动」，知识整理记录却为空。

缺陷
----
设置页「立即整理」走 POST /api/maintenance/run → MaintenanceScheduler.run_manual()
→ run_once()：只做工具输出清理与自动化建议，**知识整理**（变化日志 → 批次 →
合并 / 整理 / 提问）只在定时循环里发生。于是界面提示「后台整理已启动」，而星球
「整理记录」永远是 0 —— 用户的动作没有落到任何批次记录上。

修好后的行为（本文件钉住）
--------------------------
* 手动动作走**已有**的知识维护链路：maybe_run(manual=True) → 快照 → runner.run_batch，
  批次记录由 runner 的 create_batch / finish_batch 真实写入（trigger=manual）；
* 与定时任务共用同一道并发门禁与运行状态：连点 / 双击合并到同一批次；
* 返回结果明确区分：no_pending / already_running / completed / failed；
* 失败保留处理位置（last_processed_seq 不动）⇒ 待处理变化还在，可以直接重试。

只用临时库 + 假模型适配器，不联网。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from agent.api.bus import EventBus
from agent.config import Settings
from agent.credentials.store import MemoryKeyring
from agent.maintenance import changes, store
from agent.maintenance.models import MaintenanceRunOutcome, MaintenanceSnapshot
from agent.services.app import AppContext
from agent.storage.db import connect
from agent.storage.migrate import apply_migrations


def _app(tmp_path: Path, name: str = "qio038_e") -> AppContext:
    conn = connect(tmp_path / f"{name}.db")
    apply_migrations(conn)
    ctx = AppContext(Settings(data_dir=tmp_path / name), conn, EventBus())
    ctx.credentials._kr = MemoryKeyring()
    return ctx


#: 有效的维护输出（空候选：一轮真实执行、没有要改的东西）。
EMPTY_OUTPUT = json.dumps({"candidates": []}, ensure_ascii=False)


class _FakeAdapter:
    """最小可用的模型适配器替身：只回答一段合法的维护 JSON。"""

    model = "fake-maintenance"

    def __init__(self, *, delay: float = 0.0, fail: bool = False) -> None:
        self.delay = delay
        self.fail = fail
        self.calls = 0

    async def complete(self, messages, tools=None, temperature=None, **_kwargs):  # noqa: ANN001
        self.calls += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.fail:
            raise RuntimeError("模型服务不可用（假厂商）")

        class _Message:
            content = EMPTY_OUTPUT

        class _Completion:
            message = _Message()

        return _Completion()


def _seed_changes(ctx: AppContext, count: int = 5) -> list[str]:
    """5 条正式生效的知识变化 = 5 项待处理（与实测复现一致）。"""
    ids: list[str] = []
    for index in range(count):
        knowledge_id = f"k_{index}"
        changes.record_effective_change(
            ctx.conn,
            knowledge_id=knowledge_id,
            chain_id=f"c_{index}",
            version=1,
            source="main_chat",
        )
        ids.append(knowledge_id)
    ctx.conn.commit()
    return ids


def _batch_rows(ctx: AppContext) -> list[dict]:
    return store.list_batches(ctx.conn)


def test_manual_run_without_pending_work_reports_no_pending(tmp_path):
    """没有待处理变化：不是「未达阈值」，而是「没有可整理的内容」，且不写批次。"""
    ctx = _app(tmp_path, "no_pending")

    async def run() -> dict:
        return await ctx.maintenance.run_knowledge_now()

    result = asyncio.run(run())
    assert result["reason"] == "no_pending", result
    assert result["ok"] is True and result["accepted"] is True
    assert result["started"] is False
    assert _batch_rows(ctx) == []
    ctx.conn.close()


def test_manual_run_creates_real_batch_and_advances_position(tmp_path):
    """存在可处理变更时，手动触发会写出真实批次（trigger=manual、带状态）。"""
    ctx = _app(tmp_path, "success")
    _seed_changes(ctx, 5)
    adapter = _FakeAdapter()

    async def _build(_usage: str):
        return adapter

    ctx.build_background_adapter = _build  # type: ignore[method-assign]

    async def run() -> dict:
        return await ctx.maintenance.run_knowledge_now()

    result = asyncio.run(run())

    assert result["reason"] == "completed", result
    assert result["ok"] is True
    assert str(result["batch_id"] or "").startswith("mb_")
    assert result["status"] in ("completed", "partial")
    assert adapter.calls == 1, "手动整理必须真的执行一轮，而不是只回一句已启动"

    batches = _batch_rows(ctx)
    assert len(batches) == 1
    assert batches[0]["trigger_reason"] == "manual"
    assert batches[0]["status"] == "completed"
    assert batches[0]["finished_at"], "批次必须有结束时间（真实执行完成）"

    state = ctx.knowledge_maintenance.pending_state()
    assert state["pending_change_count"] == 0
    assert state["last_processed_seq"] == 5
    ctx.conn.close()


def test_manual_run_merges_with_running_batch_instead_of_starting_second(tmp_path):
    """连点 / 双击：第二次合并到在跑的那一批，不产生第二个批次。"""
    ctx = _app(tmp_path, "merge")
    _seed_changes(ctx, 3)

    gate = asyncio.Event()
    started = asyncio.Event()
    created: list[str] = []

    class _SlowRunner:
        async def run_batch(self, snapshot: MaintenanceSnapshot) -> MaintenanceRunOutcome:
            batch_id = store.create_batch(
                ctx.conn,
                trigger_reason=str(getattr(snapshot.trigger, "value", snapshot.trigger)),
                snapshot={"batch_seq": snapshot.batch_seq},
                model="fake-slow",
            )
            ctx.conn.commit()
            created.append(batch_id)
            started.set()
            await gate.wait()
            store.finish_batch(ctx.conn, batch_id, status="completed")
            ctx.conn.commit()
            return MaintenanceRunOutcome(
                ok=True,
                status="completed",
                batch_id=batch_id,
                processed_change_seq=snapshot.change_seq_max,
            )

    ctx.knowledge_maintenance.runner = _SlowRunner()  # type: ignore[assignment]

    async def run() -> tuple[dict, dict, list[dict]]:
        first_task = asyncio.create_task(ctx.maintenance.run_knowledge_now())
        await asyncio.wait_for(started.wait(), timeout=5)
        second = await ctx.maintenance.run_knowledge_now()
        gate.set()
        first = await asyncio.wait_for(first_task, timeout=5)
        return first, second, _batch_rows(ctx)

    first, second, batches = asyncio.run(run())

    assert second["reason"] == "already_running", second
    assert second["started"] is False
    assert first["reason"] == "completed", first
    assert len(batches) == 1, f"连点不得起第二个批次：{batches}"
    assert created and len(created) == 1
    ctx.conn.close()


def test_manual_run_reports_already_running_batch_from_db(tmp_path):
    """定时循环正在跑（库里 running=1）：手动请求如实说「已有一批在运行」。"""
    ctx = _app(tmp_path, "inflight")
    _seed_changes(ctx, 2)
    ctx.knowledge_maintenance._ensure_state_row(ctx.conn)  # noqa: SLF001 - 测试夹具
    ctx.conn.execute(
        "UPDATE knowledge_maintenance_state SET running = 1, run_started_at = ? WHERE id = 1",
        ("2026-12-13T00:00:00+00:00",),
    )
    ctx.conn.commit()

    async def run() -> dict:
        return await ctx.maintenance.run_knowledge_now()

    result = asyncio.run(run())
    assert result["reason"] == "already_running", result
    assert result["ok"] is True and result["started"] is False
    assert _batch_rows(ctx) == []
    ctx.conn.close()


def test_manual_run_failure_keeps_retryable_position(tmp_path):
    """模型不可用：批次记为失败，处理位置保留 ⇒ 待处理变化还在，可以重试。"""
    ctx = _app(tmp_path, "failed")
    _seed_changes(ctx, 4)

    async def _no_adapter(_usage: str):
        return None  # 没有可用模型：runner 如实失败

    ctx.build_background_adapter = _no_adapter  # type: ignore[method-assign]

    async def run() -> dict:
        return await ctx.maintenance.run_knowledge_now()

    result = asyncio.run(run())

    assert result["reason"] == "failed", result
    assert result["ok"] is False
    assert "没有可用模型适配器" in str(result["error"] or "")
    assert str(result["batch_id"] or "").startswith("mb_"), "失败也要留下可核对的批次记录"
    batches = _batch_rows(ctx)
    assert len(batches) == 1 and batches[0]["status"] == "failed"
    # 位置不动：4 项变化还在待处理里，下一轮会重做
    state = ctx.knowledge_maintenance.pending_state()
    assert state["pending_change_count"] == 4
    assert state["last_processed_seq"] == 0
    ctx.conn.close()


def test_manual_route_reports_knowledge_result(tmp_path):
    """POST /api/maintenance/run 把知识整理的真实结论带给界面（不再只有 started）。"""
    from fastapi.testclient import TestClient

    from agent.api.server import create_app

    conn = connect(tmp_path / "route.db")
    apply_migrations(conn)
    app = create_app(Settings(data_dir=tmp_path / "route"), conn, close_db_on_shutdown=True)
    with TestClient(app) as client:
        ctx = app.state.ctx
        ctx.credentials._kr = MemoryKeyring()
        response = client.post("/api/maintenance/run")
        assert response.status_code == 200, response.text
        body = response.json()
        assert body.get("accepted") is not False
        assert body.get("reason") != "shutting_down"
        knowledge = body.get("knowledge") or {}
        assert knowledge.get("reason") == "no_pending", body
        assert knowledge.get("pending_change_count") == 0
