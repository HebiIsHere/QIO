"""app_ctx / db_conn 收尾语义自测（测试基础设施）。

覆盖：
* app_ctx 夹具的 aclose 在测试自己的事件循环里执行（不是在新建 loop 里跨 loop 等旧 loop 的 Task）；
* 收尾只处理本上下文登记的后台任务，不取消无关任务；
* 同步用例仍可使用 async app_ctx 夹具（不把全部夹具机械改成 async）；
* aclose 抛错 / 关闭报告无法判定 → 真实 teardown error、保留 DB 连接并链上原始异常；
* 关闭报告未确认干净 → 保留连接且不误抛异常；
* 关闭连接前等待重活线程真正结束（线程仍在用连接时不 close）；
* 重活等待失败 → 保留连接并抛出真实收尾错误。
"""

from __future__ import annotations

import asyncio
import contextlib
import sqlite3
import threading

import pytest

import conftest
from agent.services.heavy import HeavyWork
from agent.services.lifecycle import CloseReport
from agent.storage.db import connect


class _FakeConnection:
    closed = False

    def close(self) -> None:
        self.closed = True


class _FakeContext:
    def __init__(self, report=None, error: BaseException | None = None) -> None:
        self.report = report
        self.error = error

    async def aclose(self):
        if self.error is not None:
            raise self.error
        return self.report


async def test_app_ctx_teardown_runs_on_owning_loop_and_keeps_unrelated_task(db_conn, tmp_path):
    """夹具收尾必须走测试自己的 loop；只收本上下文的后台任务，不碰无关任务。"""
    ctx = conftest._build_app_context(db_conn, tmp_path)
    loop = asyncio.get_running_loop()
    seen: dict[str, object] = {}
    real_aclose = ctx.aclose

    async def _spy():
        seen['loop'] = asyncio.get_running_loop()
        report = await real_aclose()
        seen['report'] = report
        return report

    ctx.aclose = _spy
    gate = asyncio.Event()
    handle = ctx.background.register('teardown_probe', gate.wait())
    gate.set()
    await asyncio.wait_for(asyncio.shield(handle.task), timeout=5.0)
    unrelated = asyncio.create_task(asyncio.sleep(60))
    try:
        assert await conftest._close_app_context_async(ctx, db_conn, surface_errors=True) is True
        assert seen['loop'] is loop
        report = seen['report']
        assert getattr(report, 'clean', False) is True, report
        assert handle.done and ctx.background.closed
        assert not unrelated.done(), 'app_ctx 收尾不得取消与本上下文无关的任务'
        assert not unrelated.cancelled()
    finally:
        unrelated.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await unrelated


def test_app_ctx_fixture_is_sync_test_compatible(app_ctx):
    """同步用例仍可直接使用 app_ctx（由 pytest-asyncio runner 驱动 async 夹具）。"""
    assert app_ctx.conn is not None
    assert app_ctx.bus is not None


async def test_aclose_failure_is_cleanup_error_and_keeps_connection(monkeypatch):
    kept: dict[int, object] = {}
    monkeypatch.setattr(conftest, '_KEEP_OPEN_DB_CONNS', kept)
    conn = _FakeConnection()
    original = RuntimeError('aclose exploded')
    ctx = _FakeContext(error=original)
    with pytest.raises(conftest.AppContextCleanupError) as info:
        await conftest._close_app_context_async(ctx, conn, surface_errors=True)
    assert info.value.__cause__ is original
    assert kept[id(conn)] is conn
    assert conn.closed is False


async def test_close_report_evaluation_failure_is_cleanup_error_and_keeps_connection(monkeypatch):
    kept: dict[int, object] = {}
    monkeypatch.setattr(conftest, '_KEEP_OPEN_DB_CONNS', kept)

    def _boom(report):  # noqa: ANN001
        raise RuntimeError('report boom')

    monkeypatch.setattr('agent.services.lifecycle.close_decision', _boom)
    conn = _FakeConnection()
    ctx = _FakeContext(report=CloseReport(clean=True))
    with pytest.raises(conftest.AppContextCleanupError) as info:
        await conftest._close_app_context_async(ctx, conn, surface_errors=True)
    assert isinstance(info.value.__cause__, RuntimeError)
    assert kept[id(conn)] is conn
    assert conn.closed is False


