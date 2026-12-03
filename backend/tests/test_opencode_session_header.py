"""OpenCode 的 x-opencode-session：客户端要发；缺了也不能再怪模型名。

背景（2026-12-03 用户报障）：在 QIO 添加 OpenCode Go 模型后，保存时的一次真实
验证请求被网关以 400 MissingSessionID 拒绝，界面却提示「请检查模型名称」。
官方 Go 文档要求每个文本请求带一个稳定的 x-opencode-session 会话 id，并要求
客户端用自己的 user-agent；QIO 两样都没发。

本文件的测试不联网：一律真实 openai / anthropic SDK + httpx.MockTransport。
"""

from __future__ import annotations

import httpx
import pytest

from agent.adapters import opencode

GO_ENDPOINT = "https://opencode.ai/inference/go/openai/v1"
API_ENDPOINT = "https://opencode.ai/inference/openai/v1"


# ---------------------------------------------------------------------------
# 端点识别
# ---------------------------------------------------------------------------


def test_detects_only_the_real_opencode_host():
    assert opencode.is_opencode_endpoint(GO_ENDPOINT)
    assert opencode.is_opencode_endpoint(API_ENDPOINT)
    assert opencode.is_opencode_endpoint("HTTPS://OpenCode.AI/inference/go/openai/v1")
    assert opencode.is_opencode_endpoint("https://opencode.ai:443/inference/openai/v1")

    assert not opencode.is_opencode_endpoint("https://api.openai.com/v1")
    assert not opencode.is_opencode_endpoint("https://opencode.ai.example.com/v1")
    assert not opencode.is_opencode_endpoint("https://notopencode.ai/v1")
    assert not opencode.is_opencode_endpoint("https://evil.test/opencode.ai/inference")
    assert not opencode.is_opencode_endpoint(None)
    assert not opencode.is_opencode_endpoint("")


def test_each_session_id_is_its_own():
    first = opencode.new_session_id()
    second = opencode.new_session_id()
    assert first and second
    assert first != second


def test_headers_are_only_for_opencode_endpoints():
    given = {key.lower(): value for key, value in opencode.session_headers(GO_ENDPOINT, "sess-1").items()}
    assert given[opencode.SESSION_HEADER] == "sess-1"
    assert given["user-agent"].startswith("qio/")
    assert opencode.session_headers("https://api.openai.com/v1", "sess-1") == {}


# ---------------------------------------------------------------------------
# OpenAI 兼容链路：请求真的带上了这两个头
# ---------------------------------------------------------------------------


def _completion_body() -> dict:
    return {
        "id": "chatcmpl-test",
        "object": "chat.completion",
        "created": 0,
        "model": "m",
        "choices": [
            {"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}
        ],
    }


class _Recorder:
    def __init__(self, *, status: int = 200, body: dict | None = None) -> None:
        self.status = status
        self.body = body if body is not None else _completion_body()
        self.headers: list[httpx.Headers] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.headers.append(request.headers)
        return httpx.Response(self.status, json=self.body)


async def test_opencode_client_sends_a_stable_session_and_qio_user_agent():
    from agent.adapters.openai_client import create_client

    recorder = _Recorder()
    client = create_client(
        api_key="sk-test-not-a-real-key",
        base_url=GO_ENDPOINT,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(recorder.handler)),
    )
    try:
        for _ in range(2):
            await client.chat.completions.create(
                model="deepseek-v4.1-flash",
                messages=[{"role": "user", "content": "hi"}],
            )
    finally:
        await client.close()

    first, second = recorder.headers[0], recorder.headers[1]
    assert first[opencode.SESSION_HEADER]
    assert first[opencode.SESSION_HEADER] == second[opencode.SESSION_HEADER]
    assert first["user-agent"].startswith("qio/")
    assert "python" not in first["user-agent"].lower()


async def test_other_providers_stay_untouched():
    from agent.adapters.openai_client import create_client

    recorder = _Recorder()
    client = create_client(
        api_key="sk-test-not-a-real-key",
        base_url="https://api.openai.com/v1",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(recorder.handler)),
    )
    try:
        await client.chat.completions.create(
            model="gpt-test", messages=[{"role": "user", "content": "hi"}]
        )
    finally:
        await client.close()

    headers = recorder.headers[0]
    assert opencode.SESSION_HEADER not in headers
    assert headers["user-agent"].startswith("AsyncOpenAI/")


# ---------------------------------------------------------------------------
# 验证链路（verify.py）：保存后第一次真请求就带这个头
# ---------------------------------------------------------------------------


def _patch_openai_transport(monkeypatch, handler):
    """把 verify.py 内部新建的 AsyncOpenAI 接到假 transport 上（不联网）。"""
    import openai

    real = openai.AsyncOpenAI

    def factory(**kwargs):
        kwargs["http_client"] = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        return real(**kwargs)

    monkeypatch.setattr(openai, "AsyncOpenAI", factory)


@pytest.mark.real_verify
async def test_verify_sends_session_header_to_opencode(monkeypatch):
    from agent.services.verify import verify_model

    recorder = _Recorder()
    _patch_openai_transport(monkeypatch, recorder.handler)

    result = await verify_model(
        secret="sk-test-not-a-real-key", endpoint=GO_ENDPOINT, model="deepseek-v4.1-flash"
    )

    assert result.ok is True, result.detail
    assert recorder.headers[0][opencode.SESSION_HEADER]


@pytest.mark.real_verify
async def test_verify_explains_missing_session_instead_of_blaming_the_model(monkeypatch):
    from agent.services.verify import REASON_SESSION_HEADER, verify_model

    body = {
        "type": "error",
        "error": {
            "type": "MissingSessionID",
            "message": "Request is missing x-opencode-session and cannot be routed efficiently.",
        },
    }
    recorder = _Recorder(status=400, body=body)
    _patch_openai_transport(monkeypatch, recorder.handler)

    result = await verify_model(
        secret="sk-test-not-a-real-key", endpoint=GO_ENDPOINT, model="deepseek-v4.1-flash"
    )

    assert result.ok is False
    assert result.reason_code == REASON_SESSION_HEADER
    assert "模型名称" not in result.message
    assert "会话" in result.message


# ---------------------------------------------------------------------------
# Anthropic 协议同一地址：也要带这个头
# ---------------------------------------------------------------------------


async def test_anthropic_adapter_sends_session_header_on_opencode(monkeypatch):
    from agent.adapters.anthropic import AnthropicAdapter

    seen: list[httpx.Headers] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers)
        return httpx.Response(
            200,
            json={
                "id": "msg_test",
                "type": "message",
                "role": "assistant",
                "model": "m",
                "content": [{"type": "text", "text": "ok"}],
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 1, "output_tokens": 1},
            },
        )

    # 只换 transport，不动适配器自己构造的 headers —— 否则测不到它到底发了什么。
    real_client = httpx.AsyncClient

    def factory(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", factory)

    adapter = AnthropicAdapter(api_key="sk-test-not-a-real-key", model="m", endpoint=GO_ENDPOINT)
    try:
        await adapter.complete([], [])
    finally:
        await adapter.close()

    assert seen[0][opencode.SESSION_HEADER]
