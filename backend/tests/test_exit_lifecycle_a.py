"""A 组定向：退出生命周期、任务退出策略与关停预算（QIO 退出性能专项）。

覆盖：

* `shutdown_policy="cancel"`：关闭开始即取消，不等满 drain 的 10s；
* 默认 `drain`：仍然保守等待自然收尾，再取消；
* 底层执行单元探针未确认：句柄结束也不算 clean，且不再空耗 cancel/final 窗口；
* shutdown 一开始就拒绝新任务、重复 shutdown 幂等；
* 统一单调时钟预算：某阶段超时不会让后续阶段重新计时、串行累加；
* `AppContext.aclose()` 独立收尾并行、顺序依赖与 close_decision 保持；
* 维护内部（在跑的一轮 + 审批等待 + 循环）并行停止且未确认仍不 clean；
* lifespan 与退出路由复用同一份关闭任务、路由超时仍如实报告；
* 关停时 SSE 事件流被主动结束（不靠 uvicorn 等长连接超时）。
"""

from __future__ import annotations

import asyncio
import time

import pytest

from agent.api.bus import EventBus
from agent.api.lifecycle_routes import ShutdownCoordinator
from agent.config import Settings
from agent.credentials.store import MemoryKeyring
from agent.services.app import AppContext
from agent.services.background import (
    BackgroundClosed,
    BackgroundTasks,
    PHASE_CANCEL,
    PHASE_CANCEL_GRACE,
    PHASE_FINAL_GRACE,
    PHASE_REJECT_NEW,
    PHASE_VERIFY,
    PHASE_WAIT,
    SHUTDOWN_POLICY_CANCEL,
    SHUTDOWN_POLICY_DRAIN,
)
from agent.services.lifecycle import CloseReport, close_decision
from agent.storage.db import connect
from agent.storage.migrate import apply_migrations


def _ctx(tmp_path, name: str = "a") -> tuple[AppContext, object]:
    conn = connect(tmp_path / f"{name}.db")
    apply_migrations(conn)
    ctx = AppContext(Settings(data_dir=tmp_path / name), conn, EventBus())
    ctx.credentials._kr = MemoryKeyring()
    return ctx, conn


# ---------------------------------------------------------------------------
# 1. 退出策略：cancel 立即取消；drain 保守等待
# ---------------------------------------------------------------------------


async def test_cancel_policy_cancels_immediately_not_after_drain_timeout() -> None:
    registry = BackgroundTasks()
    started = asyncio.Event()
    gate = asyncio.Event()

    async def long_running() -> None:
        started.set()
        await gate.wait()

    handle = registry.register(
        "derived:cancel", long_running, shutdown_policy=SHUTDOWN_POLICY_CANCEL
    )
    assert handle.shutdown_policy == SHUTDOWN_POLICY_CANCEL
    await started.wait()

    t0 = time.perf_counter()
    report = await registry.shutdown()  # 默认预算 10 + 2 + 2；cancel 策略不得先等 10s
    elapsed = time.perf_counter() - t0

    assert report.clean, report.as_dict()
    assert report.cancelled == 1 and report.waited == 0, report.as_dict()
    assert handle.task.cancelled() and handle.settled
    assert elapsed < 1.0, f"cancel 策略应立即取消，不应等满 drain 窗口：{elapsed:.3f}s"
    assert PHASE_WAIT not in report.phases, report.phases
    assert PHASE_REJECT_NEW in report.phases and PHASE_CANCEL in report.phases
    assert report.phases[-1] == PHASE_VERIFY


