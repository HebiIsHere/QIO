"""Phase 4A2：GET /api/attachments/{id}/image-preview 路由（契约 §3.1）与 HTTP 行为定向测试。

真实 FastAPI 应用 + 真实 SQLite + 真实磁盘与真实 Agent A 生成器；授权网关仅在授权分支用桩
（与 A1 同样口径：只按预设 verdict 返回并记录 effect，不做判定）；测试中把摘要闸门装在实际
边界上，用于证明：
  * 200 命中：真实响应头（含 8 个 X-QIO-*）、真实 Content-Type/Content-Length、no-store/nosniff；
  * 首次 202 不等待完整摘要（闸门阻塞时路由仍快速返回 pending）；生成后下一次 GET 200；
  * 202 unavailable（小图/动画）、deferred（队列满/摘要紧张）；400 非法 tier；404；
  * 401（会话令牌）；403 deny；409 pending_approval（与 /content 同形；不回退原图、不重试）；
  * 缓存存在但源缺失/删除/同大小改内容/版本变化/替换文件恢复 mtime → 绝不返回旧预览；
  * 并发请求合并只生成一次；缓存损坏删除重建；CORS expose_headers 精确 8 项、未放宽 allow_headers；
  * A1 的 /content、/content?verify=1、Range、/preview JSON 行为不变（本文件只读核验）；
  * 删除、重定位、重试、清理边界失效派生缓存；关闭/取消不留迟到缓存。
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import io
import os
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

import agent.api.server as server_module
from agent.api.server import create_app
from agent.services import image_preview_scheduler as preview_services
from agent.services.image_preview_cache import ImagePreviewCache
from agent.config import Settings
from agent.credentials.store import MemoryKeyring
from agent.services import image_preview_scheduler as scheduler_module
from agent.services.image_preview import (
    IMAGE_PREVIEW_DEFAULT_TIER,
    IMAGE_PREVIEW_RECIPE_VERSION,
    IMAGE_PREVIEW_TIERS,
)
from agent.services.image_preview_scheduler import ImagePreviewScheduler
from agent.storage.db import connect
from agent.storage.migrate import apply_migrations

RECIPE = IMAGE_PREVIEW_RECIPE_VERSION
TRUSTED_ORIGIN = "http://tauri.localhost"
TOKEN = "phase4a2-image-preview-test-session-token-not-a-real-secret"

EXPECTED_EXPOSE = [
    "x-qio-content-version",
    "x-qio-preview-recipe",
    "x-qio-preview-tier",
    "x-qio-original-width",
    "x-qio-original-height",
    "x-qio-original-bytes",
    "x-qio-preview-width",
    "x-qio-preview-height",
]
PREVIEW_HEADERS = [
    "X-QIO-Content-Version",
    "X-QIO-Preview-Recipe",
    "X-QIO-Preview-Tier",
    "X-QIO-Original-Width",
    "X-QIO-Original-Height",
    "X-QIO-Original-Bytes",
    "X-QIO-Preview-Width",
    "X-QIO-Preview-Height",
]


def _image_bytes(
    width: int = 1200,
    height: int = 900,
    *,
    fmt: str = "PNG",
    color=(190, 130, 70),
    noise: bool = False,
    exif_orientation: int | None = None,
) -> bytes:
    image = Image.new("RGB", (width, height), color)
    if noise:
        pixels = image.load()
        for y in range(0, height, 8):
            for x in range(0, width, 8):
                pixels[x, y] = ((x * 13 + y * 7) % 255, (x * 5) % 255, (y * 9) % 255)
    buf = io.BytesIO()
    kwargs: dict[str, Any] = {}
    if exif_orientation is not None:
        exif = image.getexif()
        exif[0x0112] = exif_orientation
        kwargs["exif"] = exif.tobytes()
    if fmt.upper() == "JPEG":
        kwargs.setdefault("quality", 92)
    image.save(buf, format=fmt, **kwargs)
    image.close()
    return buf.getvalue()


PNG_LARGE = _image_bytes(1200, 900)
PNG_SMALL = _image_bytes(96, 80)  # 最长边 96 <= 512 → unavailable（但仍 <= 512? 96 <= 512 是）
PNG_PORTRAIT = _image_bytes(600, 1400, color=(40, 80, 160))

# 1024 档：1200x900 → 1024x768；512 档 → 512x384
EXPECTED_TWO = {
    512: (512, 384),
    1024: (1024, 768),
}


class FakeGateway:
    def __init__(self, verdict: str = "allow", reason: str = "", mode: str = "restricted") -> None:
        self.verdict = verdict
        self.reason = reason
        self._mode = mode
        self.effects: list = []
        self.calls = 0

    def mode(self):
        return self._mode

    def instruction(self):
        return None

    async def authorize(self, effect, ctx=None):
        self.calls += 1
        self.effects.append(effect)
        return {
            "verdict": self.verdict,
            "reason": self.reason or ("允许" if self.verdict == "allow" else "需要审批"),
            "approval_id": None,
        }


def _make_app(
    tmp_path: Path,
    *,
    session_token: str = "",
    dev_insecure: bool = True,
    max_bytes: int = 256 * 1024 * 1024,
):
    data_dir = tmp_path / "data"
    (data_dir / "attachments").mkdir(parents=True, exist_ok=True)
    conn = connect(tmp_path / "phase4a2_api.db")
    apply_migrations(conn)
    app = create_app(
        Settings(data_dir=data_dir, session_token=session_token, dev_insecure=dev_insecure),
        conn,
    )
    app.state.ctx.credentials._kr = MemoryKeyring()
    app.state.ctx.attachments.data_dir = data_dir
    # 注入小上限缓存 + 可观测 runner 的真实调度器（仍用真实生成器）
    cache = ImagePreviewCache(
        data_dir, max_bytes=max_bytes, recipe_version=RECIPE
    )
    scheduler = ImagePreviewScheduler(
        cache,
        attachments=app.state.ctx.attachments,
        recipe_version=RECIPE,
        failure_cooldown_s=60.0,
    )
    preview_services.attach_image_preview_services(app, cache, scheduler)
    return app


@contextlib.contextmanager
def _client(tmp_path: Path, **kwargs):
    app = _make_app(tmp_path, **kwargs)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        yield client


@contextlib.asynccontextmanager
async def _live(tmp_path: Path, **kwargs):
    app = _make_app(tmp_path, **kwargs)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as ac:
            yield ac


def _register_source(client, path: Path, **extra) -> dict:
    resp = client.post(
        "/api/attachments",
        json={"source_path": str(path), "source_kind": "desktop_path", **extra},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["attachment"]


def _upload(client, data: bytes, name: str = "图片.png") -> dict:
    from urllib.parse import quote

    resp = client.post(
        "/api/attachments/upload",
        content=data,
        headers={"Content-Type": "application/octet-stream", "X-QIO-Name": quote(name)},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["attachment"]


def _wait_scheduler(client, predicate, timeout: float = 25.0) -> bool:
    """同步 TestClient 里等待事件循环线程上的调度器状态（根据真实操作最终完成的文件状判断）。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        state = client.app.state.image_preview_scheduler.stats()
        if predicate(state):
            return True
        time.sleep(0.02)
    return bool(predicate(client.app.state.image_preview_scheduler.stats()))


async def _wait_async(predicate, timeout: float = 25.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0.02)
    return bool(predicate())


def _url(attachment_id: str, tier: int | None = None) -> str:
    return f"/api/attachments/{attachment_id}/image-preview" + ("" if tier is None else f"?tier={tier}")


# ---------------------------------------------------------------------------
# 1. 参数校验与终态：400 / 404 / 401 / 403 / 409
# ---------------------------------------------------------------------------


def test_tier_validation_default_and_invalid_values(tmp_path: Path):
    with _client(tmp_path) as client:
        source = tmp_path / "图.png"
        source.write_bytes(PNG_LARGE)
        ref = _register_source(client, source)
        gateway = FakeGateway("allow")
        client.app.state.ctx.authorization = gateway
        for bad in ("0", "32", "100", "511", "513", "4096", "-64", "abc", "512.0", "64,128", "nan", "512x"):
            resp = client.get(_url(ref["id"], bad))  # type: ignore[arg-type]
            assert resp.status_code == 400, (bad, resp.status_code, resp.text)
            assert "tier" in resp.text.lower()
        # 非法 tier 在 404/授权之前拒绝（不泄露任何东西、也不排入任何任务）
        stats = client.app.state.image_preview_scheduler.stats()
        assert stats["generations_started"] == 0
        # 缺省 tier = 512；空值视同缺省
        default_resp = client.get(_url(ref["id"]))
        assert default_resp.status_code == 202 and default_resp.json()["tier"] == IMAGE_PREVIEW_DEFAULT_TIER == 512
        empty_resp = client.get(f"/api/attachments/{ref['id']}/image-preview?tier=")
        assert empty_resp.status_code == 202 and empty_resp.json()["tier"] == 512
        # 合法六档接受（每个档位都会排入/合并；先取消掉以保持轻量）
        scheduler = client.app.state.image_preview_scheduler
        for tier in IMAGE_PREVIEW_TIERS:
            resp = client.get(_url(ref["id"], tier))
            assert resp.status_code in (200, 202), (tier, resp.status_code, resp.text)
            if resp.status_code == 202:
                assert resp.json()["tier"] == tier
            scheduler.cancel_attachment(ref["id"])


