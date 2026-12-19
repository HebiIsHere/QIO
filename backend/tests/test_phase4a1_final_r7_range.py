"""Phase 4A1 最终修复轮 R7：/content 的 HTTP Range 分段读取回归。

真实 FastAPI 路由 + 真实 sqlite + 真实磁盘文件；覆盖：
- 源引用图片、历史副本图片：完整 200、bytes=0-3 / bytes=-4 / bytes=4- 返回 206、越界 416；
- 非图片附件：完整 200 与同样的 Range 行为（不带内容版本头）；
- 完整图片读取保留同一内容快照与版本绑定；局部 Range 请求不捕获完整 bytes 快照；
- verify JSON、异步摘要、权限与安全响应头保持不变。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import agent.services.attachments as attachments_module
from agent.api.server import create_app
from agent.config import Settings
from agent.credentials.store import MemoryKeyring
from agent.storage.db import connect
from agent.storage.migrate import apply_migrations

PNG_PREFIX = b"\x89PNG\r\n\x1a\n"


def _image_bytes(tag: str) -> bytes:
    return PNG_PREFIX + tag.encode("ascii") + bytes(range(256)) + b"TAIL-END"


def _build_client(tmp_path: Path) -> TestClient:
    conn = connect(tmp_path / "phase4a1_r7_range.db")
    apply_migrations(conn)
    app = create_app(Settings(data_dir=tmp_path / "data"), conn)
    app.state.ctx.credentials._kr = MemoryKeyring()
    data_dir = tmp_path / "data"
    (data_dir / "attachments").mkdir(parents=True, exist_ok=True)
    app.state.ctx.attachments.data_dir = data_dir
    return TestClient(app, base_url="http://127.0.0.1")


@pytest.fixture()
def client(tmp_path: Path):
    with _build_client(tmp_path) as c:
        yield c


def _source_ref(client: TestClient, path: Path) -> dict:
    resp = client.post(
        "/api/attachments",
        json={"source_path": str(path), "source_kind": "desktop_path"},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["attachment"]


def _legacy_copy(client: TestClient, source: Path, data: bytes) -> dict:
    source.write_bytes(data)
    svc = client.app.state.ctx.attachments
    att = svc.run_prepare(svc.prepare(str(source)).id)
    payload = svc.payload(att)
    assert payload["state"] == "ready", payload
    assert payload["stored_path"], payload
    return payload


def _upload(client: TestClient, data: bytes, name: str) -> dict:
    from urllib.parse import quote as _quote

    resp = client.post(
        "/api/attachments/upload",
        content=data,
        headers={"Content-Type": "application/octet-stream", "X-QIO-Name": _quote(name)},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["attachment"]


def _assert_security_headers(resp) -> None:
    assert resp.headers.get("x-content-type-options") == "nosniff"
    assert resp.headers.get("cache-control") == "no-store"


def _assert_partial(resp, raw: bytes, start: int, end: int) -> None:
    assert resp.status_code == 206, resp.text
    assert resp.content == raw[start:end]
    assert resp.headers["content-range"] == f"bytes {start}-{end - 1}/{len(raw)}"
    assert resp.headers["content-length"] == str(end - start)
    assert resp.headers.get("accept-ranges") == "bytes"
    _assert_security_headers(resp)


def _assert_unsatisfiable(resp, raw: bytes) -> None:
    assert resp.status_code == 416, resp.text
    assert resp.headers["content-range"] == f"bytes */{len(raw)}"


def _image_fixture(client: TestClient, tmp_path: Path, kind: str) -> tuple[str, bytes, str]:
    raw = _image_bytes("r7-" + kind)
    if kind == "source_ref":
        source = tmp_path / "源引用图片.png"
        source.write_bytes(raw)
        att = _source_ref(client, source)
        return str(att["id"]), raw, "image/png"
    if kind == "legacy_copy":
        source = tmp_path / "历史副本图片.png"
        att = _legacy_copy(client, source, raw)
        return str(att["id"]), raw, "image/png"
    raise AssertionError(kind)


# ---------------------------------------------------------------------------
# 1. 图片完整读取 200：原有快照 + 可信版本 + 兼容响应头
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["source_ref", "legacy_copy"])
def test_full_image_read_keeps_snapshot_version_and_compatible_headers(client: TestClient, tmp_path: Path, kind: str):
    att_id, raw, media_type = _image_fixture(client, tmp_path, kind)
    resp = client.get(f"/api/attachments/{att_id}/content")
    assert resp.status_code == 200, resp.text
    assert resp.content == raw
    assert resp.headers["content-length"] == str(len(raw))
    assert resp.headers.get("accept-ranges") == "bytes"
    assert resp.headers.get("content-type", "").startswith(media_type)
    assert "attachment" in resp.headers.get("content-disposition", "")
    _assert_security_headers(resp)
    token = resp.headers.get("x-qio-content-version")
    assert token, f"完整图片读取必须带可信版本：{dict(resp.headers)}"
    assert "content-range" not in resp.headers

    # 同一版本绑定：verify JSON 仍可用且不返回图片字节
    verify = client.get(f"/api/attachments/{att_id}/content", params={"verify": "1", "expected": token})
    assert verify.status_code == 200, verify.text
    assert verify.headers.get("content-type", "").startswith("application/json")
    assert verify.json() == {"ok": True, "unchanged": True, "content_version": token}
    assert raw not in verify.content
    _assert_security_headers(verify)


# ---------------------------------------------------------------------------
# 2. 源引用图片与历史副本图片：包住现有失败用例的四条 Range 读取
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["source_ref", "legacy_copy"])
def test_image_range_requests_reuse_file_response(client: TestClient, tmp_path: Path, kind: str):
    att_id, raw, _media_type = _image_fixture(client, tmp_path, kind)
    url = f"/api/attachments/{att_id}/content"
    full = client.get(url)
    assert full.status_code == 200
    token = full.headers.get("x-qio-content-version")
    assert token
    size = len(raw)

    head = client.get(url, headers={"Range": "bytes=0-3"})
    _assert_partial(head, raw, 0, 4)
    assert head.headers.get("x-qio-content-version") == token

    tail = client.get(url, headers={"Range": "bytes=-4"})
    _assert_partial(tail, raw, size - 4, size)
    assert tail.headers.get("x-qio-content-version") == token
    assert tail.content == raw[-4:]

    open_ended = client.get(url, headers={"Range": "bytes=4-"})
    _assert_partial(open_ended, raw, 4, size)
    assert open_ended.headers.get("x-qio-content-version") == token

    out_of_range = client.get(url, headers={"Range": f"bytes={size}-"})
    _assert_unsatisfiable(out_of_range, raw)
    out_of_range_far = client.get(url, headers={"Range": f"bytes={size + 500}-{size + 600}"})
    _assert_unsatisfiable(out_of_range_far, raw)

    # 多段 Range 也沿用原 FileResponse 的 multipart/byteranges 行为
    multi = client.get(url, headers={"Range": "bytes=0-1,4-5"})
    assert multi.status_code == 206, multi.text
    assert multi.headers.get("content-type", "").startswith("multipart/byteranges")
    assert raw[0:2] in multi.content and raw[4:6] in multi.content


# ---------------------------------------------------------------------------
# 3. 非图片附件：完整 200 / Range 206 / 越界 416，且不带内容版本
# ---------------------------------------------------------------------------


def test_non_image_attachment_full_and_range_reads(client: TestClient, tmp_path: Path):
    raw = b"plain text attachment for R7 range behavior\n" + bytes(range(128))
    source = tmp_path / "说明文本.txt"
    source.write_bytes(raw)
    att = _source_ref(client, source)
    url = f"/api/attachments/{att['id']}/content"
    size = len(raw)

    full = client.get(url)
    assert full.status_code == 200, full.text
    assert full.content == raw
    assert full.headers["content-length"] == str(size)
    assert full.headers.get("accept-ranges") == "bytes"
    assert full.headers.get("x-qio-content-version") is None
    _assert_security_headers(full)

    _assert_partial(client.get(url, headers={"Range": "bytes=0-3"}), raw, 0, 4)
    _assert_partial(client.get(url, headers={"Range": "bytes=-4"}), raw, size - 4, size)
    _assert_partial(client.get(url, headers={"Range": "bytes=4-"}), raw, 4, size)
    _assert_unsatisfiable(client.get(url, headers={"Range": f"bytes={size}-"}), raw)

    # 浏览器上传的非图片附件同样走兼容读取
    uploaded = _upload(client, b"uploaded non-image " + bytes(range(64)), "上传说明.txt")
    uploaded_url = f"/api/attachments/{uploaded['id']}/content"
    up_full = client.get(uploaded_url)
    assert up_full.status_code == 200
    up_raw = up_full.content
    assert up_full.headers.get("x-qio-content-version") is None
    _assert_partial(client.get(uploaded_url, headers={"Range": "bytes=0-3"}), up_raw, 0, 4)
    _assert_unsatisfiable(client.get(uploaded_url, headers={"Range": f"bytes={len(up_raw)}-"}), up_raw)


# ---------------------------------------------------------------------------
# 4. 完整读取保留不可变快照；局部 Range 不捕获完整内存快照；verify 仍 JSON
# ---------------------------------------------------------------------------


def test_full_read_captures_snapshot_but_range_read_does_not(client: TestClient, tmp_path: Path, monkeypatch):
    source = tmp_path / "快照与Range.png"
    raw = _image_bytes("r7-snapshot")
    source.write_bytes(raw)
    ref = _source_ref(client, source)
    att_id = str(ref["id"])
    url = f"/api/attachments/{att_id}/content"

    seen: list[dict] = []
    original = attachments_module.AttachmentService.resolve_verified_image_snapshot

    async def spy(self, attachment_id: str, **kwargs):
        outcome = await original(self, attachment_id, **kwargs)
        seen.append(
            {
                "capture_bytes": kwargs.get("capture_bytes"),
                "verify": kwargs.get("verify"),
                "version": None if outcome is None else outcome.version,
                "has_payload": outcome is not None and outcome.payload_bytes is not None,
                "payload_bytes": None if outcome is None or outcome.payload_bytes is None else len(outcome.payload_bytes),
            }
        )
        return outcome

    monkeypatch.setattr(attachments_module.AttachmentService, "resolve_verified_image_snapshot", spy)

    # (a) 无 Range 完整读取：捕获同一快照并带同一版本。
    full = client.get(url)
    assert full.status_code == 200 and full.content == raw
    assert len(seen) == 1
    assert seen[0]["capture_bytes"] is True and seen[0]["verify"] is False
    assert seen[0]["has_payload"] is True and seen[0]["payload_bytes"] == len(raw)
    token = seen[0]["version"]
    assert token and full.headers.get("x-qio-content-version") == token

    # (b) 带 Range 的普通读取：异步摘要仍然执行，但不捕获完整 bytes 快照。
    seen.clear()
    partial = client.get(url, headers={"Range": "bytes=0-3"})
    _assert_partial(partial, raw, 0, 4)
    assert len(seen) == 1
    assert seen[0]["capture_bytes"] is False and seen[0]["verify"] is False
    assert seen[0]["has_payload"] is False and seen[0]["payload_bytes"] is None
    assert seen[0]["version"] == token
    assert partial.headers.get("x-qio-content-version") == token

    # (c) 局部请求不污染后续完整读取：快照与版本仍一致。
    seen.clear()
    full_again = client.get(url)
    assert full_again.status_code == 200 and full_again.content == raw
    assert seen[0]["capture_bytes"] is True and seen[0]["has_payload"] is True
    assert full_again.headers.get("x-qio-content-version") == token

    # (d) verify JSON 响应不受 Range 请求头影响（仍无图片字节、不改返回 JSON 语义）。
    seen.clear()
    verify = client.get(url, params={"verify": "1", "expected": token}, headers={"Range": "bytes=0-3"})
    assert verify.status_code == 200, verify.text
    assert verify.headers.get("content-type", "").startswith("application/json")
    assert verify.json() == {"ok": True, "unchanged": True, "content_version": token}
    assert raw not in verify.content
    assert "content-range" not in verify.headers
    assert seen and seen[0]["capture_bytes"] is False and seen[0]["verify"] is True and seen[0]["has_payload"] is False
    _assert_security_headers(verify)


# ---------------------------------------------------------------------------
# 5. 权限校验仍在 Range 与 verify 之前（拒绝/待批准不泄露内容或版本）
# ---------------------------------------------------------------------------


class _FakeGateway:
    def __init__(self, verdict: str, reason: str = "") -> None:
        self.verdict = verdict
        self.reason = reason
        self.effects: list = []

    def mode(self):
        return "restricted"

    def instruction(self):
        return None

    async def authorize(self, effect, ctx=None):
        self.effects.append(effect)
        return {"verdict": self.verdict, "reason": self.reason or self.verdict, "approval_id": None}


@pytest.mark.parametrize("verdict,status", [("deny", 403), ("approve", 409)])
def test_range_request_preserves_authorization_gate(client: TestClient, tmp_path: Path, verdict: str, status: int):
    source = tmp_path / "受保护Range图.png"
    raw = _image_bytes("r7-protected")
    source.write_bytes(raw)
    att = _source_ref(client, source)
    ctx = client.app.state.ctx
    original_gateway = getattr(ctx, "authorization", None)
    gateway = _FakeGateway(verdict, "授权测试拒绝")
    ctx.authorization = gateway
    try:
        for headers in (None, {"Range": "bytes=0-3"}, {"Range": "bytes=-4"}):
            resp = client.get(f"/api/attachments/{att['id']}/content", headers=headers)
            assert resp.status_code == status, resp.text
            assert raw not in resp.content
            assert resp.headers.get("x-qio-content-version") is None
            assert "content-range" not in resp.headers
        assert len(gateway.effects) == 3
        verify = client.get(
            f"/api/attachments/{att['id']}/content",
            params={"verify": "1", "expected": "anything"},
            headers={"Range": "bytes=0-3"},
        )
        assert verify.status_code == status
        assert "content_version" not in verify.text
    finally:
        ctx.authorization = original_gateway
