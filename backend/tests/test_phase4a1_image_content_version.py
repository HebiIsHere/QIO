"""Phase 4A1 后端契约：附件图片内容版本（Agent D 独立测试）。

冻结契约（.tmp/phase4a1-contract.md，Backend contract）：

* GET /api/attachments/{id}/content 默认响应保持字节、既有响应头（no-store / nosniff）、
  授权顺序与状态码；只为内联图片后缀（.png .jpg .jpeg .gif .webp .bmp）追加
  X-QIO-Content-Version，且该 token 必须在同一 resolve_source/content_target +
  authorize_read allow 之后按真实当前文件事实计算：
    - copy：与 source reference 统一：当下真实内容的 sha256（不得用登记哈希冒充，
      由受限 worker 在同一句柄实际读+hash+前后身份核对）+ 当下 identity facts
      （size/mtime_ns/key/birth_key）；原地等长篡改并恢复 mtime 也必须换 token；
    - source reference：真实当下内容 sha256 + 当前文件身份键 + birth_key；
      绝不能只凭名字/大小/mtime。不能确认时 version=""且 unchanged=false。
* 同一路由支持 ?verify=1&expected=<token>：授权序列完全相同，返回 JSON
  {ok:true, unchanged:boolean, content_version:string}（no-store + nosniff，无内容字节）；
  missing/unreadable -> 与 /content 相同 409；deny -> 403；approve -> 409 pending_approval；
  未知附件 -> 404；未认证 -> 401；非图片后缀 -> unchanged:false / content_version:""；
  授权之前/未授权不得泄露存在性或内容版本。
* CORS 只把 X-QIO-Content-Version 放进 expose_headers；不得放宽 allow_headers /
  methods / origins，也不得去掉 no-store。
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import agent.api.server as server_module
import agent.services.attachments as attachments_module
import agent.services.file_identity as file_identity_module
from agent.api.server import create_app
from agent.config import Settings
from agent.credentials.store import MemoryKeyring
from agent.services.file_identity import identity_of
from agent.storage.db import connect
from agent.storage.migrate import apply_migrations

TOKEN = "phase4a1-test-session-token-not-a-real-secret"
PNG_PREFIX = b"\x89PNG\r\n\x1a\n"
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp")
NON_VERSION_SUFFIXES = (".txt", ".pdf", ".svg", ".tiff", ".ico")


def _png(tag: bytes) -> bytes:
    """可区分内容的小载荷（只用于按字节哈希/长度比较，不要求是真图片）。"""
    return PNG_PREFIX + tag + b"\x00" * 8


def _pin_attachment_data_dir(app, tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    (data_dir / "attachments").mkdir(parents=True, exist_ok=True)
    app.state.ctx.attachments.data_dir = data_dir


def _build_client(tmp_path: Path, *, session_token: str = "", dev_insecure: bool = True) -> TestClient:
    conn = connect(tmp_path / "phase4a1_image_version.db")
    apply_migrations(conn)
    app = create_app(
        Settings(data_dir=tmp_path / "data", session_token=session_token, dev_insecure=dev_insecure),
        conn,
    )
    app.state.ctx.credentials._kr = MemoryKeyring()
    _pin_attachment_data_dir(app, tmp_path)
    return TestClient(app, base_url="http://127.0.0.1")


@pytest.fixture()
def client(tmp_path: Path):
    with _build_client(tmp_path) as c:
        yield c


def _source_ref(client: TestClient, path: Path, **extra) -> dict:
    resp = client.post(
        "/api/attachments",
        json={"source_path": str(path), "source_kind": "desktop_path", **extra},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["attachment"]


def _legacy_copy(client: TestClient, source: Path, data: bytes) -> dict:
    """历史行副本（source_kind=NULL）：继续覆盖旧副本读取代码路径。"""
    source.write_bytes(data)
    svc = client.app.state.ctx.attachments
    att = svc.run_prepare(svc.prepare(str(source)).id)
    payload = svc.payload(att)
    assert payload["state"] == "ready", payload
    assert payload["stored_path"], payload
    return payload


def _version_header(resp) -> str:
    value = resp.headers.get("x-qio-content-version")
    assert value, f"缺少 X-QIO-Content-Version 响应头：{dict(resp.headers)}"
    return value


def _assert_opaque_token(token: str, forbidden: list[str]) -> None:
    assert isinstance(token, str) and token and token.strip() == token
    assert "\n" not in token and "\r" not in token
    for item in forbidden:
        if item:
            assert item not in token, f"不透明 token 不得包含原始名称/路径：{item!r} in {token!r}"


def _assert_no_version_leak(resp) -> None:
    headers = {key.lower(): value for key, value in resp.headers.items()}
    assert "x-qio-content-version" not in headers
    assert "content_version" not in resp.text
    assert "contentVersion" not in resp.text


def _verify(client: TestClient, attachment_id: str, expected: str | None = None, **kwargs):
    params: dict[str, str] = {"verify": "1"}
    if expected is not None:
        params["expected"] = expected
    return client.get(f"/api/attachments/{attachment_id}/content", params=params, **kwargs)


# ---------------------------------------------------------------------------
# 1. 默认 /content：既有字节、响应头、状态码不变；图片副本追加可信版本
# ---------------------------------------------------------------------------


def test_image_copy_content_keeps_bytes_headers_and_adds_trusted_version(client: TestClient, tmp_path: Path):
    source = tmp_path / "原图.png"
    data = _png(b"copy-v1")
    copy = _legacy_copy(client, source, data)

    resp = client.get(f"/api/attachments/{copy['id']}/content")

    assert resp.status_code == 200, resp.text
    assert resp.content == data
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["cache-control"] == "no-store"
    assert "attachment" in resp.headers.get("content-disposition", "")
    assert str(resp.headers.get("content-type", "")).startswith("image/png")
    token = _version_header(resp)
    _assert_opaque_token(token, [str(source), str(copy.get("stored_path") or ""), source.name])

    verify = _verify(client, copy["id"], token)
    assert verify.status_code == 200, verify.text
    assert verify.headers["cache-control"] == "no-store"
    assert verify.headers["x-content-type-options"] == "nosniff"
    assert str(verify.headers.get("content-type", "")).startswith("application/json")
    body = verify.json()
    assert body["ok"] is True
    assert body["unchanged"] is True
    assert body["content_version"] == token
    # verify 绝不返回内容字节
    assert data not in verify.content
    assert len(verify.content) < 512, f"verify 响应看起来像内容：{verify.content[:80]!r}"


# ---------------------------------------------------------------------------
# 2. 源引用：token 必须跟随真实当前内容哈希与文件身份（不能只是名字/大小/mtime）
# ---------------------------------------------------------------------------


def test_source_reference_version_tracks_real_content_and_identity(client: TestClient, tmp_path: Path):
    source = tmp_path / "引用图.png"
    v1 = _png(b"first")
    v2 = _png(b"other")
    assert len(v1) == len(v2) and v1 != v2
    source.write_bytes(v1)
    ref = _source_ref(client, source)

    first = client.get(f"/api/attachments/{ref['id']}/content")
    assert first.status_code == 200 and first.content == v1
    t1 = _version_header(first)
    _assert_opaque_token(t1, [str(source), source.name])

    # (a) 同大小、恢复原 mtime 的就地编辑：size/mtime/name 全不变，只有内容哈希变
    stat_before = source.stat()
    source.write_bytes(v2)
    os.utime(source, ns=(stat_before.st_atime_ns, stat_before.st_mtime_ns))
    stat_after = source.stat()
    assert stat_after.st_size == stat_before.st_size, "装置失败：大小没有保持一致"
    assert hashlib.sha256(source.read_bytes()).hexdigest() != hashlib.sha256(v1).hexdigest()

    second = client.get(f"/api/attachments/{ref['id']}/content")
    assert second.status_code == 200 and second.content == v2
    t2 = _version_header(second)
    assert t2 != t1, "源引用 token 必须跟随真实内容哈希变化（同大小/同 mtime 的编辑也必须变）"
    mismatch = _verify(client, ref["id"], t1)
    assert mismatch.status_code == 200
    assert mismatch.json()["unchanged"] is False
    assert mismatch.json()["content_version"] == t2
    matched = _verify(client, ref["id"], t2)
    assert matched.status_code == 200 and matched.json()["unchanged"] is True
    assert matched.json()["content_version"] == t2

    # (b) 同一份字节、换成另一份文件（身份/出生时间不同）：即便内容哈希/大小/mtime 相同也必须换 token
    replacement = tmp_path / "替换图.png"
    replacement.write_bytes(v2)
    os.replace(replacement, source)
    os.utime(source, ns=(stat_before.st_atime_ns, stat_before.st_mtime_ns))
    third = client.get(f"/api/attachments/{ref['id']}/content")
    assert third.status_code == 200 and third.content == v2
    t3 = _version_header(third)
    assert t3 not in (t1, t2), "源引用 token 必须包含文件身份/生命周期事实（同内容另一份文件也必须换 token）"
    after_replace = _verify(client, ref["id"], t2)
    assert after_replace.status_code == 200
    assert after_replace.json()["unchanged"] is False
    assert after_replace.json()["content_version"] == t3


# ---------------------------------------------------------------------------
# 3. verify 语义：expected 为空 / 不匹配 / 匹配
# ---------------------------------------------------------------------------


def test_verify_version_expected_semantics_and_no_content_bytes(client: TestClient, tmp_path: Path):
    source = tmp_path / "验证图.png"
    data = _png(b"verify-me")
    source.write_bytes(data)
    ref = _source_ref(client, source)
    token = _version_header(client.get(f"/api/attachments/{ref['id']}/content"))

    cases = [
        ("missing expected", None, False),
        ("empty expected", "", False),
        ("wrong expected", "not-the-current-token", False),
        ("matched expected", token, True),
    ]
    for label, expected, unchanged in cases:
        resp = _verify(client, ref["id"], expected)
        assert resp.status_code == 200, (label, resp.status_code, resp.text)
        assert resp.headers["cache-control"] == "no-store", label
        assert resp.headers["x-content-type-options"] == "nosniff", label
        body = resp.json()
        assert body["ok"] is True, (label, body)
        assert body["unchanged"] is unchanged, (label, body)
        assert body["content_version"] == token, (label, body)
        assert data not in resp.content, (label, "verify 不得返回内容字节")
    # expected 必须整体相等，不是前缀匹配
    prefix = _verify(client, ref["id"], token[: max(1, len(token) - 1)] + ("" if len(token) <= 1 else "x"))
    assert prefix.status_code == 200 and prefix.json()["unchanged"] is False


# ---------------------------------------------------------------------------
# 4. 授权顺序：deny / approve 在任何哈希计算与版本泄露之前；allow 才计算 token
# ---------------------------------------------------------------------------


class FakeGateway:
    """测试用授权网关：只记录 effect、按预设返回 verdict，不做任何判定。"""

    def __init__(self, verdict: str = "allow", reason: str = "") -> None:
        self.verdict = verdict
        self.reason = reason
        self.effects: list = []

    def mode(self):
        return "restricted"

    def instruction(self):
        return None

    async def authorize(self, effect, ctx=None):
        self.effects.append(effect)
        return {
            "verdict": self.verdict,
            "reason": self.reason or ("允许" if self.verdict == "allow" else "需要审批"),
            "approval_id": None,
        }


def test_authorization_order_and_no_version_leak_before_allow(
    client: TestClient, tmp_path: Path, monkeypatch
):
    source = tmp_path / "受保护图.png"
    secret_bytes = _png(b"protected-image-body")
    source.write_bytes(secret_bytes)
    ref = _source_ref(client, source)
    ctx = client.app.state.ctx
    original_gateway = getattr(ctx, "authorization", None)

    hash_calls: list[str] = []
    real_attachments_hash = attachments_module.content_sha256
    real_identity_hash = file_identity_module.content_sha256

    def spy_attachments_hash(path, *args, **kwargs):
        hash_calls.append(str(path))
        return real_attachments_hash(path, *args, **kwargs)

    def spy_identity_hash(path, *args, **kwargs):
        hash_calls.append(str(path))
        return real_identity_hash(path, *args, **kwargs)

    monkeypatch.setattr(attachments_module, "content_sha256", spy_attachments_hash)
    monkeypatch.setattr(file_identity_module, "content_sha256", spy_identity_hash)
    if hasattr(server_module, "content_sha256"):
        real_server_hash = server_module.content_sha256
        monkeypatch.setattr(
            server_module,
            "content_sha256",
            lambda path, *a, **k: (hash_calls.append(str(path)), real_server_hash(path, *a, **k))[1],
        )

    try:
        # ---- deny：403 与既有 /content 相同；不计算哈希、不暴露版本头或 JSON 版本字段 ----
        deny = FakeGateway("deny", "接口读取被拒：phase4a1")
        ctx.authorization = deny
        hash_calls.clear()
        denied_content = client.get(f"/api/attachments/{ref['id']}/content")
        denied_verify = _verify(client, ref["id"], "any-expected")
        for resp in (denied_content, denied_verify):
            assert resp.status_code == 403, resp.text
            assert "接口读取被拒：phase4a1" in str(resp.json().get("detail"))
            _assert_no_version_leak(resp)
            assert secret_bytes not in resp.content
        assert hash_calls == [], f"deny 时不得计算内容哈希（授权前泄漏/越权）：{hash_calls}"
        assert len(deny.effects) == 2, "两次请求都必须真的经过统一授权网关"

        # ---- approve：409 {code: pending_approval, ...} 与既有 /content 相同；同样不计算哈希 ----
        approve = FakeGateway("approve", "需要用户批准")
        ctx.authorization = approve
        hash_calls.clear()
        pending_content = client.get(f"/api/attachments/{ref['id']}/content")
        pending_verify = _verify(client, ref["id"], "any-expected")
        assert pending_content.status_code == 409, pending_content.text
        assert pending_verify.status_code == 409, pending_verify.text
        for resp in (pending_content, pending_verify):
            detail = resp.json().get("detail")
            assert isinstance(detail, dict), resp.text
            assert detail.get("code") == "pending_approval", detail
            assert detail.get("message"), detail
            assert "approval_id" in detail and "reason" in detail, detail
            _assert_no_version_leak(resp)
            assert secret_bytes not in resp.content
        assert hash_calls == [], f"approve 时同样不得计算内容哈希：{hash_calls}"

        # ---- allow：默认 /content 才计算 token；verify 同样计算并比较 ----
        allow = FakeGateway("allow")
        ctx.authorization = allow
        hash_calls.clear()
        allowed = client.get(f"/api/attachments/{ref['id']}/content")
        assert allowed.status_code == 200 and allowed.content == secret_bytes
        token = _version_header(allowed)
        assert hash_calls, "allow 之后必须按真实内容计算版本（content_sha256）"

        hash_calls.clear()
        verified = _verify(client, ref["id"], token)
        assert verified.status_code == 200, verified.text
        body = verified.json()
        assert body["ok"] is True and body["unchanged"] is True and body["content_version"] == token
        assert hash_calls, "verify allow 之后必须重新计算当前内容哈希"
        assert len(allow.effects) == 2
    finally:
        ctx.authorization = original_gateway


# ---------------------------------------------------------------------------
# 5. 缺失源 / 缺失副本 / 未知附件：verify 与 /content 相同 404/409 形状，不泄露版本
# ---------------------------------------------------------------------------


def test_missing_source_and_copy_errors_match_content_without_version_leak(client: TestClient, tmp_path: Path):
    # 源引用缺失
    source = tmp_path / "会丢的图.png"
    source.write_bytes(_png(b"gone-source"))
    ref = _source_ref(client, source)
    source.unlink()
    content_missing = client.get(f"/api/attachments/{ref['id']}/content")
    verify_missing = _verify(client, ref["id"], "anything")
    assert content_missing.status_code == 409, content_missing.text
    assert verify_missing.status_code == 409, verify_missing.text
    assert verify_missing.json() == content_missing.json(), (
        "verify 的缺源 409 必须与 /content 相同形状",
        content_missing.text,
        verify_missing.text,
    )
    _assert_no_version_leak(verify_missing)

    # 历史副本丢失
    copy_source = tmp_path / "旧副本图.png"
    copy = _legacy_copy(client, copy_source, _png(b"gone-copy"))
    Path(str(copy["stored_path"])).unlink()
    content_copy_missing = client.get(f"/api/attachments/{copy['id']}/content")
    verify_copy_missing = _verify(client, copy["id"], "anything")
    assert content_copy_missing.status_code == 409, content_copy_missing.text
    assert verify_copy_missing.status_code == 409, verify_copy_missing.text
    assert verify_copy_missing.json() == content_copy_missing.json(), (
        content_copy_missing.text,
        verify_copy_missing.text,
    )
    _assert_no_version_leak(verify_copy_missing)

    # 未知附件：404 与 /content 相同；verify 不得借 expected 探测出任何版本
    unknown = "att_phase4a1_does_not_exist"
    content_unknown = client.get(f"/api/attachments/{unknown}/content")
    verify_unknown = _verify(client, unknown, "anything")
    assert content_unknown.status_code == 404 and verify_unknown.status_code == 404
    assert verify_unknown.json() == content_unknown.json(), (content_unknown.text, verify_unknown.text)
    _assert_no_version_leak(content_unknown)
    _assert_no_version_leak(verify_unknown)


# ---------------------------------------------------------------------------
# 6. 后缀矩阵：只给内联图片 6 个后缀版本；其他（含 .tiff/.ico）永不声称有效
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("suffix", IMAGE_SUFFIXES)
def test_inline_image_suffixes_get_trusted_version(client: TestClient, tmp_path: Path, suffix: str):
    source = tmp_path / f"图片{suffix}"
    data = _png(("img-" + suffix).encode("ascii"))
    source.write_bytes(data)
    ref = _source_ref(client, source)

    resp = client.get(f"/api/attachments/{ref['id']}/content")
    assert resp.status_code == 200 and resp.content == data, (suffix, resp.status_code)
    assert resp.headers["cache-control"] == "no-store"
    assert resp.headers["x-content-type-options"] == "nosniff"
    token = _version_header(resp)
    _assert_opaque_token(token, [str(source), source.name])
    assert str(resp.headers.get("content-type", "")).startswith("image/"), (suffix, resp.headers.get("content-type"))

    verify = _verify(client, ref["id"], token)
    assert verify.status_code == 200, (suffix, verify.text)
    body = verify.json()
    assert body["ok"] is True and body["unchanged"] is True and body["content_version"] == token
    assert data not in verify.content


@pytest.mark.parametrize("suffix", NON_VERSION_SUFFIXES)
def test_non_image_or_unlisted_image_suffix_never_gets_or_claims_version(
    client: TestClient, tmp_path: Path, suffix: str
):
    source = tmp_path / f"普通文件{suffix}"
    data = _png(b"not-a-versioned-image") + b"\nplain text\n"
    source.write_bytes(data)
    ref = _source_ref(client, source)

    resp = client.get(f"/api/attachments/{ref['id']}/content")
    assert resp.status_code == 200 and resp.content == data, (suffix, resp.status_code)
    assert resp.headers.get("x-qio-content-version") is None, (
        f"非内联图片后缀 {suffix} 不得带 X-QIO-Content-Version",
        dict(resp.headers),
    )
    assert resp.headers["cache-control"] == "no-store"
    assert resp.headers["x-content-type-options"] == "nosniff"

    for expected in ("", "some-token", "x" * 64):
        verify = _verify(client, ref["id"], expected)
        assert verify.status_code == 200, (suffix, verify.text)
        assert verify.headers["cache-control"] == "no-store"
        assert verify.headers["x-content-type-options"] == "nosniff"
        body = verify.json()
        assert body["ok"] is True, (suffix, body)
        assert body["unchanged"] is False, (suffix, "非图片后缀绝不能声称 unchanged")
        assert body["content_version"] == "", (suffix, body)
        assert data not in verify.content, (suffix, "verify 不得返回内容字节")


def test_non_image_legacy_copy_also_has_no_version_header_or_claim(client: TestClient, tmp_path: Path):
    source = tmp_path / "旧文档.txt"
    data = b"plain legacy copy text\n"
    copy = _legacy_copy(client, source, data)
    resp = client.get(f"/api/attachments/{copy['id']}/content")
    assert resp.status_code == 200 and resp.content == data
    assert resp.headers.get("x-qio-content-version") is None
    verify = _verify(client, copy["id"], "")
    assert verify.status_code == 200
    body = verify.json()
    assert body["ok"] is True and body["unchanged"] is False and body["content_version"] == ""
    assert data not in verify.content


# ---------------------------------------------------------------------------
# 7. 副本（R5）：版本必须反映当下真实内容与当前 stat/identity 事实（不回退登记哈希）
# ---------------------------------------------------------------------------


def test_copy_version_reflects_current_path_stat_and_identity(client: TestClient, tmp_path: Path):
    source = tmp_path / "副本图.png"
    data = _png(b"copy-facts")
    copy = _legacy_copy(client, source, data)
    stored = Path(str(copy["stored_path"]))

    first = client.get(f"/api/attachments/{copy['id']}/content")
    assert first.status_code == 200 and first.content == data
    t1 = _version_header(first)
    stat_before = stored.stat()
    identity_before = identity_of(stored)

    # (a) 只改 mtime：实际字节哈希未变，但当前 stat 事实变了 -> token 必须变
    os.utime(stored, ns=(stat_before.st_atime_ns, stat_before.st_mtime_ns + 2_000_000_000))
    assert stored.read_bytes() == data
    second = client.get(f"/api/attachments/{copy['id']}/content")
    assert second.status_code == 200 and second.content == data
    t2 = _version_header(second)
    assert t2 != t1, "副本 token 必须反映当前路径的 mtime_ns 事实"
    mismatch = _verify(client, copy["id"], t1)
    assert mismatch.status_code == 200 and mismatch.json()["unchanged"] is False
    assert mismatch.json()["content_version"] == t2

    # (b) 用另一份相同字节的新文件替换副本，并把 mtime 恢复回原值：
    #     实际内容同、size、mtime 都相同，只有文件身份/出生时间不同 -> token 仍须变化
    replacement = tmp_path / "另一份副本.png"
    replacement.write_bytes(data)
    os.replace(replacement, stored)
    os.utime(stored, ns=(stat_before.st_atime_ns, stat_before.st_mtime_ns))
    identity_after = identity_of(stored)
    assert identity_before is not None and identity_after is not None, "测试文件系统必须能取得文件身份"
    assert identity_after.key != identity_before.key, "装置失败：替换后的文件身份应不同"
    third = client.get(f"/api/attachments/{copy['id']}/content")
    assert third.status_code == 200 and third.content == data
    t3 = _version_header(third)
    assert t3 != t1 and t3 != t2, "副本 token 必须包含当前文件身份/生命周期事实，不能只有内容哈希+size+mtime"
    matched = _verify(client, copy["id"], t3)
    assert matched.status_code == 200 and matched.json()["unchanged"] is True
    assert matched.json()["content_version"] == t3


# ---------------------------------------------------------------------------
# 8. 认证：未认证的 verify 仍是中间件 401；带 Bearer / X-QIO-Session 正常
# ---------------------------------------------------------------------------


def test_content_version_verify_requires_session_token(tmp_path: Path):
    with _build_client(tmp_path, session_token=TOKEN) as c:
        auth = {"Authorization": f"Bearer {TOKEN}"}
        source = tmp_path / "受保护版本图.png"
        data = _png(b"guard-me")
        source.write_bytes(data)
        created = c.post(
            "/api/attachments",
            json={"source_path": str(source), "source_kind": "desktop_path"},
            headers=auth,
        )
        assert created.status_code == 200, created.text
        att_id = created.json()["attachment"]["id"]
        path = f"/api/attachments/{att_id}/content"

        assert c.get(path, params={"verify": "1", "expected": "x"}).status_code == 401
        assert c.get(path).status_code == 401

        ok = c.get(path, headers=auth)
        assert ok.status_code == 200 and ok.content == data
        token = _version_header(ok)
        verified = c.get(path, params={"verify": "1", "expected": token}, headers=auth)
        assert verified.status_code == 200, verified.text
        assert verified.json()["unchanged"] is True and verified.json()["content_version"] == token
        verified_session = c.get(
            path, params={"verify": "1", "expected": token}, headers={"X-QIO-Session": TOKEN}
        )
        assert verified_session.status_code == 200 and verified_session.json()["unchanged"] is True
        # 未授权请求不得泄露版本头
        _assert_no_version_leak(c.get(path, params={"verify": "1", "expected": "x"}))


# ---------------------------------------------------------------------------
# 9. CORS：只新增 expose_headers，不放宽其它策略、不丢 no-store
# ---------------------------------------------------------------------------


def test_cors_exposes_content_version_without_loosening_policy(client: TestClient, tmp_path: Path):
    source = tmp_path / "cors图.png"
    data = _png(b"cors-data")
    source.write_bytes(data)
    ref = _source_ref(client, source)
    trusted = "http://tauri.localhost"
    url = f"/api/attachments/{ref['id']}/content"

    allowed = client.get(url, headers={"Origin": trusted})
    assert allowed.status_code == 200 and allowed.content == data
    assert allowed.headers.get("access-control-allow-origin") == trusted
    exposed = {
        item.strip().lower()
        for item in (allowed.headers.get("access-control-expose-headers") or "").split(",")
        if item.strip()
    }
    assert "x-qio-content-version" in exposed, (
        "受信来源必须能读到 X-QIO-Content-Version（access-control-expose-headers 缺失）",
        dict(allowed.headers),
    )
    assert "*" not in exposed, "expose_headers 不得变成通配"
    assert allowed.headers["cache-control"] == "no-store"
    assert allowed.headers["x-content-type-options"] == "nosniff"

    # 预检的 allow_headers / allow_methods 仍是固定白名单（没有因新增 expose 而放宽）
    preflight = client.options(
        "/api/attachments/upload",
        headers={
            "Origin": trusted,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization,content-type,x-qio-name,x-qio-topic-id",
        },
    )
    assert preflight.status_code == 200, preflight.text
    allow_headers = {
        item.strip().lower()
        for item in (preflight.headers.get("access-control-allow-headers") or "").split(",")
        if item.strip()
    }
    assert "*" not in allow_headers, allow_headers
    assert {"authorization", "content-type", "x-qio-name", "x-qio-topic-id"} <= allow_headers
    allow_methods = {
        item.strip().lower()
        for item in (preflight.headers.get("access-control-allow-methods") or "").split(",")
        if item.strip()
    }
    assert "*" not in allow_methods, allow_methods
    assert {"get", "post", "delete"} <= allow_methods, allow_methods

    # 不可信来源依旧拿不到 allow-origin / expose 许可
    hostile = client.get(url, headers={"Origin": "http://evil.example"})
    assert hostile.headers.get("access-control-allow-origin") is None, dict(hostile.headers)
    assert "*" not in str(hostile.headers.get("access-control-allow-origin") or "")
    # Starlette 的 CORSMiddleware 会在响应上带固定 expose 名单，但**没有** allow-origin 时浏览器不会把它
    # 暴露给该来源的脚本；这里要求：绝无 allow-origin 通配，且 expose 名单不是通配、只含固定头名。
    hostile_exposed = {
        item.strip().lower()
        for item in (hostile.headers.get("access-control-expose-headers") or "").split(",")
        if item.strip()
    }
    assert "*" not in hostile_exposed
    # [Phase 4A2] 固定响应头白名单精确扩展为 Content-Version + 7 个图片预览头（无通配、不含认证头）。
    assert hostile_exposed <= {
        "x-qio-content-version",
        "x-qio-preview-recipe",
        "x-qio-preview-tier",
        "x-qio-original-width",
        "x-qio-original-height",
        "x-qio-original-bytes",
        "x-qio-preview-width",
        "x-qio-preview-height",
    }
    hostile_preflight = client.options(
        "/api/attachments/upload",
        headers={
            "Origin": "http://evil.example",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization,content-type,x-qio-name",
        },
    )
    assert hostile_preflight.headers.get("access-control-allow-origin") is None, dict(hostile_preflight.headers)