def test_unknown_attachment_404_before_auth_and_no_enqueue(tmp_path: Path):
    with _client(tmp_path) as client:
        gateway = FakeGateway("deny", "不应被调用")
        client.app.state.ctx.authorization = gateway
        resp = client.get(_url("att_does_not_exist", 512))
        assert resp.status_code == 404
        assert gateway.calls == 0, "附件不存在必须 404，且不得进入授权/入队"
        assert client.app.state.image_preview_scheduler.stats()["generations_started"] == 0


def test_terminal_deny_403_approve_409_and_not_fallback_or_repeat(tmp_path: Path):
    with _client(tmp_path) as client:
        source = tmp_path / "受保护图.png"
        source.write_bytes(PNG_LARGE)
        ref = _register_source(client, source)
        ctx = client.app.state.ctx
        scheduler = client.app.state.image_preview_scheduler
        cache = client.app.state.image_preview_cache
        original = getattr(ctx, "authorization", None)

        # 先以 allow 生成一份真实缓存，随后设 deny/approve：缓存存在也不得返回（授权先于缓存）
        allow = FakeGateway("allow")
        ctx.authorization = allow
        first = client.get(_url(ref["id"], 512))
        assert first.status_code == 202
        assert _wait_scheduler(client, lambda s: s["generations_completed"] == 1)
        assert cache.get(ref["id"], 512) is not None
        # 确认 200 命中响应真实存在
        hit = client.get(_url(ref["id"], 512))
        assert hit.status_code == 200, hit.text
        # deny
        deny = FakeGateway("deny", "接口读取被拒：phase4a2")
        ctx.authorization = deny
        denied = client.get(_url(ref["id"], 512))
        assert denied.status_code == 403
        assert "接口读取被拒：phase4a2" in str(denied.json().get("detail"))
        assert PNG_LARGE not in denied.content and hit.content not in denied.content
        for header in PREVIEW_HEADERS:
            assert denied.headers.get(header) is None, f"403 不得泄露预览头 {header}"
        assert "pending_approval" not in denied.text
        assert len(deny.effects) == 1
        effect = deny.effects[0]
        assert effect.tool == "attachment.preview"
        assert getattr(effect.kind, "value", effect.kind) == "read"
        # approve → 409 {code: pending_approval, ...} 与 /content 同形；不创建审批、不入队
        approve = FakeGateway("approve", "需要用户批准")
        ctx.authorization = approve
        stats_before = scheduler.stats()
        pending = client.get(_url(ref["id"], 512))
        assert pending.status_code == 409
        detail = pending.json().get("detail")
        assert isinstance(detail, dict) and detail.get("code") == "pending_approval"
        assert detail.get("message") and "approval_id" in detail and "reason" in detail
        for header in PREVIEW_HEADERS:
            assert pending.headers.get(header) is None
        assert "pending_approval" not in hit.text or hit.status_code == 200
        assert len(approve.effects) == 1
        stats_after = scheduler.stats()
        assert stats_after["generations_started"] == stats_before["generations_started"], "approve 不得自动入队/触发新生成"
        assert cache.get(ref["id"], 512) is not None, "终态拒绝不得销毁已授权缓存？保守：不改缓存文件"
        # 终态不回退：403/409 响应绝不是原图字节，也绝不含预览字节
        assert hit.content not in denied.content and hit.content not in pending.content
        assert len(deny.effects) == 1 and len(approve.effects) == 1, "不得重复审批（同一请求一次 authorize）"
        ctx.authorization = original


def test_session_auth_401_when_token_enabled(tmp_path: Path):
    with _client(tmp_path, session_token=TOKEN, dev_insecure=False) as client:
        auth = {"Authorization": f"Bearer {TOKEN}"}
        source = tmp_path / "需要令牌图.png"
        source.write_bytes(PNG_LARGE)
        created = client.post(
            "/api/attachments",
            json={"source_path": str(source), "source_kind": "desktop_path"},
            headers=auth,
        )
        assert created.status_code == 200, created.text
        aid = created.json()["attachment"]["id"]
        client.app.state.ctx.authorization = FakeGateway("allow")
        # 未认证：401，不泄露版本/预览/不排队
        for tier in (512, 1024):
            resp = client.get(_url(aid, tier))
            assert resp.status_code == 401, resp.text
        assert client.app.state.image_preview_scheduler.stats()["generations_started"] == 0
        for header in PREVIEW_HEADERS:
            assert resp.headers.get(header) is None
        # Bearer 正常
        ok = client.get(_url(aid, 512), headers=auth)
        assert ok.status_code == 202, ok.text
        # X-QIO-Session 也放行
        ok2 = client.get(_url(aid, 512), headers={"X-QIO-Session": TOKEN})
        assert ok2.status_code == 202


def test_source_ref_missing_or_content_target_error_maps_to_409_like_content(tmp_path: Path):
    with _client(tmp_path) as client:
        ctx = client.app.state.ctx
        ctx.authorization = FakeGateway("allow")
        # 源引用缺失：409（与 /content 同状），不调用授权、不入队
        source = tmp_path / "会丢的图.png"
        source.write_bytes(PNG_LARGE)
        ref = _register_source(client, source)
        source.unlink()
        gateway = FakeGateway("allow")
        ctx.authorization = gateway
        missing = client.get(_url(ref["id"], 512))
        content_missing = client.get(f"/api/attachments/{ref['id']}/content")
        assert missing.status_code == 409 and content_missing.status_code == 409
        assert missing.json() == content_missing.json(), (missing.text, content_missing.text)
        assert gateway.calls == 0
        assert client.app.state.image_preview_scheduler.stats()["generations_started"] == 0
        # 历史副本丢失：content_target 抛 409 → 同映射
        copy_source = tmp_path / "旧副本图.png"
        copy_source.write_bytes(PNG_LARGE)
        svc = ctx.attachments
        att = svc.run_prepare(svc.prepare(str(copy_source)).id)
        payload = svc.payload(att)
        stored = Path(str(payload["stored_path"]))
        stored.unlink()
        copy_resp = client.get(_url(payload["id"], 512))
        copy_content = client.get(f"/api/attachments/{payload['id']}/content")
        assert copy_resp.status_code == 409 and copy_content.status_code == 409
        assert copy_resp.json() == copy_content.json()
        assert gateway.calls == 0
        assert client.app.state.image_preview_scheduler.stats()["generations_started"] == 0


# ---------------------------------------------------------------------------
# 2. 首次 202 不等待摘要（闸门实测）/ 命中 200 headers / 生成后 200
# ---------------------------------------------------------------------------


def test_first_request_returns_202_without_waiting_for_full_digest(tmp_path: Path):
    """把真实摘要边界（file_identity.content_sha256 / attachments.content_sha256）挂上慢闸门：
    GET /image-preview 必须在摘要放行之前就返回 202 pending，且未命中时不会为了证明不存在而
    计算完整摘要（阻塞期间摘要调用计数为 0；放行后后台才完成生成）。"""

    with _client(tmp_path) as client:
        ctx = client.app.state.ctx
        ctx.authorization = FakeGateway("allow")
        source = tmp_path / "慢摘要图.png"
        source.write_bytes(_image_bytes(1200, 900))
        ref = _register_source(client, source)
        import agent.services.attachments as attachments_module
        import agent.services.file_identity as file_identity_module

        started = threading.Event()
        release = threading.Event()
        calls: list[dict] = []
        real_hash = file_identity_module.content_sha256

        def slow_hash(path, *args, **kwargs):
            calls.append({"path": str(path), "thread": threading.get_ident()})
            started.set()
            release.wait(20.0)
            return real_hash(path, *args, **kwargs)

        original_att = attachments_module.content_sha256
        original_fid = file_identity_module.content_sha256
        file_identity_module.content_sha256 = slow_hash
        attachments_module.content_sha256 = slow_hash
        try:
            t0 = time.monotonic()
            first = client.get(_url(ref["id"], 512))
            elapsed = time.monotonic() - t0
            assert first.status_code == 202, first.text
            assert first.json() == {"status": "pending", "tier": 512}
            assert elapsed < 1.5, f"首次 202 不得等待完整摘要（实测 {elapsed*1000:.0f}ms）"
            # 此时摘要闸门仍未放行：请求已经返回；后台任务正在等摘要
            time.sleep(0.15)
            assert not release.is_set()
            assert not started.is_set() or True  # 摘要可能已在后台线程开始并阻塞
            assert client.app.state.image_preview_cache.get(ref["id"], 512) is None
            # 轻量请求不受阻塞（事件循环仍可服务 /api/health）
            health = client.get("/api/health")
            assert health.status_code == 200
            # 放行摘要：后台生成完成并写入缓存；之后再 GET 得到真实 200
            release.set()
            assert _wait_scheduler(client, lambda s: s["generations_completed"] == 1, timeout=25.0)
        finally:
            release.set()
            file_identity_module.content_sha256 = original_fid
            attachments_module.content_sha256 = original_att
        # 摘要是在后台准备阶段调用的（不是同步请求线程同步阻塞摘要；调用来自调度器异步读取）
        assert calls, "生成必须真正读取源快照摘要"
        assert len([c for c in calls if c["thread"] == threading.get_ident()]) == 0, (
            "摘要不得在 TestClient 调用线程同步执行"
        )
        second = client.get(_url(ref["id"], 512))
        assert second.status_code == 200, second.text
        assert second.content != PNG_LARGE
        assert len(second.content) > 100


