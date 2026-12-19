"""Phase 4A1 最终修复轮 R7：/content 的 HTTP Range 分段读取回归。

真实 FastAPI 路由 + 真实 sqlite + 真实磁盘文件；覆盖：
- 源引用图片、历史副本图片：完整 200、bytes=0-3 / bytes=-4 / bytes=4- 返回 206、越界 416；
- 非图片附件：完整 200 与同样的 Range 行为（不带内容版本头）；
- Range 普通请求直接走 FileResponse：不计算完整图片摘要、不返回 X-QIO-Content-Version；
- If-Range 不匹配回退完整 200 同样不返回版本头；
- 完整图片 GET 保留同一快照与版本绑定；verify JSON、权限与安全响应头保持不变；
- 隔离复现：摘要完成后、FileResponse 读取前文件变化时，Range 响应绝不带旧版本头。
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.responses import FileResponse

import agent.services.attachments as attachments_module
from agent.api.server import create_app
from agent.config import Settings
from agent.credentials.store import MemoryKeyring
from agent.storage.db import connect
from agent.storage.migrate import apply_migrations

PNG_PREFIX = b"\x89PNG\r\n\x1a\n"


def _image_bytes(tag: str) -> bytes:
    # 固定 16 字节标签：所有夹具/变更后字节长度严格一致，便于原地同长度改写。
    fixed = tag.encode("ascii")[:16].ljust(16, b"_")
    return PNG_PREFIX + fixed + bytes(range(256)) + b"TAIL-END"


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


def _assert_no_version(resp) -> None:
    assert resp.headers.get("x-qio-content-version") is None, f"Range/If-Range 响应不得携带内容版本：{dict(resp.headers)}"


def _assert_partial(resp, raw: bytes, start: int, end: int) -> None:
    assert resp.status_code == 206, resp.text
    assert resp.content == raw[start:end]
    assert resp.headers["content-range"] == f"bytes {start}-{end - 1}/{len(raw)}"
    assert resp.headers["content-length"] == str(end - start)
    assert resp.headers.get("accept-ranges") == "bytes"
    _assert_no_version(resp)
    _assert_security_headers(resp)


def _assert_unsatisfiable(resp, raw: bytes) -> None:
    assert resp.status_code == 416, resp.text
    assert resp.headers["content-range"] == f"bytes */{len(raw)}"
    _assert_no_version(resp)


def _assert_full_fallback(resp, raw: bytes) -> None:
    # If-Range 不匹配时 FileResponse 回退到完整 200 读取，但该请求仍是 Range 请求，不得带版本头。
    assert resp.status_code == 200, resp.text
    assert resp.content == raw
    assert resp.headers["content-length"] == str(len(raw))
    assert resp.headers.get("accept-ranges") == "bytes"
    assert "content-range" not in resp.headers
    _assert_no_version(resp)
    _assert_security_headers(resp)


def _image_fixture(client: TestClient, tmp_path: Path, kind: str) -> tuple[str, bytes, str, Path]:
    raw = _image_bytes("r7-" + kind)
    if kind == "source_ref":
        source = tmp_path / "源引用图片.png"
        source.write_bytes(raw)
        att = _source_ref(client, source)
        return str(att["id"]), raw, "image/png", source
    if kind == "legacy_copy":
        source = tmp_path / "历史副本图片.png"
        att = _legacy_copy(client, source, raw)
        return str(att["id"]), raw, "image/png", Path(str(att["stored_path"]))
    raise AssertionError(kind)


# ---------------------------------------------------------------------------
# 1. 图片完整读取 200：原有快照 + 可信版本 + 兼容响应头
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["source_ref", "legacy_copy"])
def test_full_image_read_keeps_snapshot_version_and_compatible_headers(client: TestClient, tmp_path: Path, kind: str):
    att_id, raw, media_type, _target = _image_fixture(client, tmp_path, kind)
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
# 2. 源引用图片与历史副本图片：分段读取沿用 FileResponse，不带版本头
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["source_ref", "legacy_copy"])
def test_image_range_requests_reuse_file_response(client: TestClient, tmp_path: Path, kind: str):
    att_id, raw, _media_type, _target = _image_fixture(client, tmp_path, kind)
    url = f"/api/attachments/{att_id}/content"
    full = client.get(url)
    assert full.status_code == 200
    token = full.headers.get("x-qio-content-version")
    assert token
    size = len(raw)

    head = client.get(url, headers={"Range": "bytes=0-3"})
    _assert_partial(head, raw, 0, 4)
    assert head.headers.get("content-range") == f"bytes 0-3/{size}"
    # FileResponse 在 Range 响应上给出 stat 匹配头，If-Range 匹配可用其 ETag 验证。
    etag = head.headers.get("etag")
    assert etag
    assert head.headers.get("last-modified")

    tail = client.get(url, headers={"Range": "bytes=-4"})
    _assert_partial(tail, raw, size - 4, size)
    assert tail.content == raw[-4:]
    assert tail.headers["content-range"] == f"bytes {size - 4}-{size - 1}/{size}"

    open_ended = client.get(url, headers={"Range": "bytes=4-"})
    _assert_partial(open_ended, raw, 4, size)

    # 多段 Range 沿用原 FileResponse 的 multipart/byteranges 行为（不带版本）
    multi = client.get(url, headers={"Range": "bytes=0-1,4-5"})
    assert multi.status_code == 206, multi.text
    assert multi.headers.get("content-type", "").startswith("multipart/byteranges")
    assert raw[0:2] in multi.content and raw[4:6] in multi.content
    _assert_no_version(multi)

    # If-Range 匹配 → 206；不匹配/弱 ETag → 回退完整 200；同样不带版本头。
    matched = client.get(url, headers={"Range": "bytes=0-3", "If-Range": etag})
    _assert_partial(matched, raw, 0, 4)
    stale_if_range = client.get(url, headers={"Range": "bytes=0-3", "If-Range": '"stale-etag-for-r7"'})
    _assert_full_fallback(stale_if_range, raw)
    weak_if_range = client.get(url, headers={"Range": "bytes=0-3", "If-Range": 'W/"weak-etag"'})
    _assert_full_fallback(weak_if_range, raw)

    out_of_range = client.get(url, headers={"Range": f"bytes={size}-"})
    _assert_unsatisfiable(out_of_range, raw)
    out_of_range_far = client.get(url, headers={"Range": f"bytes={size + 500}-{size + 600}"})
    _assert_unsatisfiable(out_of_range_far, raw)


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
# 4. 完整读取保留不可变快照；Range 不计算摘要；verify 仍 JSON
# ---------------------------------------------------------------------------


def test_range_read_skips_digest_and_snapshot_but_full_read_keeps_them(client: TestClient, tmp_path: Path, monkeypatch):
    source = tmp_path / "快照与Range.png"
    raw = _image_bytes("r7-snapshot")
    source.write_bytes(raw)
    ref = _source_ref(client, source)
    att_id = str(ref["id"])
    url = f"/api/attachments/{att_id}/content"

    snapshot_calls: list[dict] = []
    digest_calls: list[dict] = []
    original = attachments_module.AttachmentService.resolve_verified_image_snapshot
    original_digest = attachments_module.digest_open_file

    async def spy(self, attachment_id: str, **kwargs):
        outcome = await original(self, attachment_id, **kwargs)
        snapshot_calls.append(
            {
                "capture_bytes": kwargs.get("capture_bytes"),
                "verify": kwargs.get("verify"),
                "version": None if outcome is None else outcome.version,
                "has_payload": outcome is not None and outcome.payload_bytes is not None,
                "payload_bytes": None if outcome is None or outcome.payload_bytes is None else len(outcome.payload_bytes),
            }
        )
        return outcome

    def spy_digest(path, *args, **kwargs):
        digest_calls.append({"path": str(path), "capture_bytes": kwargs.get("capture_bytes")})
        return original_digest(path, *args, **kwargs)

    monkeypatch.setattr(attachments_module.AttachmentService, "resolve_verified_image_snapshot", spy)
    monkeypatch.setattr(attachments_module, "digest_open_file", spy_digest)

    # (a) 无 Range 完整读取：捕获同一快照并带同一版本。
    full = client.get(url)
    assert full.status_code == 200 and full.content == raw
    assert len(snapshot_calls) == 1
    assert snapshot_calls[0]["capture_bytes"] is True and snapshot_calls[0]["verify"] is False
    assert snapshot_calls[0]["has_payload"] is True and snapshot_calls[0]["payload_bytes"] == len(raw)
    token = snapshot_calls[0]["version"]
    assert token and full.headers.get("x-qio-content-version") == token
    assert len(digest_calls) == 1 and digest_calls[0]["capture_bytes"] is True

    # (b) 带 Range 的普通读取：直接走 FileResponse，不计算完整摘要、不调用快照、不捕获 bytes、不带版本头。
    snapshot_calls.clear()
    digest_calls.clear()
    partial = client.get(url, headers={"Range": "bytes=0-3"})
    _assert_partial(partial, raw, 0, 4)
    assert snapshot_calls == [], f"Range 请求不得执行完整图片快照/摘要：{snapshot_calls}"
    assert digest_calls == [], f"Range 请求不得调用完整图片摘要：{digest_calls}"

    # If-Range 不匹配回退完整 200 也是 Range 请求：同样不计算摘要、不带版本头。
    snapshot_calls.clear()
    digest_calls.clear()
    fallback = client.get(url, headers={"Range": "bytes=0-3", "If-Range": '"not-the-current-etag"'})
    _assert_full_fallback(fallback, raw)
    assert snapshot_calls == [] and digest_calls == []

    # (c) Range 请求不污染后续完整读取：快照与版本仍一致。
    snapshot_calls.clear()
    digest_calls.clear()
    full_again = client.get(url)
    assert full_again.status_code == 200 and full_again.content == raw
    assert snapshot_calls[0]["capture_bytes"] is True and snapshot_calls[0]["has_payload"] is True
    assert full_again.headers.get("x-qio-content-version") == token

    # (d) verify JSON 响应不受 Range 请求头影响（仍计算摘要、返回 JSON、无图片字节与版本响应头）。
    snapshot_calls.clear()
    digest_calls.clear()
    verify = client.get(url, params={"verify": "1", "expected": token}, headers={"Range": "bytes=0-3"})
    assert verify.status_code == 200, verify.text
    assert verify.headers.get("content-type", "").startswith("application/json")
    assert verify.json() == {"ok": True, "unchanged": True, "content_version": token}
    assert raw not in verify.content
    assert "content-range" not in verify.headers
    assert verify.headers.get("x-qio-content-version") is None
    assert snapshot_calls and snapshot_calls[0]["capture_bytes"] is False and snapshot_calls[0]["verify"] is True and snapshot_calls[0]["has_payload"] is False
    assert digest_calls and digest_calls[0]["capture_bytes"] is False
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


# ---------------------------------------------------------------------------
# 6. 文件变化复现：摘要/时刻核对后到 FileResponse 真正读取前的竞态
# ---------------------------------------------------------------------------


def _mutate_same_size(target: Path, old: bytes, new: bytes) -> None:
    assert len(old) == len(new) and old != new
    assert hashlib.sha256(old).digest() != hashlib.sha256(new).digest()
    before = target.stat()
    # 原地同长度改写并还原 mtime：连身份/大小/mtime 都不变，只有真实内容变了。
    with open(target, "r+b") as fh:
        fh.seek(0)
        fh.write(new)
        fh.flush()
        os.fsync(fh.fileno())
    os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))
    after = target.stat()
    assert after.st_size == before.st_size
    assert after.st_mtime_ns == before.st_mtime_ns
    assert target.read_bytes() == new


@pytest.mark.parametrize("kind", ["source_ref", "legacy_copy"])
@pytest.mark.parametrize("headers_kind", ["range_206", "if_range_fallback_200"])
def test_file_change_before_file_response_read_never_sends_stale_version(
    client: TestClient, tmp_path: Path, monkeypatch, kind: str, headers_kind: str
):
    att_id, old_raw, _media_type, target = _image_fixture(client, tmp_path, kind)
    new_raw = _image_bytes("r7-mutated-" + kind)
    assert len(old_raw) == len(new_raw) and old_raw != new_raw
    url = f"/api/attachments/{att_id}/content"

    read_happened: list[dict] = []
    original_call = FileResponse.__call__
    mutated = {"done": False}

    async def mutating_call(self, scope, receive, send):
        if not mutated["done"]:
            mutated["done"] = True
            # 路由已完成原有来源/权限核对与（旧实现中的）摘要；在 FileResponse 真正打开路径/发送字节前改写文件。
            _mutate_same_size(target, old_raw, new_raw)
            read_happened.append({"status_before_send": True})
        return await original_call(self, scope, receive, send)

    monkeypatch.setattr(FileResponse, "__call__", mutating_call)
    # 读取头部几字节（PNG 签名在所有夹具中相同）；同时读包含标签的一段，确认返回的是变化后的新字节。
    ranges: dict[str, dict[str, str]] = {
        "range_206": {"Range": "bytes=8-23"},
        "if_range_fallback_200": {"Range": "bytes=8-23", "If-Range": '"stale-if-range-before-mutation"'},
    }
    resp = client.get(url, headers=ranges[headers_kind])
    assert mutated["done"], "FileResponse 必须实际被调用并发生文件变化"
    if headers_kind == "range_206":
        # 响应字节是变化后的新文件切片；不得声称来自旧版本的 X-QIO-Content-Version。
        _assert_partial(resp, new_raw, 8, 24)
        assert resp.content == new_raw[8:24] and resp.content != old_raw[8:24]
    else:
        # If-Range 不匹配回退完整 200；读出的是变化后的完整新字节，同样不得携带旧版本头。
        _assert_full_fallback(resp, new_raw)
        assert resp.content == new_raw != old_raw
    _assert_no_version(resp)
    assert "x-qio-content-version" not in {k.lower() for k in resp.headers.keys()}

    # 变化后的完整 GET 必须用新内容的真实快照版本（与变化前旧版本不同）。
    monkeypatch.setattr(FileResponse, "__call__", original_call)
    fresh_full = client.get(url)
    assert fresh_full.status_code == 200 and fresh_full.content == new_raw
    fresh_token = fresh_full.headers.get("x-qio-content-version")
    assert fresh_token
    fresh_verify = client.get(url, params={"verify": "1", "expected": fresh_token})
    assert fresh_verify.status_code == 200
    assert fresh_verify.json() == {"ok": True, "unchanged": True, "content_version": fresh_token}


@pytest.mark.parametrize("kind", ["source_ref", "legacy_copy"])
def test_file_change_before_file_response_read_does_not_mislead_full_verify(client: TestClient, tmp_path: Path, kind: str):
    """历史副本内容变化检测：R7 的 Range 响应不得以旧版本代表变化后的字节；完整 GET/verify 仍反映真实新内容。"""
    att_id, old_raw, _media_type, target = _image_fixture(client, tmp_path, kind)
    original_full = client.get(f"/api/attachments/{att_id}/content")
    assert original_full.status_code == 200 and original_full.content == old_raw
    old_token = original_full.headers.get("x-qio-content-version")
    assert old_token
    # 外部改写（同长度、恢复 mtime）：旧版本必须被 verify 判为已变化法，新完整 GET 版本必须变化且字节为新内容。
    new_raw = _image_bytes("r7-content-change-" + kind)
    _mutate_same_size(target, old_raw, new_raw)
    mismatch = client.get(f"/api/attachments/{att_id}/content", params={"verify": "1", "expected": old_token})
    assert mismatch.status_code == 200, mismatch.text
    body = mismatch.json()
    assert body["ok"] is True and body["unchanged"] is False
    assert body["content_version"] and body["content_version"] != old_token
    # Range 请求不带版本头，不参与版本判定；内容仍是新文件的分段。
    partial = client.get(f"/api/attachments/{att_id}/content", headers={"Range": "bytes=0-3"})
    _assert_partial(partial, new_raw, 0, 4)
    # 完整 GET / verify 继续正确：新版本自洽，旧版本仍不匹配。
    fresh_full = client.get(f"/api/attachments/{att_id}/content")
    assert fresh_full.status_code == 200 and fresh_full.content == new_raw
    fresh_token = fresh_full.headers.get("x-qio-content-version")
    assert fresh_token == body["content_version"] and fresh_token != old_token
    matched = client.get(f"/api/attachments/{att_id}/content", params={"verify": "1", "expected": fresh_token})
    assert matched.status_code == 200 and matched.json()["unchanged"] is True and matched.json()["content_version"] == fresh_token
    still_old = client.get(f"/api/attachments/{att_id}/content", params={"verify": "1", "expected": old_token})
    assert still_old.status_code == 200 and still_old.json()["unchanged"] is False