async def test_drain_policy_waits_conservatively_then_cancels() -> None:
    registry = BackgroundTasks()
    natural_started = asyncio.Event()
    stubborn_started = asyncio.Event()
    gate = asyncio.Event()
    finished: list[str] = []

    async def natural() -> None:
        natural_started.set()
        await asyncio.sleep(0.12)
        finished.append("natural")

    async def stubborn() -> None:
        stubborn_started.set()
        await gate.wait()
        finished.append("stubborn")

    natural_handle = registry.register("natural", natural)
    stubborn_handle = registry.register("stubborn", stubborn)
    assert natural_handle.shutdown_policy == SHUTDOWN_POLICY_DRAIN
    await natural_started.wait()
    await stubborn_started.wait()

    t0 = time.perf_counter()
    report = await registry.shutdown(timeout=0.25, cancel_timeout=0.5, final_timeout=0.1)
    elapsed = time.perf_counter() - t0

    assert report.clean, report.as_dict()
    assert report.waited == 1, report.as_dict()
    assert report.cancelled == 1, report.as_dict()
    assert finished == ["natural"], "自然结束的那条不被取消；取消的那条没有完成工作"
    assert natural_handle.task.done() and not natural_handle.task.cancelled()
    assert stubborn_handle.task.cancelled()
    assert elapsed >= 0.2, f"drain 必须先等约 0.25s 再取消：{elapsed:.3f}s"
    assert PHASE_WAIT in report.phases and PHASE_CANCEL in report.phases
    assert PHASE_CANCEL_GRACE in report.phases and PHASE_FINAL_GRACE not in report.phases


async def test_register_rejects_unknown_shutdown_policy() -> None:
    registry = BackgroundTasks()

    async def work() -> None:  # pragma: no cover - 不应被调度
        return None

    with pytest.raises(ValueError):
        registry.register("bad", lambda: work(), shutdown_policy="aggressive")


# ---------------------------------------------------------------------------
# 2. 探针未确认：非 clean，但不再空耗 timeout/cancel/final
# ---------------------------------------------------------------------------


async def test_cancel_policy_probe_confirms_within_grace_is_still_clean() -> None:
    """取消后底层执行单元（线程/子进程）50ms 才确认结束：确认窗口内等到就仍算 clean。"""
    registry = BackgroundTasks()
    unit_done = asyncio.Event()
    started = asyncio.Event()

    async def hands_off() -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            async def confirm_later() -> None:
                await asyncio.sleep(0.05)
                unit_done.set()

            asyncio.create_task(confirm_later())
            raise

    handle = registry.register(
        "hands_off", hands_off, unit_finished=unit_done, shutdown_policy="cancel"
    )
    await started.wait()

    t0 = time.perf_counter()
    report = await registry.shutdown(cancel_timeout=0.5, final_timeout=0.5)
    elapsed = time.perf_counter() - t0

    assert report.clean, report.as_dict()
    assert report.cancelled == 1 and report.waited == 0
    assert handle.settled and handle.task.cancelled()
    assert PHASE_WAIT not in report.phases, report.phases
    assert PHASE_CANCEL in report.phases and PHASE_CANCEL_GRACE in report.phases
    assert 0.04 <= elapsed < 1.0, f"必须等待探针确认，但不能等满旧 10s+：{elapsed:.3f}s"


async def test_cancel_policy_with_unconfirmed_unit_probe_is_not_clean_but_bounded() -> None:
    registry = BackgroundTasks()
    unit_done = asyncio.Event()

    async def hands_off() -> None:
        return None

    handle = registry.register(
        "hands_off", hands_off, unit_finished=unit_done, shutdown_policy="cancel"
    )
    await asyncio.sleep(0)
    assert handle.done and not handle.settled

    t0 = time.perf_counter()
    report = await registry.shutdown(cancel_timeout=0.05, final_timeout=0.05)
    elapsed = time.perf_counter() - t0

    assert report.clean is False, report.as_dict()
    assert report.unfinished == [] and report.still_running == ["hands_off"]
    assert report.cancelled == 0, "句柄早已结束，没有取消可投递"
    assert elapsed < 0.5, f"探针未确认只应走短确认窗口：{elapsed:.3f}s"
    assert PHASE_WAIT not in report.phases and PHASE_FINAL_GRACE in report.phases, report.phases
    assert registry.unsettled() == ["hands_off"], "幽灵必须留在账上"

    # 重复 shutdown 不能把它洗干净，也不能重复计数。
    again = await registry.shutdown(cancel_timeout=0.05, final_timeout=0.05)
    assert again.clean is False and again.still_running == ["hands_off"]
    assert again.cancelled == 0 and again.waited == 0

    unit_done.set()
    final = await registry.shutdown()
    assert final.clean and final.still_running == [], final.as_dict()
    assert registry.unsettled() == []