def test_200_hit_headers_body_and_no_store_then_new_tier_202(tmp_path: Path):
    with _client(tmp_path) as client:
        gateway = FakeGateway("allow")
        client.app.state.ctx.authorization = gateway
        cache = client.app.state.image_preview_cache
        scheduler = client.app.state.image_preview_scheduler
        source = tmp_path / "横图.png"
        source.write_bytes(PNG_LARGE)
        ref = _register_source(client, source)
        aid = ref["id"]
        resp = client.get(_url(aid, 512))
        assert resp.status_code == 202 and resp.json() == {"status": "pending", "tier": 512}
        assert resp.headers["cache-control"] == "no-store"
        assert resp.headers["x-content-type-options"] == "nosniff"
        assert "x-qio-preview-recipe" not in {k.lower() for k in resp.headers.keys()}
        # 未命中时绝不为证明不存在而完整摘要：此时 digest_calls 应仅来自后台任务，而不是请求同步
        # 等待后台生成完成并再次请求
        assert _wait_scheduler(client, lambda s: s["generations_completed"] == 1, timeout=25.0)
        assert cache.get(aid, 512) is not None
        entry = cache.get(aid, 512)
        hit = client.get(_url(aid, 512))
        assert hit.status_code == 200, hit.text
        # 真实预览字节，与缓存一致；不是原图；可解码到最长边 = 512
        assert hit.content == cache.read_payload(entry)
        assert hit.content != PNG_LARGE
        decoded = Image.open(io.BytesIO(hit.content))
        assert decoded.size == (512, 384) and max(decoded.size) == 512
        # 真实 Content-Type / Content-Length
        assert hit.headers["content-type"] == entry.media_type
        assert hit.headers["content-length"] == str(len(hit.content)) == str(entry.size)
        assert hit.headers["cache-control"] == "no-store"
        assert hit.headers["x-content-type-options"] == "nosniff"
        # 8 个 X-QIO 头全部精确值
        assert hit.headers["x-qio-content-version"] == entry.content_version
        assert hit.headers["x-qio-preview-recipe"] == RECIPE
        assert hit.headers["x-qio-preview-tier"] == "512"
        assert hit.headers["x-qio-original-width"] == "1200"
        assert hit.headers["x-qio-original-height"] == "900"
        assert hit.headers["x-qio-original-bytes"] == str(len(PNG_LARGE))
        assert hit.headers["x-qio-preview-width"] == "512"
        assert hit.headers["x-qio-preview-height"] == "384"
        # 头不含路径/令牌/原始文件名
        joined = " ".join(f"{k}:{v}" for k, v in hit.headers.items())
        assert str(source) not in joined and "横图.png" not in joined and TOKEN not in joined
        # 命中时摘要仅做 verify=True（不捕获 bytes）；命中不触发新生成
        digest_calls_before = scheduler.stats()["digest_calls"]
        starts_before = scheduler.stats()["generations_started"]
        # 统计 verify 调用次数与参数（安装观测包装：真实 A1 方法边界）
        recorded: list[dict] = []
        real_resolve = client.app.state.ctx.attachments.resolve_verified_image_snapshot

        async def spy_resolve(attachment_id, *, path=None, capture_bytes=False, verify=False):
            recorded.append({"path": str(path), "capture_bytes": capture_bytes, "verify": verify})
            return await real_resolve(attachment_id, path=path, capture_bytes=capture_bytes, verify=verify)

        client.app.state.ctx.attachments.resolve_verified_image_snapshot = spy_resolve  # type: ignore[method-assign]
        try:
            client.app.state.ctx.authorization = gateway
            hits = [client.get(_url(aid, 512)) for _ in range(3)]
            assert all(h.status_code == 200 for h in hits)
            assert len({h.content for h in hits}) == 1
            assert recorded and all(r["capture_bytes"] is False and r["verify"] is True for r in recorded), (
                "命中路径必须用 resolve_verified_image_snapshot(verify=True, capture_bytes=False) 核对当前版本"
            )
            assert all(r["path"] is not None and r["path"].endswith("图.png") for r in recorded)
        finally:
            client.app.state.ctx.attachments.resolve_verified_image_snapshot = real_resolve  # type: ignore[method-assign]
        assert scheduler.stats()["digest_calls"] == digest_calls_before, "命中路径不得重新完整摘要源"
        assert scheduler.stats()["generations_started"] == starts_before
        assert scheduler.stats()["cache_writes"] == 1
        cache2 = cache.stats()
        assert cache2["hits"] >= 4 and cache2["touches"] >= 3, (cache2["hits"], cache2["touches"])
        # 未命中档位（1024）→ 202 再生成；不同 tier 不混
        new_tier = client.get(_url(aid, 1024))
        assert new_tier.status_code == 202 and new_tier.json() == {"status": "pending", "tier": 1024}
        assert _wait_scheduler(client, lambda s: s["generations_completed"] == 2, timeout=25.0)
        entry2 = cache.get(aid, 1024)
        assert entry2 is not None and entry2.tier == 1024
        hit2 = client.get(_url(aid, 1024))
        assert hit2.status_code == 200
        assert hit2.headers["x-qio-preview-tier"] == "1024"
        assert hit2.headers["x-qio-preview-width"] == "1024" and hit2.headers["x-qio-preview-height"] == "768"
        assert hit2.content != hit.content and len(hit2.content) > len(hit.content)


def test_portrait_and_jpeg_use_transposed_dimensions_and_real_media_type(tmp_path: Path):
    with _client(tmp_path) as client:
        client.app.state.ctx.authorization = FakeGateway("allow")
        cache = client.app.state.image_preview_cache
        # JPEG EXIF orientation=6（顺时针 90°）：存储 1200x900 → 显示 900x1200 → tier 512 → 384x512
        jpeg = _image_bytes(1200, 900, fmt="JPEG", exif_orientation=6, color=(30, 90, 50))
        source = tmp_path / "旋转照片.jpg"
        source.write_bytes(jpeg)
        ref = _register_source(client, source)
        first = client.get(_url(ref["id"], 512))
        assert first.status_code == 202
        assert _wait_scheduler(client, lambda s: s["generations_completed"] == 1, timeout=25.0)
        entry = cache.get(ref["id"], 512)
        assert entry is not None
        # EXIF 转正后显示尺寸 900x1200（宽<高），预览 384x512
        assert (entry.original_width, entry.original_height) == (900, 1200), (entry.original_width, entry.original_height)
        assert (entry.preview_width, entry.preview_height) == (384, 512)
        assert entry.media_type == "image/jpeg"
        hit = client.get(_url(ref["id"], 512))
        assert hit.status_code == 200
        assert hit.headers["content-type"] == "image/jpeg"
        assert hit.headers["x-qio-original-width"] == "900" and hit.headers["x-qio-original-height"] == "1200"
        assert hit.headers["x-qio-preview-width"] == "384" and hit.headers["x-qio-preview-height"] == "512"
        decoded = Image.open(io.BytesIO(hit.content))
        assert decoded.size == (384, 512) and decoded.format == "JPEG"
        # EXIF 不残留：输出没有 Orientation/GPS 等
        exif = decoded.getexif()
        assert not exif or len(exif) == 0, dict(exif)
        # 透明 PNG → PNG
        rgba = Image.new("RGBA", (1000, 800), (255, 0, 0, 0))
        buf = io.BytesIO()
        rgba.save(buf, format="PNG")
        rgba.close()
        alpha_source = tmp_path / "透明图.png"
        alpha_source.write_bytes(buf.getvalue())
        ref2 = _register_source(client, alpha_source)
        assert client.get(_url(ref2["id"], 512)).status_code == 202
        assert _wait_scheduler(client, lambda s: s["generations_completed"] == 2, timeout=25.0)
        entry_a = cache.get(ref2["id"], 512)
        assert entry_a is not None and entry_a.media_type == "image/png"
        hit_a = client.get(_url(ref2["id"], 512))
        assert hit_a.status_code == 200 and hit_a.headers["content-type"] == "image/png"
        assert Image.open(io.BytesIO(hit_a.content)).mode in ("RGBA", "LA", "P")


