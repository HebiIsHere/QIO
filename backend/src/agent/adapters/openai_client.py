"""构建 OpenAI 兼容客户端的唯一入口。

为什么要有这个模块：QIO 里有两处会**真的**向服务商发请求时新建客户端 ——
凭据验证（`services/verify.py`）与运行时适配器（`services/app.py`）——
以前两处各写一遍 `AsyncOpenAI(...)`，于是厂商要求的请求头漏一处就只在其中
一条路径上出问题。把构造收在一处，附带的上游要求（目前只有 OpenCode 的
`x-opencode-session`，见 `agent/adapters/opencode.py`）就只有一个落点。

不联网、不读配置：调用方给什么地址就连什么地址。
"""

from __future__ import annotations

from typing import Any

from agent.adapters import opencode


def create_client(
    *,
    api_key: str,
    base_url: str,
    timeout: float | None = None,
    max_retries: int | None = None,
    session_id: str | None = None,
    http_client: Any = None,
) -> Any:
    """新建一个指向 `base_url` 的 AsyncOpenAI 客户端。

    - `session_id`：OpenCode 的会话 id；不传就现生成一个（同一客户端复用同一个）。
    - `timeout` / `max_retries`：不传则沿用 SDK 默认值（不要用 None 去覆盖默认）。
    - `http_client`：测试注入假 transport 用；生产不传。
    """
    from openai import AsyncOpenAI

    headers = opencode.session_headers(base_url, session_id or opencode.new_session_id())
    kwargs: dict[str, Any] = {"api_key": api_key, "base_url": base_url}
    if headers:
        kwargs["default_headers"] = headers
    if timeout is not None:
        kwargs["timeout"] = timeout
    if max_retries is not None:
        kwargs["max_retries"] = max_retries
    if http_client is not None:
        kwargs["http_client"] = http_client
    return AsyncOpenAI(**kwargs)