async def test_default_budget_probe_never_confirms_is_bounded_far_below_old_14s() -> None:
    """探针一直不确认：给 cancel/final 短确认窗口（默认 2+2）后如实 still_running，远小于旧 14s。"""
    registry = BackgroundTasks()
    unit_done = asyncio.Event()

    async def hands_off() -> None:
        return None

    handle = registry.register(
        "never_confirms", hands_off, unit_finished=unit_done, shutdown_policy="cancel"
    )
    await asyncio.sleep(0)
    assert handle.done and not handle.settled

    t0 = time.perf_counter()
    report = await registry.shutdown()  # 默认 10 + 2 + 2
    elapsed = time.perf_counter() - t0

    assert report.clean is False, report.as_dict()
    assert report.still_running == ["never_confirms"]
    assert PHASE_WAIT not in report.phases, "已结束句柄不得空耗 drain 10s"
    # 确认窗口（cancel_timeout + final_timeout = 4s）要走完；总耗时远小于旧 14s。
    assert 2.5 <= elapsed < 8.0, f"应有界地等待短确认窗口，而不是 14s 或瞬间放弃：{elapsed:.3f}s"
    print(f"[a-probe-window] probe-never-confirms shutdown: {elapsed:.3f}s")


async def test_drain_ghost_skips_drain_wait_but_keeps_short_confirmation_window() -> None:
    registry = BackgroundTasks()
    unit_done = asyncio.Event()

    async def hands_off() -> None:
        return None

    handle = registry.register("drain_ghost", hands_off, unit_finished=unit_done)
    await asyncio.sleep(0)
    assert handle.done and not handle.settled

    t0 = time.perf_counter()
    report = await registry.shutdown(cancel_timeout=0.05, final_timeout=0.05)
    elapsed = time.perf_counter() - t0

    assert report.clean is False, report.as_dict()
    assert report.still_running == ["drain_ghost"]
    assert report.unfinished == []
    assert elapsed < 0.5, f"幽灵跳过 drain 等待，只走短确认窗口：{elapsed:.3f}s"
    assert PHASE_WAIT not in report.phases, report.phases
    assert PHASE_CANCEL in report.phases and PHASE_CANCEL_GRACE in report.phases
    assert PHASE_FINAL_GRACE in report.phases, "探针一直未确认应走完 cancel/final 确认窗口"
    assert registry.still_running() == ["drain_ghost"]


# ---------------------------------------------------------------------------
# 3. 关闭开始拒绝新任务 / 幂等 / 单调预算
# ---------------------------------------------------------------------------


async def test_shutdown_rejects_new_work_from_the_moment_it_starts() -> None:
    registry = BackgroundTasks()
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow() -> None:
        started.set()
        await release.wait()

    registry.register("slow", slow)
    await started.wait()
    shutdown_task = asyncio.create_task(
        registry.shutdown(timeout=5.0, cancel_timeout=0.5, final_timeout=0.1)
    )
    await asyncio.sleep(0)  # 让 shutdown 跑到第一个 await
    assert registry.closed is True, "shutdown 一开始就必须关闸"
    with pytest.raises(BackgroundClosed):
        registry.register("late", lambda: slow())

    release.set()
    report = await asyncio.wait_for(shutdown_task, timeout=2.0)
    assert report.clean and report.waited == 1, report.as_dict()


async def test_repeated_shutdown_is_idempotent_for_cancel_policy() -> None:
    registry = BackgroundTasks()
    started = asyncio.Event()
    gate = asyncio.Event()

    async def long_running() -> None:
        started.set()
        await gate.wait()

    registry.register("cancel_me", long_running, shutdown_policy="cancel")
    await started.wait()

    first = await registry.shutdown(timeout=0.5, cancel_timeout=0.5, final_timeout=0.1)
    second = await registry.shutdown(timeout=0.5, cancel_timeout=0.5, final_timeout=0.1)

    assert first.clean and second.clean
    assert first.cancelled == 1 and first.waited == 0
    assert second.cancelled == 0 and second.waited == 0, "重复调用不得再次等待/取消"