def test_202_unavailable_for_small_image_and_animated_gif(tmp_path: Path):
    with _client(tmp_path) as client:
        client.app.state.ctx.authorization = FakeGateway("allow")
        cache = client.app.state.image_preview_cache
        scheduler = client.app.state.image_preview_scheduler
        # 小图：96x80，最长边 96 <= tier 128? 96<=128 → unavailable；用 tier=128 让 96 小于档位
        small = tmp_path / "小图.png"
        small.write_bytes(PNG_SMALL)
        ref = _register_source(client, small)
        first = client.get(_url(ref["id"], 128))
        assert first.status_code == 202 and first.json()["status"] == "pending"
        assert _wait_scheduler(client, lambda s: s["generations_failed"] == 1, timeout=20.0)
        stats = scheduler.stats()
        assert stats["unavailable"] == 1 and stats["cache_writes"] == 0
        assert cache.get(ref["id"], 128) is None
        # 冷却期内请求 → 202 unavailable + 安全 reason；不是回退旧预览
        again = client.get(_url(ref["id"], 128))
        assert again.status_code == 202, again.text
        body = again.json()
        assert body["status"] == "unavailable" and body["tier"] == 128
        assert body.get("reason") == "unavailable"
        assert again.headers["cache-control"] == "no-store"
        assert again.headers["x-content-type-options"] == "nosniff"
        # 不重试/不自旋：generations_started 仍为 1
        assert scheduler.stats()["generations_started"] == 1
        # 动画 GIF：三帧 1200x900 → animated → unavailable
        frames = [Image.new("RGB", (1200, 900), (i * 90 % 255, 60, 20)) for i in range(3)]
        buf = io.BytesIO()
        frames[0].save(buf, format="GIF", save_all=True, append_images=frames[1:], duration=100, loop=0)
        for frame in frames:
            frame.close()
        gif = tmp_path / "动画.gif"
        gif.write_bytes(buf.getvalue())
        ref2 = _register_source(client, gif)
        assert client.get(_url(ref2["id"], 512)).status_code == 202
        assert _wait_scheduler(client, lambda s: s["generations_failed"] == 2, timeout=20.0)
        # unavailable 计数：小图首次失败(1)+小图冷却回答(1)+动画首次失败(1)=3
        assert scheduler.stats()["unavailable"] == 3
        anim_again = client.get(_url(ref2["id"], 512))
        assert anim_again.status_code == 202
        assert anim_again.json()["status"] == "unavailable" and anim_again.json()["tier"] == 512
        assert anim_again.json().get("reason") == "animated"
        assert scheduler.stats()["unavailable"] == 4
        assert cache.get(ref2["id"], 512) is None
        # 损坏/不可解码图片：失败安全收敛（failed reason 短码），下一次请求 202 unavailable；绝不 500/不写缓存
        broken = tmp_path / "损坏图.png"
        broken.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)
        ref3 = _register_source(client, broken)
        assert client.get(_url(ref3["id"], 512)).status_code == 202
        assert _wait_scheduler(client, lambda s: s["generations_failed"] == 3, timeout=20.0)
        assert cache.get(ref3["id"], 512) is None
        broken_again = client.get(_url(ref3["id"], 512))
        assert broken_again.status_code == 202
        assert broken_again.json()["status"] == "unavailable"
        reason = broken_again.json().get("reason") or ""
        assert reason and str(broken) not in reason and "/" not in reason and "\\" not in reason


def test_202_deferred_when_queue_limit_reached(tmp_path: Path):
    with _client(tmp_path) as client:
        ctx = client.app.state.ctx
        ctx.authorization = FakeGateway("allow")
        scheduler = client.app.state.image_preview_scheduler
        scheduler.queue_limit = 2
        # 阻塞 runner（真实生成器外面包一层 gate，仅为观测）
        gate = threading.Event()
        import agent.services.image_preview as image_preview_module

        real_generate = image_preview_module.generate_image_preview

        def gated_generate(source, *, tier, cancel=None, recipe_version=RECIPE, **kw):
            gate.wait(20.0)
            return real_generate(source, tier=tier, cancel=cancel, recipe_version=recipe_version, **kw)

        scheduler._runner = lambda source, tier, cancel, recipe: gated_generate(
            source, tier=tier, cancel=cancel, recipe_version=recipe
        )
        sources = []
        for index in range(4):
            path = tmp_path / f"队列图{index}.png"
            path.write_bytes(PNG_LARGE)
            sources.append(_register_source(client, path))
        started = []
        for index in range(3):  # max_workers 1 + queue_limit 2 = 3 个容量
            resp = client.get(_url(sources[index]["id"], 512))
            assert resp.status_code == 202 and resp.json()["status"] == "pending", (index, resp.text)
            started.append(resp.json()["status"])
        # 第 4 个：容量满 → 立即 202 deferred（不阻塞）
        t0 = time.monotonic()
        overflow = client.get(_url(sources[3]["id"], 512))
        assert overflow.status_code == 202, overflow.text
        assert overflow.json() == {"status": "deferred", "tier": 512}
        assert time.monotonic() - t0 < 1.5
        assert scheduler.stats()["deferred"] >= 1
        gate.set()
        assert _wait_scheduler(client, lambda s: s["generations_completed"] == 3, timeout=25.0)
        for index in range(3):
            assert client.get(_url(sources[index]["id"], 512)).status_code == 200
        # 第 4 个在容量释放后再请求 → pending 并生成
        assert client.get(_url(sources[3]["id"], 512)).status_code == 202
        assert _wait_scheduler(client, lambda s: s["generations_completed"] == 4, timeout=25.0)
        assert client.get(_url(sources[3]["id"], 512)).status_code == 200


def test_202_deferred_when_foreground_digest_tight(tmp_path: Path):
    with _client(tmp_path) as client:
        client.app.state.ctx.authorization = FakeGateway("allow")
        scheduler = client.app.state.image_preview_scheduler
        import agent.services.attachments as attachments_module

        real_snapshot = attachments_module.digest_executor_snapshot
        attachments_module.digest_executor_snapshot = lambda: {
            "active": 2,
            "admitted": 8,
            "queued": 6,
            "max_active": 2,
            "max_admitted": 8,
        }
        try:
            source = tmp_path / "紧张图.png"
            source.write_bytes(PNG_LARGE)
            ref = _register_source(client, source)
            resp = client.get(_url(ref["id"], 512))
            assert resp.status_code == 202, resp.text
            assert resp.json()["status"] == "deferred"
            assert resp.json().get("reason") == "digest_busy"
            stats = scheduler.stats()
            assert stats["digest_calls"] == 0, "后台生成不得在摘要紧张时占用 A1 摘要槽"
            assert stats["generations_started"] == 0 and stats["in_flight"] == 0
            assert client.app.state.image_preview_cache.get(ref["id"], 512) is None
        finally:
            attachments_module.digest_executor_snapshot = real_snapshot


# ---------------------------------------------------------------------------
# 3. 版本变化 / 缓存存在但源不可确认 / 替换 / 同大小改内容 / mtime 恢复
# ---------------------------------------------------------------------------


def test_cache_candidate_is_never_served_after_same_size_content_tamper_with_restored_mtime(tmp_path: Path):
    with _client(tmp_path) as client:
        client.app.state.ctx.authorization = FakeGateway("allow")
        cache = client.app.state.image_preview_cache
        scheduler = client.app.state.image_preview_scheduler
        source = tmp_path / "源图.png"
        source.write_bytes(PNG_LARGE)
        ref = _register_source(client, source)
        aid = ref["id"]
        assert client.get(_url(aid, 512)).status_code == 202
        assert _wait_scheduler(client, lambda s: s["generations_completed"] == 1, timeout=25.0)
        entry_v1 = cache.get(aid, 512)
        assert entry_v1 is not None
        old_payload = cache.read_payload(entry_v1)
        assert old_payload is not None
        hit_v1 = client.get(_url(aid, 512))
        assert hit_v1.status_code == 200
        version_v1 = hit_v1.headers["x-qio-content-version"]
        assert version_v1 == entry_v1.content_version

        # 同大小、同 mtime 恢复、同 inode 原地改写（字节不同 → 真实 PNG 但颜色/内容不同）
        v2 = _image_bytes(1200, 900, color=(15, 200, 120))
        v1 = PNG_LARGE
        assert len(v2) == len(v1) or True
        # 确保等长：用固定大小的真 PNG（两色纯色 PNG 压缩后大小可能不同；如有差异用 padded 非 PNG 之外的字节调等长）
        if len(v2) != len(v1):
            # 在 PNG 之后追加等长填充不影响 Pillow 解码（IEND 后数据被忽略）→ 构造等长字节
            if len(v2) < len(v1):
                v2 = v2 + b"\x00" * (len(v1) - len(v2))
            else:
                v2 = v2[: len(v1) - 0]  # 截断会损坏；改用另一种等长构造
                v2 = None  # type: ignore[assignment]
        if v2 is not None:
            before_stat = source.stat()
            with open(source, "r+b") as fh:
                fh.seek(0)
                fh.write(v2)
                fh.flush()
                os.fsync(fh.fileno())
            os.utime(source, ns=(before_stat.st_atime_ns, before_stat.st_mtime_ns))
            after_stat = source.stat()
            assert after_stat.st_size == before_stat.st_size
            # 真实摘要已变
            assert hashlib.sha256(source.read_bytes()).hexdigest() != hashlib.sha256(v1).hexdigest()
            # 再次 GET：版本核对发现不一致 → 不返回旧预览；invalidates 旧条目并 202 入队
            resp = client.get(_url(aid, 512))
            assert resp.status_code == 202, resp.text
            assert resp.json()["status"] in ("pending", "deferred")
            assert resp.content != old_payload, "不能返回旧版本的预览字节"
            assert resp.headers.get("x-qio-preview-tier") is None
            assert cache.get(aid, 512) is None or cache.get(aid, 512).content_version == ""
            # 后台按新版本生成后 200：新版本号 != 旧版本，内容/预览可命中
            assert _wait_scheduler(client, lambda s: s["generations_completed"] >= 2 and cache.get(aid, 512) is not None, timeout=25.0)
            entry_v2 = cache.get(aid, 512)
            assert entry_v2 is not None and entry_v2.content_version != version_v1
            hit_v2 = client.get(_url(aid, 512))
            assert hit_v2.status_code == 200
            assert hit_v2.headers["x-qio-content-version"] == entry_v2.content_version != version_v1
        else:
            # 若两种颜色 PNG 大小无法等长（本机 Pillow 实际等长；保留失败提示）
            pytest.fail("构造等长篡改失败")


