"""support.async_wait 的纯单元测试（不依赖业务服务或数据库）。"""

from __future__ import annotations

import asyncio
import time

import pytest

from support.async_wait import wait_until


async def test_wait_until_checks_immediately_and_returns_value():
    calls = 0

    def condition():
        nonlocal calls
        calls += 1
        return "ready"

    result = await wait_until(condition, timeout=0, description="立即成功也要检查一次")
    assert result == "ready"
    assert calls == 1


async def test_wait_until_supports_async_condition():
    calls = 0

    async def condition():
        nonlocal calls
        calls += 1
        return calls >= 2

    result = await wait_until(
        condition, timeout=1.0, description="异步条件", interval=0.001
    )
    assert result is True
    assert calls == 2


async def test_wait_until_timeout_reports_description_and_state():
    calls = 0

    def condition():
        nonlocal calls
        calls += 1
        return False

    started = time.monotonic()
    with pytest.raises(TimeoutError) as excinfo:
        await wait_until(
            condition,
            timeout=0.05,
            description="任务没有进入终态",
            interval=0.01,
            state=lambda: {"phase": "pending"},
        )
    elapsed = time.monotonic() - started
    message = str(excinfo.value)
    assert "任务没有进入终态" in message
    assert "pending" in message
    assert elapsed >= 0.03
    # 低频有限轮询，而不是忙等
    assert 1 <= calls <= 10


async def test_wait_until_does_not_swallow_condition_errors():
    def condition():
        raise ValueError("状态查询坏了")

    with pytest.raises(ValueError, match="状态查询坏了"):
        await wait_until(condition, timeout=1.0, description="异常传播")


async def test_wait_until_propagates_cancellation():
    entered = asyncio.Event()

    async def condition():
        entered.set()
        return False

    task = asyncio.create_task(
        wait_until(condition, timeout=10.0, description="可取消等待", interval=0.5)
    )
    await entered.wait()
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