async def test_shutdown_uses_remote_remaining_budget_not_per_phase_restart() -> None:
    """等待阶段被事件循环阻塞拖过整体 deadline 后，取消/final 不得重新计满。"""
    registry = BackgroundTasks()
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = asyncio.Event()

    async def stubborn() -> None:
        started.set()
        while not release.is_set():
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                continue  # 吞掉取消：若不共享 deadline，会再各等满 cancel/final

    handle = registry.register("stubborn", stubborn)
    await started.wait()

    # 在 wait 阶段把事件循环按住一小段：wait deadline 被拖过，但总 deadline 已到。
    def _block_loop() -> None:
        time.sleep(0.3)

    loop.call_later(0.01, _block_loop)
    t0 = loop.time()
    report = await registry.shutdown(timeout=0.05, cancel_timeout=0.05, final_timeout=0.05)
    elapsed = loop.time() - t0

    assert report.clean is False and report.unfinished == ["stubborn"]
    # 总预算 0.15s；若每阶段重新计时，会在 0.3s 阻塞后再叠 0.1s（约 0.4s+）。
    assert elapsed < 0.37, f"后续阶段必须用剩余预算：{elapsed:.3f}s"

    # 收尾：放行并再投一次取消，别把吞取消的测试协程留到循环关闭。
    release.set()
    handle.task.cancel()
    try:
        await asyncio.wait_for(handle.task, timeout=1.0)
    except (asyncio.CancelledError, asyncio.TimeoutError):
        pass


# ---------------------------------------------------------------------------
# 4. AppContext.aclose：并行、顺序与 clean 判定
# ---------------------------------------------------------------------------


