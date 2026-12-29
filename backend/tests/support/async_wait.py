"""轻量异步等待工具（仅测试进程使用，不进入生产代码）。"""

from __future__ import annotations

import asyncio
import inspect
import time
from collections.abc import Callable
from typing import Any


async def wait_until(
    condition: Callable[[], Any],
    *,
    timeout: float,
    description: str,
    interval: float = 0.02,
    state: Callable[[], Any] | None = None,
) -> Any:
    """等待可观测条件成立；首次立即检查，超时抛出带描述与最后状态的 TimeoutError。

    * 条件可同步返回真假值，也可返回 awaitable（协程可用 async def 定义）；
    * 截止时间用 time.monotonic() 计算，不与系统时钟调整耦合；
    * 失败检查之间按 interval 低频休眠（无忙等），且不重试业务操作；
    * 不吞掉 CancelledError 或条件本身抛出的非预期异常；
    * ``state`` 仅在超时构造错误信息时调用，用于给出可观测状态。
    """
    if timeout < 0:
        raise ValueError("timeout 必须 >= 0")
    if interval <= 0:
        raise ValueError("interval 必须 > 0")
    deadline = time.monotonic() + timeout
    last: Any = None
    while True:
        value = condition()
        if inspect.isawaitable(value):
            value = await value
        if value:
            return value
        last = value
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            observed = state() if state is not None else last
            raise TimeoutError(
                f"等待超时（{timeout}s）：{description}；最后可观测状态：{observed!r}"
            )
        await asyncio.sleep(min(interval, remaining))