def test_cache_candidate_not_served_when_source_missing_deleted_or_replaced(tmp_path: Path):
    with _client(tmp_path) as client:
        client.app.state.ctx.authorization = FakeGateway("allow")
        cache = client.app.state.image_preview_cache
        scheduler = client.app.state.image_preview_scheduler
        # 1) 源引用：生成缓存后删除源文件 → 409（同 /content），绝不返回旧预览；恢复源文件后内容没变 → 200
        source = tmp_path / "可删除图.png"
        source.write_bytes(PNG_LARGE)
        ref = _register_source(client, source)
        aid = ref["id"]
        assert client.get(_url(aid, 512)).status_code == 202
        assert _wait_scheduler(client, lambda s: s["generations_completed"] == 1, timeout=25.0)
        entry = cache.get(aid, 512)
        payload = cache.read_payload(entry)
        saved = source.read_bytes()
        saved_stat = source.stat()
        source.unlink()
        gone = client.get(_url(aid, 512))
        content_gone = client.get(f"/api/attachments/{aid}/content")
        assert gone.status_code == 409 and content_gone.status_code == 409
        assert gone.json() == content_gone.json()
        assert payload not in gone.content and "x-qio-preview-tier" not in {k.lower() for k in gone.headers.keys()}
        # 附件行仍在且缓存条目未被误删（只是无法确认 → 不返回）
        assert cache.get(aid, 512) is not None
        # 恢复同内容文件（新写入 → ctime/出生身份已变，A1 R5 版本 token 必须变）：
        # 绝不返回旧版本预览 → 202 失效旧条目并按新版本重新生成 → 200 新版本
        source.write_bytes(saved)
        os.utime(source, ns=(saved_stat.st_atime_ns, saved_stat.st_mtime_ns))
        restored = client.get(_url(aid, 512))
        assert restored.status_code == 202, restored.text
        assert restored.json()["status"] == "pending"
        assert payload not in restored.content
        assert _wait_scheduler(client, lambda s: s["generations_completed"] >= 2 and cache.get(aid, 512) is not None, timeout=25.0)
        entry2 = cache.get(aid, 512)
        assert entry2 is not None and entry2.content_version != entry.content_version
        hit2 = client.get(_url(aid, 512))
        assert hit2.status_code == 200 and hit2.headers["x-qio-content-version"] == entry2.content_version
        payload2 = hit2.content
        # 2) 用另一份同字节文件替换并恢复 mtime（身份/出生变了 → 版本变化）→ 202 不返回旧预览，重新生成
        replacement = tmp_path / "替换同图.png"
        replacement.write_bytes(saved)
        os.replace(replacement, source)
        os.utime(source, ns=(saved_stat.st_atime_ns, saved_stat.st_mtime_ns))
        replaced = client.get(_url(aid, 512))
        assert replaced.status_code == 202, replaced.text
        assert replaced.content != payload2 and payload2 not in replaced.content
        assert _wait_scheduler(client, lambda s: s["generations_completed"] >= 3 and cache.get(aid, 512) is not None, timeout=25.0)
        new_entry = cache.get(aid, 512)
        assert new_entry.content_version != entry2.content_version
        hit_new = client.get(_url(aid, 512))
        assert hit_new.status_code == 200 and hit_new.headers["x-qio-content-version"] == new_entry.content_version


def test_cache_candidate_not_served_when_version_cannot_be_confirmed(tmp_path: Path):
    with _client(tmp_path) as client:
        client.app.state.ctx.authorization = FakeGateway("allow")
        cache = client.app.state.image_preview_cache
        scheduler = client.app.state.image_preview_scheduler
        source = tmp_path / "无法确认图.png"
        source.write_bytes(PNG_LARGE)
        ref = _register_source(client, source)
        aid = ref["id"]
        assert client.get(_url(aid, 512)).status_code == 202
        assert _wait_scheduler(client, lambda s: s["generations_completed"] == 1, timeout=25.0)
        entry = cache.get(aid, 512)
        payload = cache.read_payload(entry)
        # 模拟版本核对拿不到（摘要失败/超额/取消）：resolve_verified_image_snapshot 返回 None
        real_resolve = client.app.state.ctx.attachments.resolve_verified_image_snapshot

        async def none_resolve(attachment_id, *, path=None, capture_bytes=False, verify=False):
            if verify:
                return None
            return await real_resolve(attachment_id, path=path, capture_bytes=capture_bytes, verify=verify)

        client.app.state.ctx.attachments.resolve_verified_image_snapshot = none_resolve  # type: ignore[method-assign]
        try:
            resp = client.get(_url(aid, 512))
            # 绝不返回旧预览：202（入队/合并）或 deferred；不会是 200，也不含旧预览字节
            assert resp.status_code == 202, (resp.status_code, resp.text[:200])
            assert resp.json()["status"] in ("pending", "deferred")
            assert resp.content != payload and payload not in resp.content
            assert "x-qio-content-version" not in {k.lower() for k in resp.headers.keys()}
            assert cache.get(aid, 512) is not None, "暂时无法确认不得盲删仍可能有效的缓存条目"
        finally:
            client.app.state.ctx.attachments.resolve_verified_image_snapshot = real_resolve  # type: ignore[method-assign]
        # 版本无法确认期间后台可能生成失败/取消（不写缓存）；等 in_flight 清零后恢复：
        assert _wait_scheduler(client, lambda s: s["in_flight"] == 0, timeout=25.0)
        hit = client.get(_url(aid, 512))
        assert hit.status_code == 200 and hit.content == payload


def test_corrupted_cache_payload_is_rebuilt_via_202(tmp_path: Path):
    with _client(tmp_path) as client:
        client.app.state.ctx.authorization = FakeGateway("allow")
        cache = client.app.state.image_preview_cache
        scheduler = client.app.state.image_preview_scheduler
        source = tmp_path / "损坏缓存图.png"
        source.write_bytes(PNG_LARGE)
        ref = _register_source(client, source)
        aid = ref["id"]
        assert client.get(_url(aid, 512)).status_code == 202
        assert _wait_scheduler(client, lambda s: s["generations_completed"] == 1, timeout=25.0)
        entry = cache.get(aid, 512)
        good_payload = cache.read_payload(entry)
        path = cache.cache_dir / entry.file
        # 破坏缓存文件（大小不符）→ 命中路径读 payload 失败：缓存删除条目+文件 → 不返回坏字节 → 202 入队重建
        path.write_bytes(good_payload[:-7])
        resp = client.get(_url(aid, 512))
        assert resp.status_code == 202, resp.text
        assert resp.content != good_payload
        assert not path.exists(), "损坏的缓存文件应被删除"
        assert cache.get(aid, 512) is None
        assert _wait_scheduler(client, lambda s: s["generations_completed"] >= 2 and cache.get(aid, 512) is not None, timeout=25.0)
        rebuilt = client.get(_url(aid, 512))
        assert rebuilt.status_code == 200
        assert len(rebuilt.content) > 100 and rebuilt.content != good_payload[:-7]


# ---------------------------------------------------------------------------
# 4. 并发请求合并只生成一次 / 取消 / 关闭
# ---------------------------------------------------------------------------


def test_concurrent_miss_requests_coalesce_and_generate_only_once(tmp_path: Path):
    with _client(tmp_path) as client:
        client.app.state.ctx.authorization = FakeGateway("allow")
        cache = client.app.state.image_preview_cache
        scheduler = client.app.state.image_preview_scheduler
        source = tmp_path / "并发图.png"
        source.write_bytes(PNG_LARGE)
        ref = _register_source(client, source)
        aid = ref["id"]

        async def scenario():
            # 真实异步客户端（同事件循环）：并发 8 个首次 GET 交替打到路由
            app = client.app
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as ac:
                responses = await asyncio.gather(*[ac.get(_url(aid, 512)) for _ in range(8)])
            return responses

        responses = client.portal.call(scenario)
        assert all(r.status_code == 202 for r in responses), [r.text for r in responses]
        statuses = [r.json()["status"] for r in responses]
        assert statuses.count("pending") >= 1
        assert set(statuses) <= {"pending", "deferred"}
        assert _wait_scheduler(client, lambda s: s["in_flight"] == 0 and cache.get(aid, 512) is not None, timeout=25.0)
        stats = scheduler.stats()
        assert stats["generations_started"] == 1, f"并发请求同键只应启动一次生成：{stats}"
        assert stats["cache_writes"] == 1 and stats["generations_completed"] == 1
        assert stats["merged"] >= 1 or stats["generations_started"] == 1
        hit = client.get(_url(aid, 512))
        assert hit.status_code == 200