async def test_aclose_runs_background_and_maintenance_concurrently(tmp_path) -> None:
    ctx, conn = _ctx(tmp_path, "concurrent")
    order: list[str] = []
    bg_started = asyncio.Event()

    async def background_work() -> None:
        bg_started.set()
        await asyncio.sleep(0.2)

    ctx.background.register("bg_natural", background_work)

    background_original = ctx.background.shutdown

    async def background_shutdown(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        order.append("background.shutdown")
        return await background_original(*args, **kwargs)

    ctx.background.shutdown = background_shutdown  # type: ignore[method-assign]

    maintenance_original = ctx.maintenance.stop

    async def maintenance_stop():  # noqa: ANN202
        order.append("maintenance.stop")
        await asyncio.sleep(0.2)
        return await maintenance_original()

    ctx.maintenance.stop = maintenance_stop  # type: ignore[method-assign]

    turns_original = ctx.turns.shutdown

    async def turns_shutdown() -> None:
        order.append("turns.shutdown")
        await turns_original()

    ctx.turns.shutdown = turns_shutdown  # type: ignore[method-assign]

    await bg_started.wait()
    t0 = time.perf_counter()
    report = await ctx.aclose()
    elapsed = time.perf_counter() - t0

    assert report.clean, report.to_dict()
    assert order[0] == "background.shutdown", f"后台仍须最先停：{order}"
    assert order.index("background.shutdown") < order.index("turns.shutdown")
    assert order.index("maintenance.stop") < order.index("turns.shutdown")
    # 背景 0.2s 与维护 0.2s 并行 ⇒ 约 0.2s；串行会是 0.4s+。
    assert elapsed < 0.35, f"独立收尾应并行，不得串行累加：{elapsed:.3f}s（{order}）"
    row = conn.execute(
        "SELECT exited_at FROM instances WHERE instance_id = ?", (ctx.instance_id,)
    ).fetchone()
    assert row is not None and row["exited_at"], "clean 仍必须写干净退出标记"
    conn.close()


async def test_aclose_unclean_keeps_adapters_and_clean_decision(tmp_path) -> None:
    ctx, conn = _ctx(tmp_path, "unclean")
    release = asyncio.Event()

    async def stubborn() -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            pass
        await release.wait()

    handle = ctx.background.register("stubborn_a", stubborn)
    original = ctx.background.shutdown

    async def fast(*_args, **_kwargs):  # noqa: ANN002, ANN003, ANN202
        return await original(0.05, cancel_timeout=0.05, final_timeout=0.05)

    ctx.background.shutdown = fast  # type: ignore[method-assign]

    class _Adapter:
        closed = False

        async def close(self) -> None:
            self.closed = True

    adapter = _Adapter()
    ctx._adapter_cache[("key_a", 1, "https://api.example.com/v1", "gpt-x")] = adapter

    report = await ctx.aclose()

    assert report.clean is False, report.to_dict()
    assert "stubborn_a" in report.unfinished
    decision = close_decision(report)
    assert (decision.record_clean_exit, decision.release_adapters, decision.close_database) == (
        False,
        False,
        False,
    )
    assert adapter.closed is False, "不 clean 不得释放 adapter"
    row = conn.execute(
        "SELECT exited_at FROM instances WHERE instance_id = ?", (ctx.instance_id,)
    ).fetchone()
    assert row is not None and row["exited_at"] is None, "不 clean 不得写干净退出标记"

    release.set()
    await asyncio.sleep(0.05)
    assert handle.task.done() is True
    conn.close()


# ---------------------------------------------------------------------------
# 5. 维护内部：并行停止、未确认不 clean、关闭开始拒绝新维护
# ---------------------------------------------------------------------------


async def test_maintenance_stop_runs_registries_concurrently_and_stays_unclean(tmp_path) -> None:
    ctx, conn = _ctx(tmp_path, "maint")
    runs = ctx.maintenance._runs
    approvals = ctx.maintenance._approvals
    original_runs = runs.shutdown
    original_approvals = approvals.shutdown

    async def fast_runs(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        return await original_runs(0.05, cancel_timeout=0.05, final_timeout=0.4)

    async def fast_approvals(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        return await original_approvals(0.05, cancel_timeout=0.05, final_timeout=0.4)

    runs.shutdown = fast_runs  # type: ignore[method-assign]
    approvals.shutdown = fast_approvals  # type: ignore[method-assign]

    gate = asyncio.Event()
    run_started = asyncio.Event()
    approval_started = asyncio.Event()

    async def run_once() -> dict:
        run_started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            pass
        await gate.wait()
        return {"ok": True}

    async def approval_wait() -> None:
        approval_started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            pass
        await gate.wait()

    ctx.maintenance.run_once = run_once  # type: ignore[method-assign]
    assert (await ctx.maintenance.run_manual())["started"] is True
    await run_started.wait()
    ctx.maintenance.register_approval_wait("high_impact_knowledge", approval_wait)
    await approval_started.wait()

    t0 = time.perf_counter()
    report = await ctx.maintenance.stop()
    elapsed = time.perf_counter() - t0

    assert report["clean"] is False and report["unfinished"] is True
    assert any("maintenance:run" in name for name in report["pending"]), report
    assert any("high_impact_knowledge" in name for name in report["pending"]), report
    # 两个内部注册表各 0.4s final：并行约 0.5s；串行约 0.9s。
    assert elapsed < 0.8, f"维护内部等待不得串行累加：{elapsed:.3f}s"

    refused = await ctx.maintenance.run_manual()
    assert refused["reason"] == "shutting_down"

    gate.set()
    for _ in range(100):
        if not ctx.maintenance.is_busy():
            break
        await asyncio.sleep(0.01)
    assert ctx.maintenance.is_busy() is False, "放行后执行单元必须真的结束"
    conn.close()


# ---------------------------------------------------------------------------
# 6. lifespan 复用 / 路由超时诚实 / SSE 主动结束
# ---------------------------------------------------------------------------


async def test_lifespan_and_route_share_one_close_task() -> None:
    gate = asyncio.Event()
    release = asyncio.Event()

    class _Ctx:
        def __init__(self) -> None:
            self.conn = None
            self.approvals = None
            self.closed = 0

        async def aclose(self) -> CloseReport:
            self.closed += 1
            gate.set()
            await release.wait()
            return CloseReport(clean=True, phases=("background_stopped",), detail="fake clean")

    ctx = _Ctx()
    coordinator = ShutdownCoordinator(grace_seconds=1.0)
    route = asyncio.create_task(coordinator.request_shutdown(ctx))
    await gate.wait()
    lifespan = asyncio.create_task(coordinator.aclose_for_lifespan(ctx))
    await asyncio.sleep(0)
    assert ctx.closed == 1, "路由与 lifespan 必须复用同一份 aclose 任务"
    release.set()
    out = await asyncio.wait_for(route, timeout=2.0)
    report = await asyncio.wait_for(lifespan, timeout=2.0)

    assert report.clean is True
    assert out["timeout"] is False and out["done"] is True
    assert ctx.closed == 1
    assert coordinator.snapshot()["done"] is True


async def test_route_timeout_is_honest_and_does_not_cancel_close() -> None:
    gate = asyncio.Event()

    class _SlowCtx:
        def __init__(self) -> None:
            self.conn = None
            self.approvals = None
            self.closed = 0

        async def aclose(self) -> CloseReport:
            self.closed += 1
            await gate.wait()
            return CloseReport(clean=True, detail="late clean")

    ctx = _SlowCtx()
    coordinator = ShutdownCoordinator(grace_seconds=0.05)
    out = await coordinator.request_shutdown(ctx)

    assert out["done"] is False and out["timeout"] is True
    assert out["report"]["clean"] is False
    assert coordinator.is_shutting_down() is True

    gate.set()
    report = await coordinator.aclose_for_lifespan(ctx)
    assert report.clean is True and ctx.closed == 1, "超时不得取消收尾任务，也不得重复收尾"


async def test_sse_stream_is_ended_by_shutdown_signal() -> None:
    from agent.api.events import EventType, make_event
    from agent.api.server import _stream_events_until_shutdown

    bus = EventBus()
    coordinator = ShutdownCoordinator(grace_seconds=1.0)
    stream = _stream_events_until_shutdown(bus, coordinator, None, None)
    try:
        first_task = asyncio.create_task(stream.__anext__())
        # 等 bus.stream 真的建立订阅（新连接不重放历史；内部订阅在首次取事件时建立）。
        for _ in range(100):
            if bus._subscribers:
                break
            await asyncio.sleep(0.01)
        assert bus._subscribers, "bus.stream 必须先建立订阅"
        await bus.publish(make_event(EventType.WARNING, {"message": "before-shutdown"}))
        first = await asyncio.wait_for(first_task, timeout=1.0)
        assert "before-shutdown" in first

        pending = asyncio.create_task(stream.__anext__())
        await asyncio.sleep(0.05)
        assert pending.done() is False, "没有事件时应保持订阅（不能破坏正常 SSE）"

        coordinator.mark_requested()
        with pytest.raises(StopAsyncIteration):
            await asyncio.wait_for(pending, timeout=1.0)
    finally:
        await stream.aclose()


async def test_sse_stream_opened_during_shutdown_ends_immediately() -> None:
    from agent.api.server import _stream_events_until_shutdown

    bus = EventBus()
    coordinator = ShutdownCoordinator(grace_seconds=1.0)
    coordinator.mark_requested()
    stream = _stream_events_until_shutdown(bus, coordinator, None, None)
    with pytest.raises(StopAsyncIteration):
        await asyncio.wait_for(stream.__anext__(), timeout=1.0)
    await stream.aclose()


def test_idle_exit_with_live_sse_connection_is_fast(tmp_path) -> None:
    """真实 uvicorn + 真实 SSE 连接：空闲退出必须主动结束流，不能靠 3s 超时。"""
    import http.client
    import json
    import socket
    import threading
    import urllib.request

    import uvicorn

    from agent.api.server import create_app
    from agent.credentials.store import MemoryKeyring
    from agent.storage.db import connect
    from agent.storage.migrate import apply_migrations

    conn = connect(tmp_path / "sse-exit.db")
    apply_migrations(conn)
    app = create_app(
        Settings(data_dir=tmp_path / "sse-exit"), conn, close_db_on_shutdown=True
    )
    app.state.ctx.credentials._kr = MemoryKeyring()

    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    base = f"http://127.0.0.1:{port}"

    # 与 agent/main.py 的真实入口一致：timeout_graceful_shutdown=3，退出钩子置 should_exit。
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host="127.0.0.1",
            port=port,
            log_level="error",
            timeout_graceful_shutdown=3,
        )
    )
    app.state.shutdown_coordinator.set_exit_hook(
        lambda: setattr(server, "should_exit", True)
    )
    loop = asyncio.new_event_loop()

    def _serve() -> None:
        asyncio.set_event_loop(loop)
        loop.run_until_complete(server.serve())

    thread = threading.Thread(target=_serve, daemon=True, name="qio-sse-exit-smoke")
    thread.start()
    sse_response = None
    sse_client = None
    try:
        deadline = time.time() + 15.0
        while not server.started and time.time() < deadline:
            time.sleep(0.02)
        assert server.started, "uvicorn 没起来"

        # 用保持 keep-alive 的 HTTP/1.1 客户端（不带 Connection: close），
        # 模拟真实 EventSource / 残留连接：服务端必须主动结束流并断开连接。
        sse_client = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        sse_client.request("GET", "/api/events")
        sse_response = sse_client.getresponse()
        assert sse_response.status == 200
        assert "text/event-stream" in sse_response.headers.get("content-type", "")
        # 让 SSE 生成器真正建立订阅并挂住（保持连接打开，不主动断开）。
        time.sleep(0.15)
        assert app.state.ctx.bus._subscribers, "SSE 订阅必须真实挂在总线上"

        t0 = time.perf_counter()
        request = urllib.request.Request(
            f"{base}/api/lifecycle/shutdown",
            method="POST",
            data=b"{}",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=10) as response:
            body = json.loads(response.read().decode("utf-8"))
        assert body["done"] is True and body["timeout"] is False, body
        assert body["report"]["clean"] is True, body
        thread.join(timeout=8.0)
        elapsed = time.perf_counter() - t0

        assert not thread.is_alive(), "uvicorn 必须自行退出（SSE 长连接不能拖住它）"
        for _ in range(100):
            if not app.state.ctx.bus._subscribers:
                break
            time.sleep(0.01)
        assert not app.state.ctx.bus._subscribers, "关停后 SSE 订阅必须被释放"
        print(f"[a-sse-exit] idle exit with live keep-alive SSE: {elapsed:.3f}s")
        assert elapsed < 1.0, (
            f"保持 1 条 SSE 连接时空闲退出应 ≤1s（旧行为≈3.8s），实际 {elapsed:.3f}s"
        )
    finally:
        if sse_response is not None:
            try:
                sse_response.close()
            except Exception:  # noqa: BLE001
                pass
        if sse_client is not None:
            try:
                sse_client.close()
            except Exception:  # noqa: BLE001
                pass
        server.should_exit = True
        thread.join(timeout=5.0)
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass


# ---------------------------------------------------------------------------
# 7. 跨壳一致性：ui.close_behavior 数据目录侧信道（原子写 / 非法值 / 缓存更新）
# ---------------------------------------------------------------------------


def test_put_close_behavior_writes_atomic_side_channel_and_updates_cache(
    settings, db_conn, monkeypatch
) -> None:
    import os as os_module
    from pathlib import Path

    from fastapi.testclient import TestClient

    import agent.api.server as server_module
    from agent.api.server import create_app

    app = create_app(settings, db_conn)
    app.state.ctx.credentials._kr = MemoryKeyring()
    side = Path(settings.data_dir) / server_module.UI_CLOSE_BEHAVIOR_FILE

    with TestClient(app) as client:
        # 非法值：400 且绝不写侧信道（已有合法文件时也不得被覆盖）。
        bad = client.put("/api/settings/ui", json={"close_behavior": "explode"})
        assert bad.status_code == 400
        assert not side.exists(), "非法值不得写入侧信道文件"

        first = client.put("/api/settings/ui", json={"close_behavior": "tray"})
        assert first.status_code == 200 and first.json()["close_behavior"] == "tray"
        assert side.read_text(encoding="utf-8") == "tray"
        bad_again = client.put("/api/settings/ui", json={"close_behavior": "bogus"})
        assert bad_again.status_code == 400
        assert side.read_text(encoding="utf-8") == "tray", "非法值不得覆盖已有合法值"

        # 原子写：先写同目录 tmp，再 os.replace 到目标文件；缓存（GET/文件）立即更新。
        calls: list[tuple[str, str]] = []
        real_replace = os_module.replace

        def _spy_replace(src, dst):  # noqa: ANN001, ANN202
            calls.append((str(src), str(dst)))
            return real_replace(src, dst)

        with monkeypatch.context() as m:
            m.setattr(server_module.os, "replace", _spy_replace)
            second = client.put("/api/settings/ui", json={"close_behavior": "quit"})
        assert second.status_code == 200 and second.json()["close_behavior"] == "quit"
        assert len(calls) == 1, calls
        src, dst = calls[0]
        assert Path(dst) == side and Path(src).parent == side.parent
        assert Path(src).name != side.name and Path(src).name.endswith(".tmp")
        assert side.read_text(encoding="utf-8") == "quit"
        assert client.get("/api/settings/ui").json()["close_behavior"] == "quit"
        assert list(side.parent.glob("ui-close-behavior.*.tmp")) == [], "不得留下临时文件"


def test_close_behavior_side_channel_failure_keeps_setting_saved(
    settings, db_conn, monkeypatch, caplog
) -> None:
    import logging as _logging
    from pathlib import Path

    from fastapi.testclient import TestClient

    import agent.api.server as server_module
    from agent.api.server import create_app

    app = create_app(settings, db_conn)
    app.state.ctx.credentials._kr = MemoryKeyring()
    side = Path(settings.data_dir) / server_module.UI_CLOSE_BEHAVIOR_FILE
    marker = Path(settings.data_dir) / server_module.UI_CLOSE_BEHAVIOR_INVALID_FILE

    def _boom(src, dst):  # noqa: ANN001, ANN202
        raise OSError("simulated side-channel disk full")

    with TestClient(app) as client:
        with monkeypatch.context() as m:
            m.setattr(server_module.os, "replace", _boom)
            with caplog.at_level(_logging.WARNING):
                resp = client.put("/api/settings/ui", json={"close_behavior": "quit"})
        assert resp.status_code == 200, resp.text
        assert resp.json()["close_behavior"] == "quit"
        # 写失败且没有旧 sidecar：不得留下半截目标文件或 tmp，但必须留下失效标记
        # （旧文件缺失 → 通配 *），让壳侧不再信任任何旧缓存；DB 仍是权威。
        assert not side.exists(), "写失败不得留下半截目标文件"
        assert marker.exists(), "写失败必须写失效标记（问题 2）"
        assert list(side.parent.glob("ui-close-behavior.*.tmp")) == [], "失败时必须清掉临时文件"
        # 新语义：GET 按 DB 修复侧信道（返回新值、写回 sidecar、清理标记）；因此旧的
        # “GET 之后 sidecar 仍不存在”断言不再成立，改为分别验证失效前 / 修复后。
        assert client.get("/api/settings/ui").json()["close_behavior"] == "quit"
        assert side.read_text(encoding="utf-8") == "quit"
        assert not marker.exists()
        assert list(side.parent.glob("ui-close-behavior.*.tmp")) == []

    assert any("ui-close-behavior" in record.getMessage() for record in caplog.records), [
        record.getMessage() for record in caplog.records
    ]


def test_ui_close_behavior_writer_ignores_invalid_and_leaves_no_temp(tmp_path) -> None:
    import agent.api.server as server_module

    side = tmp_path / server_module.UI_CLOSE_BEHAVIOR_FILE
    assert server_module._write_ui_close_behavior(tmp_path, "tray") is True
    assert side.read_text(encoding="utf-8") == "tray"
    assert server_module._write_ui_close_behavior(tmp_path, "destroy") is False
    assert side.read_text(encoding="utf-8") == "tray"
    assert sorted(path.name for path in tmp_path.iterdir()) == ["ui-close-behavior"]
