"""OpenCode 网关要求的客户端会话头（x-opencode-session）。

事实来源（2026-12-03 核对官方文档 https://opencode.ai/docs/console/go ）：
- Go 的文本请求要带一个**稳定的** `x-opencode-session` 会话 id，用于路由与
  prompt cache 亲和；决策 / embedding 请求不需要；
- 缺这个头时网关直接回 `400 MissingSessionID`（2026-09-06 起开始强制），
  客户端"能用不能用"不再取决于 Key 或模型名；
- 同一份文档还要求客户端用自己的 user-agent（例如 `my-coding-agent/1.0`），
  不要用通用 SDK / HTTP 库的名字，所以这里一并给 `qio/<版本>`。

设计边界（如实写，不夸大）：
1. 只对 `opencode.ai` 这个 host 生效；别的厂商请求一个头都不改。
2. 会话粒度是「一个客户端实例 / 一次验证」，不是严格的「一个对话」：QIO 的
   adapter 在多个对话之间共享（`services/app.py` 的 adapter 缓存），同一连接的
   多个对话会拿到同一个会话 id。对网关而言它是稳定的，只是亲和粒度更粗；
   要更细就得把对话标识一路传到适配器，那是另一件事，不在本次范围。
3. 会话 id 是随机 UUID，不含用户、Key、模型等任何信息，可以安全落日志。
"""

from __future__ import annotations

import uuid
from urllib.parse import urlsplit

#: 网关要求的会话头（大小写不敏感，统一用小写）。
SESSION_HEADER = "x-opencode-session"

_OPENCODE_HOST = "opencode.ai"


def is_opencode_endpoint(endpoint: str | None) -> bool:
    """这条服务地址是不是 OpenCode 的接入地址（只按 host 判定）。

    允许 `opencode.ai` 与其子域；`opencode.ai.example.com`、`notopencode.ai`
    这类"看起来像"的地址不算 —— 判断错就会把会话头发给别家。
    """
    raw = (endpoint or "").strip()
    if not raw:
        return False
    try:
        host = (urlsplit(raw).hostname or "").lower()
    except ValueError:  # 非法 URL 文本
        return False
    if not host:
        return False
    return host == _OPENCODE_HOST or host.endswith("." + _OPENCODE_HOST)


def new_session_id() -> str:
    """一个新的会话 id（随机 UUID，hex；不含任何用户信息）。"""
    return uuid.uuid4().hex


def client_user_agent() -> str:
    """QIO 自己的 user-agent（官方文档要求客户端标识自己，而非通用 SDK 名）。"""
    from agent import __version__

    return f"qio/{__version__}"


def session_headers(endpoint: str | None, session_id: str | None) -> dict[str, str]:
    """这个地址应该带的额外请求头；不是 OpenCode 就返回空字典。"""
    if not is_opencode_endpoint(endpoint) or not session_id:
        return {}
    # 键名用规范写法 "User-Agent"：SDK 先放自己的 UA，同键覆盖；若用小写键，
    # 两个键会并存并被 HTTP 层拼成 "AsyncOpenAI/Python …, qio/0.3.5"。
    return {SESSION_HEADER: str(session_id), "User-Agent": client_user_agent()}