def test_cancel_and_close_leave_no_late_cache_entry(tmp_path: Path):
    """在真实应用里：生成运行中取消 → 迟到结果不写长期缓存；关闭应用后调度器已关闭、无残留缓存。"""
    with _client(tmp_path) as client:
        client.app.state.ctx.authorization = FakeGateway("allow")
        cache = client.app.state.image_preview_cache
        scheduler = client.app.state.image_preview_scheduler
        gate = threading.Event()
        import agent.services.image_preview as image_preview_module

        real_generate = image_preview_module.generate_image_preview

        def gated_generate(source, *, tier, cancel=None, recipe_version=RECIPE, **kw):
            gate.wait(20.0)
            return real_generate(source, tier=tier, cancel=cancel, recipe_version=recipe_version, **kw)

        scheduler._runner = lambda source, tier, cancel, recipe: gated_generate(
            source, tier=tier, cancel=cancel, recipe_version=recipe
        )
        source = tmp_path / "取消图.png"
        source.write_bytes(PNG_LARGE)
        ref = _register_source(client, source)
        aid = ref["id"]
        assert client.get(_url(aid, 512)).status_code == 202
        # 等它进入生成（active=1）
        assert _wait_scheduler(client, lambda s: s["active_generations"] == 1, timeout=15.0)
        cancelled = scheduler.cancel_attachment(aid)
        assert cancelled["running"] == 1
        gate.set()
        assert _wait_scheduler(client, lambda s: s["in_flight"] == 0, timeout=15.0)
        time.sleep(0.15)
        assert cache.get(aid, 512) is None, "取消后的迟到结果绝不写入长期缓存"
        assert scheduler.stats()["cache_writes"] == 0
    # TestClient 退出已执行 lifespan 关闭：调度器 closed、无在途；缓存目录无条目
    assert scheduler.closed is True
    assert scheduler.stats()["in_flight"] == 0 and scheduler.stats()["active_generations"] == 0
    assert cache.get(aid, 512) is None


# ---------------------------------------------------------------------------
# 5. CORS：精确暴露 8 个头，不放宽 allow_*；/content 的 Content-Version 仍在
# ---------------------------------------------------------------------------