async def test_unconfirmed_close_keeps_connection_without_error(monkeypatch):
    """关闭报告未确认干净是「保留连接 + 告警」，不是收尾故障，不误抛异常。"""
    kept: dict[int, object] = {}
    monkeypatch.setattr(conftest, '_KEEP_OPEN_DB_CONNS', kept)
    conn = _FakeConnection()
    ctx = _FakeContext(
        report=CloseReport(clean=False, unfinished=('background',), detail='still running')
    )
    assert await conftest._close_app_context_async(ctx, conn, surface_errors=True) is False
    assert kept[id(conn)] is conn
    assert conn.closed is False


async def test_unexpected_close_failure_marks_db_kept_and_preserves_cause(
    db_conn, tmp_path, monkeypatch
):
    kept: dict[int, object] = {}
    monkeypatch.setattr(conftest, '_KEEP_OPEN_DB_CONNS', kept)
    ctx = conftest._build_app_context(db_conn, tmp_path)
    real_aclose = ctx.aclose

    async def _boom():
        raise RuntimeError('teardown boom')

    ctx.aclose = _boom
    try:
        with pytest.raises(conftest.AppContextCleanupError) as info:
            await conftest._close_app_context_async(ctx, db_conn, surface_errors=True)
        assert isinstance(info.value.__cause__, RuntimeError)
        assert kept[id(db_conn)] is db_conn
    finally:
        # 恢复真实收尾，避免把未解绑的模块状态留给后续用例。
        ctx.aclose = real_aclose
        await ctx.aclose()


def test_release_db_waits_for_heavy_thread_before_close(tmp_path, monkeypatch):
    """线程仍在用连接时不得 close：先等重活线程真正结束，再关闭连接。"""
    kept: dict[int, object] = {}
    monkeypatch.setattr(conftest, '_KEEP_OPEN_DB_CONNS', kept)
    conn = connect(tmp_path / 'heavy.db')
    heavy = HeavyWork()
    started = threading.Event()
    release = threading.Event()
    used = threading.Event()
    failures: list[str] = []

    def _work() -> None:
        started.set()
        if not release.wait(5.0):
            failures.append('release timeout')
            return
        try:
            conn.execute('SELECT 1').fetchone()
            used.set()
        except Exception as exc:  # noqa: BLE001
            failures.append(repr(exc))

    runner = threading.Thread(target=lambda: asyncio.run(heavy.run(_work)), daemon=True)
    runner.start()
    try:
        assert started.wait(5.0), '重活线程未启动'
        timer = threading.Timer(0.15, release.set)
        timer.start()
        try:
            assert conftest._release_db_connection(conn, surface_errors=True) is True
        finally:
            timer.cancel()
        runner.join(5.0)
        assert not failures, failures
        assert used.is_set(), '重活线程应在连接关闭前完成使用'
        assert not runner.is_alive()
        with pytest.raises(sqlite3.ProgrammingError):
            conn.execute('SELECT 1')
    finally:
        release.set()
        asyncio.run(heavy.shutdown())


def test_heavy_wait_failure_surfaces_and_keeps_connection(monkeypatch):
    kept: dict[int, object] = {}
    monkeypatch.setattr(conftest, '_KEEP_OPEN_DB_CONNS', kept)

    async def _boom(**kwargs):  # noqa: ANN003
        raise RuntimeError('heavy work still running')

    monkeypatch.setattr('agent.services.heavy.wait_for_heavy_work', _boom)
    conn = _FakeConnection()
    with pytest.raises(conftest.AppContextCleanupError) as info:
        conftest._release_db_connection(conn, surface_errors=True)
    assert isinstance(info.value.__cause__, RuntimeError)
    assert kept[id(conn)] is conn
    assert conn.closed is False