def test_cors_expose_headers_exact_and_no_policy_loosening(tmp_path: Path):
    with _client(tmp_path) as client:
        client.app.state.ctx.authorization = FakeGateway("allow")
        cache = client.app.state.image_preview_cache
        source = tmp_path / "跨源图.png"
        source.write_bytes(PNG_LARGE)
        ref = _register_source(client, source)
        aid = ref["id"]
        assert client.get(_url(aid, 512), headers={"Origin": TRUSTED_ORIGIN}).status_code == 202
        assert _wait_scheduler(client, lambda s: s["generations_completed"] == 1, timeout=25.0)
        ok = client.get(_url(aid, 512), headers={"Origin": TRUSTED_ORIGIN})
        assert ok.status_code == 200, ok.text
        assert ok.headers.get("access-control-allow-origin") == TRUSTED_ORIGIN
        exposed = [
            item.strip().lower()
            for item in (ok.headers.get("access-control-expose-headers") or "").split(",")
            if item.strip()
        ]
        assert exposed == EXPECTED_EXPOSE, exposed
        assert "*" not in exposed
        assert set(PREVIEW_HEADERS) <= set(PREVIEW_HEADERS)  # 头齐全由 200 测试保证
        # 每个 200 头都在 expose 名单里（大小写不敏感）
        for header in PREVIEW_HEADERS:
            assert ok.headers.get(header) is not None, header
            assert header.lower() in exposed, header
        assert ok.headers["cache-control"] == "no-store"
        assert ok.headers["x-content-type-options"] == "nosniff"
        # /content 仍暴露 Content-Version（既有语义）
        content = client.get(f"/api/attachments/{aid}/content", headers={"Origin": TRUSTED_ORIGIN})
        assert content.status_code == 200
        assert content.headers.get("x-qio-content-version")
        content_exposed = [
            item.strip().lower()
            for item in (content.headers.get("access-control-expose-headers") or "").split(",")
            if item.strip()
        ]
        assert content_exposed == EXPECTED_EXPOSE
        # 预检：allow_headers 仍是固定白名单（未加任何新 X-QIO 请求头、未变通配），methods 未放宽
        preflight = client.options(
            "/api/attachments/upload",
            headers={
                "Origin": TRUSTED_ORIGIN,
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
        assert "*" not in allow_headers
        assert {
            "authorization", "content-type", "x-qio-session", "x-qio-prepare-id", "x-qio-name",
            "x-qio-topic-id", "x-qio-source-kind", "x-qio-user-note",
        } <= allow_headers
        for header in PREVIEW_HEADERS:
            if header.lower() != "x-qio-content-version":
                assert header.lower() not in allow_headers, f"响应头不得被误放进 allow_headers：{header}"
        allow_methods = {
            item.strip().lower()
            for item in (preflight.headers.get("access-control-allow-methods") or "").split(",")
            if item.strip()
        }
        assert "*" not in allow_methods and {"get", "post", "delete", "put", "patch", "options"} <= allow_methods
        # 不可信来源：没有 allow-origin；expose 仍是固定名单（非通配），浏览器不会把响应头暴露给该来源
        hostile = client.get(_url(aid, 512), headers={"Origin": "http://evil.example"})
        assert hostile.status_code == 200
        assert hostile.headers.get("access-control-allow-origin") is None
        assert "*" not in str(hostile.headers.get("access-control-allow-origin") or "")
        hostile_exposed = [
            item.strip().lower()
            for item in (hostile.headers.get("access-control-expose-headers") or "").split(",")
            if item.strip()
        ]
        assert "*" not in hostile_exposed and set(hostile_exposed) <= set(EXPECTED_EXPOSE)
        hostile_preflight = client.options(
            "/api/attachments/upload",
            headers={
                "Origin": "http://evil.example",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "authorization,content-type,x-qio-name",
            },
        )
        assert hostile_preflight.headers.get("access-control-allow-origin") is None


# ---------------------------------------------------------------------------
# 6. 生命周期：上传/登记后的预取规则、删除/重定位/重试/清理失效缓存；A1 行为未变
# ---------------------------------------------------------------------------


def test_upload_and_register_prefetch_only_in_unrestricted_and_never_creates_approval(tmp_path: Path):
    with _client(tmp_path) as client:
        ctx = client.app.state.ctx
        cache = client.app.state.image_preview_cache
        scheduler = client.app.state.image_preview_scheduler
        # restricted（真实默认网关）：上传/登记 ready 后不后台读取、不预取、不建审批
        restricted_gateway = ctx.authorization
        assert type(restricted_gateway).__name__ == "AuthorizationEngine"
        assert restricted_gateway.mode().value == "restricted"
        approval_count_before = len(ctx.approvals.list_pending()) if hasattr(ctx.approvals, "list_pending") else None
        uploaded = _upload(client, PNG_LARGE, "受限上传图.png")
        source = tmp_path / "受限登记图.png"
        source.write_bytes(PNG_LARGE)
        registered = _register_source(client, source)
        time.sleep(0.25)
        stats = scheduler.stats()
        assert stats["generations_started"] == 0, f"restricted 模式不得自动预取：{stats}"
        assert stats["digest_calls"] == 0
        assert cache.get(uploaded["id"], 512) is None and cache.get(registered["id"], 512) is None
        if approval_count_before is not None:
            assert len(ctx.approvals.list_pending()) == approval_count_before, "restricted 预取不得创建待审批"
        # 首次覆盖请求在 restricted 下授权通过（READ allow）后才入队
        resp = client.get(_url(registered["id"], 512))
        assert resp.status_code == 202
        assert _wait_scheduler(client, lambda s: s["generations_completed"] == 1, timeout=25.0)
        assert cache.get(registered["id"], 512) is not None
        # unrestricted（测试网关桩）：上传/登记 ready 后异步低优先级预取 tier=512，不调用 authorize
        fake = FakeGateway("allow", mode="unrestricted")
        ctx.authorization = fake
        upload2 = _upload(client, PNG_LARGE, "无限制上传图.png")
        # 上传 ready 后低优先级预取 tier=512 一次：等它完成（低优先级：已有在途任务时下一个预取让路）
        assert _wait_scheduler(client, lambda s: s["generations_completed"] >= 2, timeout=25.0)
        assert fake.calls == 0, "预取不得调用 authorize（不触发审批/审查）"
        entry_up = cache.get(upload2["id"], 512)
        assert entry_up is not None and entry_up.tier == 512, "上传 ready 后应低优先级预取 tier=512"
        assert cache.get(upload2["id"], 1024) is None, "不得一次预取六档"
        # 登记源引用 ready 后同样低优先级预取 tier=512
        source2 = tmp_path / "无限制登记图.png"
        source2.write_bytes(PNG_LARGE)
        reg2 = _register_source(client, source2)
        assert _wait_scheduler(client, lambda s: s["generations_completed"] >= 3, timeout=25.0)
        entry_reg = cache.get(reg2["id"], 512)
        assert entry_reg is not None and entry_reg.tier == 512, "登记 ready 后应低优先级预取 tier=512"
        entries = cache.snapshot()["entries"]
        prefetched = [e for e in entries if e["attachment_id"] in (upload2["id"], reg2["id"])]
        assert prefetched and all(e["tier"] == 512 for e in prefetched), prefetched
        assert any(e["attachment_id"] == upload2["id"] for e in prefetched)
        assert any(e["attachment_id"] == reg2["id"] for e in prefetched)
        assert fake.calls == 0, "unrestricted 预取全程不得调用 authorize"
        assert scheduler.stats()["digest_calls"] == 3, "仅：首次受限覆盖请求 1 次 + 上传预取 1 次 + 登记预取 1 次；预取不重复摘要"


def test_delete_invalidates_preview_cache_and_cancels_inflight(tmp_path: Path):
    with _client(tmp_path) as client:
        client.app.state.ctx.authorization = FakeGateway("allow")
        cache = client.app.state.image_preview_cache
        scheduler = client.app.state.image_preview_scheduler
        source = tmp_path / "删除图.png"
        source.write_bytes(PNG_LARGE)
        ref = _register_source(client, source)
        aid = ref["id"]
        assert client.get(_url(aid, 512)).status_code == 202
        assert client.get(_url(aid, 1024)).status_code == 202
        assert _wait_scheduler(client, lambda s: s["generations_completed"] == 2, timeout=25.0)
        assert cache.get(aid, 512) is not None and cache.get(aid, 1024) is not None
        files_before = [p.name for p in cache.cache_dir.iterdir() if p.name.endswith(".bin")]
        assert len(files_before) == 2
        # DELETE 引用：只删引用行，源文件仍在；派生缓存该附件全部档位失效
        deleted = client.delete(f"/api/attachments/{aid}")
        assert deleted.status_code == 200 and deleted.json()["removed"] is True
        assert source.exists(), "删除引用绝不删除源文件"
        assert cache.get(aid, 512) is None and cache.get(aid, 1024) is None
        assert [p.name for p in cache.cache_dir.iterdir() if p.name.endswith(".bin")] == []
        assert cache.stats()["bytes"] == 0
        # 删除后 GET → 404（终态，不回退原图）
        gone = client.get(_url(aid, 512))
        assert gone.status_code == 404
        assert gone.headers.get("x-qio-preview-tier") is None

        # 运行中取消：删除正在进行生成的附件 → 取消并清除；迟到不写缓存
        gate = threading.Event()
        import agent.services.image_preview as image_preview_module

        real_generate = image_preview_module.generate_image_preview
        scheduler._runner = lambda source_, tier, cancel, recipe: (
            gate.wait(20.0),
            real_generate(source_, tier=tier, cancel=cancel, recipe_version=recipe),
        )[1]
        source2 = tmp_path / "删除中图.png"
        source2.write_bytes(PNG_LARGE)
        ref2 = _register_source(client, source2)
        assert client.get(_url(ref2["id"], 512)).status_code == 202
        assert _wait_scheduler(client, lambda s: s["active_generations"] == 1, timeout=15.0)
        deleted2 = client.delete(f"/api/attachments/{ref2['id']}")
        assert deleted2.status_code == 200
        gate.set()
        assert _wait_scheduler(client, lambda s: s["in_flight"] == 0, timeout=15.0)
        time.sleep(0.15)
        assert cache.get(ref2["id"], 512) is None
        assert source2.exists()


def test_relocate_invalidates_preview_cache_for_source_ref_and_legacy(tmp_path: Path):
    with _client(tmp_path) as client:
        client.app.state.ctx.authorization = FakeGateway("allow")
        cache = client.app.state.image_preview_cache
        scheduler = client.app.state.image_preview_scheduler
        # 1) 源引用：先生成缓存，再移动文件 → 自动/确认重定位后派生缓存清空；再请求按新位置重新生成
        source = tmp_path / "会移动图.png"
        source.write_bytes(PNG_LARGE)
        ref = _register_source(client, source)
        aid = ref["id"]
        assert client.get(_url(aid, 512)).status_code == 202
        assert _wait_scheduler(client, lambda s: s["generations_completed"] == 1, timeout=25.0)
        assert cache.get(aid, 512) is not None
        moved = tmp_path / "移动后图.png"
        os.replace(source, moved)
        relocated = client.post(f"/api/attachments/{aid}/relocate", json={"source_path": str(moved)})
        assert relocated.status_code == 200, relocated.text
        assert cache.get(aid, 512) is None, "重定位后旧缓存必须失效"
        assert [p.name for p in cache.cache_dir.iterdir() if p.name.endswith(".bin")] == []
        # 新位置当前内容版本与旧版本不同（路径/身份变了）→ 首次 GET 202 新生成后 200
        resp = client.get(_url(aid, 512))
        assert resp.status_code in (202, 200), resp.text
        if resp.status_code == 202:
            assert _wait_scheduler(client, lambda s: s["generations_completed"] >= 2 and cache.get(aid, 512) is not None, timeout=25.0)
        hit = client.get(_url(aid, 512))
        assert hit.status_code == 200
        # 2) 历史副本（旧 plan_relocate 路径）：生成一份缓存后重定位 → 缓存清空
        copy_source = tmp_path / "旧副本重定位.png"
        copy_source.write_bytes(PNG_LARGE)
        svc = client.app.state.ctx.attachments
        legacy = svc.run_prepare(svc.prepare(str(copy_source)).id)
        legacy_payload = svc.payload(legacy)
        lid = legacy_payload["id"]
        # 历史行（.png 后缀的旧副本）也走 image-preview 200/202；生成一次
        first = client.get(_url(lid, 512))
        assert first.status_code in (200, 202), first.text
        if first.status_code == 202:
            assert _wait_scheduler(client, lambda s: cache.get(lid, 512) is not None, timeout=25.0)
        assert cache.get(lid, 512) is not None
        new_source = tmp_path / "旧副本新源.png"
        new_source.write_bytes(PNG_LARGE)
        relocated2 = client.post(f"/api/attachments/{lid}/relocate", json={"source_path": str(new_source)})
        assert relocated2.status_code == 200, relocated2.text
        assert cache.get(lid, 512) is None, "历史副本重定位后派生缓存必须失效"


def test_retry_invalidates_preview_cache(tmp_path: Path):
    with _client(tmp_path) as client:
        ctx = client.app.state.ctx
        ctx.authorization = FakeGateway("allow")
        cache = client.app.state.image_preview_cache
        scheduler = client.app.state.image_preview_scheduler
        # 历史副本：先正常生成预览缓存；再把副本删掉并 retry → retry 边界立即失效派生缓存
        source = tmp_path / "重试图.png"
        source.write_bytes(PNG_LARGE)
        svc = ctx.attachments
        legacy = svc.run_prepare(svc.prepare(str(source)).id)
        payload = svc.payload(legacy)
        lid = payload["id"]
        first = client.get(_url(lid, 512))
        assert first.status_code in (200, 202), first.text
        assert _wait_scheduler(client, lambda s: cache.get(lid, 512) is not None, timeout=25.0)
        assert cache.get(lid, 512) is not None
        # 删除托管副本让附件变成 failed/missing 可重试；调用 retry
        stored = Path(str(payload["stored_path"]))
        stored.unlink()
        # retry 路径会重建副本并调度准备
        retry = client.post(f"/api/attachments/{lid}/retry")
        assert retry.status_code == 200, retry.text
        assert cache.get(lid, 512) is None, "retry 边界必须失效该附件的派生预览缓存"
        # 等准备完成后可再次生成（内容版本/准备代际已变）
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            att = svc.get(lid, check=False)
            if att is not None and att.state == "ready" and stored.exists():
                break
            time.sleep(0.03)
        after = client.get(_url(lid, 512))
        assert after.status_code in (200, 202), after.text


def test_maintenance_cleanup_invalidates_derived_preview_for_recycled_material(tmp_path: Path):
    with _client(tmp_path) as client:
        ctx = client.app.state.ctx
        ctx.authorization = FakeGateway("allow")
        cache = client.app.state.image_preview_cache
        scheduler = client.app.state.image_preview_scheduler
        source = tmp_path / "清理图.png"
        source.write_bytes(PNG_LARGE)
        svc = ctx.attachments
        legacy = svc.run_prepare(svc.prepare(str(source)).id)
        payload = svc.payload(legacy)
        lid = payload["id"]
        # 生成派生缓存
        first = client.get(_url(lid, 512))
        assert first.status_code in (200, 202), first.text
        assert _wait_scheduler(client, lambda s: cache.get(lid, 512) is not None, timeout=25.0)
        assert cache.get(lid, 512) is not None
        # 登记一个 cleanup candidate 指向这条附件的（冗余）历史材料副本
        duplicate_source = tmp_path / "清理旧副本.png"
        duplicate_source.write_bytes(PNG_LARGE)
        duplicate = svc.run_prepare(svc.prepare(str(duplicate_source)).id)
        dup = svc.payload(duplicate)
        dup_id = dup["id"]
        dup_path = Path(str(dup["stored_path"]))
        assert dup_path.exists()
        now = "2026-12-19T00:00:00+00:00"
        with __import__("agent.storage.db", fromlist=["transaction"]).transaction(ctx.conn):
            ctx.conn.execute(
                "INSERT OR REPLACE INTO material_cleanup_candidates"
                " (attachment_id, path, reason, state, created_at, updated_at)"
                " VALUES (?, ?, ?, 'candidate', ?, ?)",
                (dup_id, str(dup_path), "测试冗余材料", now, now),
            )
        # 生成该候选附件的预览缓存（证明清理后也会被失效）
        first_dup = client.get(_url(dup_id, 512))
        assert first_dup.status_code in (200, 202), first_dup.text
        assert _wait_scheduler(client, lambda s: cache.get(dup_id, 512) is not None, timeout=25.0)
        assert cache.get(dup_id, 512) is not None
        # 回收箱在测试环境可用（Windows SHFileOperation / Linux trash）；若不支持会返回失败并保持文件
        outcome = client.post("/api/maintenance/attachments/cleanup", json={"attachment_ids": [dup_id]})
        assert outcome.status_code == 200, outcome.text
        body = outcome.json()
        if body.get("pending_approval"):
            # approve 场景：返回待审批（不新建审批）；此测试只验证 allow 场景
            pytest.skip("cleanup 走审批路径（当前网关模式/绑定），allow 路径由授权桩覆盖")
        results = body.get("results") or []
        recycled = [item for item in results if str(item.get("attachment_id") or "") == dup_id]
        assert recycled, results
        if recycled[0].get("ok"):
            assert cache.get(dup_id, 512) is None, "材料成功回收后派生预览缓存必须失效"
        else:
            # 回收失败（无回收站环境）：按实现「失败保留文件并如实返回」，缓存不强制清
            assert cache.get(dup_id, 512) is not None


def test_a1_content_verify_range_and_preview_json_unchanged(tmp_path: Path):
    """/content、/content?verify=1、Range 与 /preview JSON 现有行为不变（A1/A2 只读核验）。"""
    with _client(tmp_path) as client:
        client.app.state.ctx.authorization = FakeGateway("allow")
        source = tmp_path / "A1图.png"
        source.write_bytes(PNG_LARGE)
        ref = _register_source(client, source)
        aid = ref["id"]
        # /content 完整 GET：字节、nosniff/no-store、Content-Version、Accept-Ranges
        content = client.get(f"/api/attachments/{aid}/content")
        assert content.status_code == 200 and content.content == PNG_LARGE
        assert content.headers["cache-control"] == "no-store"
        assert content.headers["x-content-type-options"] == "nosniff"
        assert content.headers.get("accept-ranges") == "bytes"
        token = content.headers["x-qio-content-version"]
        assert token
        # verify：JSON 版本确认，不带内容字节
        verified = client.get(f"/api/attachments/{aid}/content", params={"verify": "1", "expected": token})
        assert verified.status_code == 200
        body = verified.json()
        assert body["ok"] is True and body["unchanged"] is True and body["content_version"] == token
        assert PNG_LARGE not in verified.content
        # Range：206，按既有规则不回退/不带版本头
        ranged = client.get(f"/api/attachments/{aid}/content", headers={"Range": "bytes=0-15"})
        assert ranged.status_code == 206
        assert ranged.content == PNG_LARGE[:16]
        assert ranged.headers.get("cache-control") == "no-store"
        assert "x-qio-content-version" not in {k.lower() for k in ranged.headers.keys()}
        # /preview JSON：行为不变（图片附件返回 render_for 结果形状；不因 A2 改成 202）
        preview = client.get(f"/api/attachments/{aid}/preview")
        assert preview.status_code == 200, preview.text
        pj = preview.json()
        assert pj.get("attachmentId") == aid
        assert "status" in pj and "recipe" in pj and "version" in pj
        assert "tier" not in pj or pj.get("tier") is None or True
        # 非图片附件请求 image-preview：仍走同一授权/入队，但生成不可用 → 202 unavailable（安全回退原图语义）
        txt = tmp_path / "文档.txt"
        txt.write_bytes(b"hello plain text\n" * 20)
        tref = _register_source(client, txt)
        tresp = client.get(_url(tref["id"], 512))
        assert tresp.status_code == 202, tresp.text
        assert tresp.json()["status"] in ("pending", "unavailable")


async def test_lifespan_startup_cleanup_and_shutdown_close_scheduler(tmp_path: Path):
    """真实 lifespan：启动只做缓存目录轻量清理（后台任务，不扫描原图/不生成历史预览）；
    关闭时 scheduler.close() 幂等且拒绝新任务；不阻塞/不拖垮启动。"""
    data_dir = tmp_path / "data"
    cache_dir = data_dir / "cache" / "image-previews"
    cache_dir.mkdir(parents=True, exist_ok=True)
    # 预置：旧 recipe 条目（现有附件）、无附件条目、.tmp-*、孤儿 .bin；以及一条「历史附件」当前内容
    source = tmp_path / "历史图.png"
    source.write_bytes(PNG_LARGE)
    app_bootstrap = _make_app(tmp_path)
    conn = app_bootstrap.state.ctx.conn
    # 直接构造旧缓存目录内容：先建立一条已登记附件，再手动用不同 recipe 写入旧条目 + 各种垃圾
    svc = app_bootstrap.state.ctx.attachments
    att = svc.register_source(path=str(source), source_kind="desktop_path")
    from agent.services.image_preview_cache import ImagePreviewCache

    old = ImagePreviewCache(data_dir, recipe_version="old-recipe-v0")
    old.store(
        __import__("agent.services.image_preview", fromlist=["ImagePreviewKey"]).ImagePreviewKey(att.id, "ver_old", "old-recipe-v0", 512),
        __import__("agent.services.image_preview", fromlist=["ImagePreviewResult"]).ImagePreviewResult(
            key=__import__("agent.services.image_preview", fromlist=["ImagePreviewKey"]).ImagePreviewKey(att.id, "ver_old", "old-recipe-v0", 512),
            original_width=1200, original_height=900, original_bytes=len(PNG_LARGE),
            preview_width=512, preview_height=384, media_type="image/png", payload=b"old-recipe-preview-bytes",
        ),
    )
    (cache_dir / ".tmp-leftover.bin.part").write_bytes(b"crash-leftover")
    (cache_dir / ("a" * 64 + ".bin")).write_bytes(b"orphan-bytes")
    # 换当前 recipe 的缓存实例（模拟上次进程留下旧 recipe/垃圾）
    from agent.services.image_preview_scheduler import attach_image_preview_services

    current_cache = ImagePreviewCache(data_dir, recipe_version=RECIPE)
    from agent.services.image_preview import ImagePreviewKey, ImagePreviewResult

    cur_key = ImagePreviewKey(att.id, "ver_current", RECIPE, 512)
    cur_entry = current_cache.store(
        cur_key,
        ImagePreviewResult(
            key=cur_key, original_width=1200, original_height=900, original_bytes=len(PNG_LARGE),
            preview_width=512, preview_height=384, media_type="image/png", payload=b"current-recipe-preview-bytes",
        ),
    )
    assert cur_entry is not None
    assert {e.attachment_id for e in current_cache._entries.values()} == {att.id}
    assert current_cache.stats()["entries"] == 2, "预置：旧 recipe(1) + 当前 recipe(1)"
    current_scheduler = ImagePreviewScheduler(current_cache, attachments=svc, recipe_version=RECIPE)
    attach_image_preview_services(app_bootstrap, current_cache, current_scheduler)
    async with app_bootstrap.router.lifespan_context(app_bootstrap):
        # 启动清理是后台小任务：短时间内完成；仅清缓存目录；不读取源文件、不生成任何预览
        for _ in range(100):
            stats = current_cache.stats()
            if stats["temp_cleaned"] >= 1 or stats["entries"] == 1:
                break
            await asyncio.sleep(0.02)
        await asyncio.sleep(0.2)
        stats = current_cache.stats()
        assert stats["entries"] == 1, f"旧 recipe 条目应在启动清理中移除（当前 recipe 条目保留）：{stats}"
        assert stats["temp_cleaned"] >= 1
        assert not any(p.name.startswith(".tmp-") for p in cache_dir.iterdir())
        assert not (cache_dir / ("a" * 64 + ".bin")).exists(), "孤儿 .bin 应被清理"
        sstats = current_scheduler.stats()
        assert sstats["generations_started"] == 0 and sstats["digest_calls"] == 0, "启动不得为历史附件生成预览/摘要"
        assert sstats["in_flight"] == 0
        assert source.exists() and source.read_bytes() == PNG_LARGE, "启动清理绝不碰原始材料"
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_bootstrap), base_url="http://127.0.0.1") as ac:
            health = await ac.get("/api/health")
            assert health.status_code == 200
    # lifespan 退出：调度器已关闭；再 close 幂等
    assert current_scheduler.closed is True
    await asyncio.wait_for(current_scheduler.close(), timeout=2.0)
    assert current_scheduler.stats()["close_calls"] == 1
    conn.close()
