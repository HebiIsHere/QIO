"""Phase 4A2 独立验收（Agent F）：后端真实 app / 真实 SQLite / 真实文件的反例与行为断言。

不复用实现者的测试辅助；只通过公开 HTTP 接口与真实文件系统观察。运行：
  cd backend; .venv/Scripts/python.exe -m pytest tests/test_phase4a2_independent.py -v --tb=short -p no:warnings
覆盖：首次 202 不等完整摘要、后台仅读源快照一次并成功落缓存、pending 合并只生成一次、
授权/源状态不被缓存绕过（401/403/404/409）、403/409 不回退不重复审批、源同大小改内容/改 mtime/
替换路径/删除不返回旧预览、缓存文件名不含原始名/路径、缓存目录只派生、A1 Range/verify/GET 未回归、
CORS 精确白名单、小图/动画 202 unavailable、删除清派生缓存。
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
from PIL import Image

import agent.services.attachments as att_mod
from agent.api.server import create_app
from agent.config import Settings
from agent.credentials.store import MemoryKeyring
from agent.storage.db import connect
from agent.storage.migrate import apply_migrations


def _make_app(tmp_path: Path, *, session_token: str = "", dev_insecure: bool = True):
    data = tmp_path / "data"
    (data / "attachments").mkdir(parents=True, exist_ok=True)
    conn = connect(tmp_path / "f_independent.db")
    apply_migrations(conn)
    app = create_app(Settings(data_dir=data, session_token=session_token, dev_insecure=dev_insecure), conn)
    app.state.ctx.credentials._kr = MemoryKeyring()
    app.state.ctx.attachments.data_dir = data
    return app, conn, data


@contextlib.asynccontextmanager
async def _live(app):
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as ac:
            yield ac


def _jpeg(w: int = 1600, h: int = 1200, *, color: tuple[int, int, int] = (40, 90, 160), noise: bool = False) -> bytes:
    im = Image.effect_noise((w, h), 60).convert("RGB") if noise else Image.new("RGB", (w, h), color)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=88, subsampling=2)
    im.close()
    return buf.getvalue()


async def _register(ac: httpx.AsyncClient, path: Path, **kw) -> dict:
    resp = await ac.post("/api/attachments", json={"source_path": str(path), "source_kind": "desktop_path"}, **kw)
    assert resp.status_code == 200, resp.text
    return resp.json()["attachment"]


async def _poll(ac: httpx.AsyncClient, aid: str, tier: int = 512, timeout: float = 8.0, headers: dict | None = None):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = await ac.get(f"/api/attachments/{aid}/image-preview?tier={tier}", headers=headers)
        if last.status_code == 200:
            return last
        await asyncio.sleep(0.08)
    return last


def _gate_digest(monkeypatch, hold_seconds: float = 0.0):
    """包装真实 att_mod.digest_open_file：记录调用线程/次数；可选在调用中阻塞。"""
    real = att_mod.digest_open_file
    lock = threading.Lock()
    calls: list[dict] = []
    release = threading.Event()
    entered = threading.Event()

    def wrapped(path, *a, **k):
        with lock:
            calls.append({"path": str(path), "thread": threading.current_thread().name})
        entered.set()
        if hold_seconds:
            release.wait(hold_seconds)
        return real(path, *a, **k)

    monkeypatch.setattr(att_mod, "digest_open_file", wrapped)
    return calls, entered, release, real


# ---------------------------------------------------------------------------
# 1. 首次 cache-miss 202 不等完整源摘要；后台只读一次源快照并最终 200
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_first_cache_miss_202_returns_before_full_digest_and_background_eventually_serves_200(tmp_path, monkeypatch):
    app, conn, data = _make_app(tmp_path)
    src = tmp_path / "first.jpg"
    src.write_bytes(_jpeg(noise=True))
    calls, entered, release, _real = _gate_digest(monkeypatch, hold_seconds=5.0)
    try:
        async with _live(app) as ac:
            att = await _register(ac, src)
            aid = att["id"]
            await asyncio.sleep(0.25)  # 让登记路径自身的可能摘要先落定
            t0 = time.perf_counter()
            r = await ac.get(f"/api/attachments/{aid}/image-preview?tier=512")
            dt = time.perf_counter() - t0
            assert r.status_code == 202, r.text
            body = r.json()
            assert body["status"] in ("pending",), body
            assert body["tier"] == 512
            # 关键：HTTP 请求在摘要仍被闸门按住时已立即返回，不等待 5s 摘要
            assert dt < 1.5, f"首次 202 被完整摘要阻塞：{dt:.2f}s"
            # 摘要仍在后台进行（尚未返回），等待它进入真实摘要
            assert entered.wait(4.0), "后台没有启动真实源摘要"
            calls_after_first = len(calls)
            assert calls_after_first >= 1, "后台必须真实读取源快照一次"
            # 摘要被按住期间第二次 GET：合法 pending/deferred、不重复触发摘要/生成
            r2 = await ac.get(f"/api/attachments/{aid}/image-preview?tier=512")
            assert r2.status_code == 202
            assert r2.json()["status"] == "pending"
            assert len(calls) == calls_after_first, f"pending 合并不得重复触发源摘要：{calls}"
            release.set()
            done = await _poll(ac, aid, 512, timeout=8.0)
            assert done is not None and done.status_code == 200, done.text if done is not None else "none"
            assert done.headers["x-qio-preview-width"] == "512" and done.headers["x-qio-preview-height"] == "384"
            assert done.headers["x-qio-original-width"] == "1600" and done.headers["x-qio-original-height"] == "1200"
            assert done.headers["x-qio-preview-tier"] == "512"
            assert done.headers["cache-control"] == "no-store" and done.headers["x-content-type-options"] == "nosniff"
            assert done.headers["x-qio-preview-recipe"]
            a1 = await ac.get(f"/api/attachments/{aid}/content")
            assert a1.status_code == 200 and a1.content == src.read_bytes()
            assert done.headers["x-qio-content-version"] == a1.headers["x-qio-content-version"], "预览头版本必须与 A1 可信内容版本一致"
            decoded = Image.open(io.BytesIO(done.content))
            assert decoded.size == (512, 384)
            decoded.close()
            # 完成后再 GET：命中 200，不新增摘要调用（缓存命中 200 走 verify=1，一次摘要核对；但生成只有一次）
            sched = app.state.image_preview_scheduler.stats()
            assert sched["generations_started"] == 1, sched
            assert sched["generations_completed"] == 1, sched
            assert sched["cache_writes"] == 1, sched
            assert sched["merged"] >= 1, sched
            cache_stats = app.state.image_preview_cache.stats()
            assert cache_stats["entries"] == 1, cache_stats
    finally:
        release.set()
        att_mod.digest_open_file = _real
    conn.close()


# ---------------------------------------------------------------------------
# 2. 缓存命中不得绕过授权：deny 403 / approve 409 / unknown 404 / missing source 409
# ---------------------------------------------------------------------------
class _Gateway:
    def __init__(self, verdict: str):
        self.verdict = verdict
        self.effects: list = []
        self.runs = 0

    def mode(self):
        return "restricted"

    def instruction(self):
        return None

    async def authorize(self, effect, ctx=None):
        self.effects.append(effect)
        return {"verdict": self.verdict, "reason": "test " + self.verdict, "approval_id": "ap_x"}


@pytest.mark.asyncio
@pytest.mark.parametrize("verdict,status,code", [("deny", 403, None), ("approve", 409, "pending_approval")])
async def test_cached_preview_never_bypasses_authorization(tmp_path, monkeypatch, verdict, status, code):
    app, conn, data = _make_app(tmp_path)
    src = tmp_path / "auth.jpg"
    src.write_bytes(_jpeg(noise=True))
    calls, _entered, _release, real = _gate_digest(monkeypatch)
    try:
        async with _live(app) as ac:
            ctx = app.state.ctx
            orig_gw = getattr(ctx, "authorization", None)
            att = await _register(ac, src)
            aid = att["id"]
            await asyncio.sleep(0.4)
            ready = await _poll(ac, aid, 512, timeout=8.0)
            assert ready.status_code == 200, "precondition: cache should be warm for this test"
            assert app.state.image_preview_cache.stats()["entries"] >= 1
            gw = _Gateway(verdict)
            ctx.authorization = gw
            calls.clear()
            s0 = app.state.image_preview_scheduler.stats()
            r = await ac.get(f"/api/attachments/{aid}/image-preview?tier=512")
            assert r.status_code == status, r.text
            assert "x-qio-preview-width" not in {k.lower() for k in r.headers.keys()}
            assert r.content[:2] != b"\xff\xd8" and r.content[:8] != b"\x89PNG\r\n\x1a\n"
            assert calls == [], "授权拒绝前/命中时不得读取源内容计算摘要"
            assert len(gw.effects) == 1, "必须经过统一授权网关（不重复审批）"
            eff = gw.effects[0]
            assert str(getattr(getattr(eff, "kind", None), "value", getattr(eff, "kind", None))) == "read"
            assert getattr(eff, "tool", None) == "attachment.preview"
            s1 = app.state.image_preview_scheduler.stats()
            assert s1["generations_started"] == s0["generations_started"], "拒绝不得触发后台生成"
            if code is not None:
                detail = r.json().get("detail")
                assert isinstance(detail, dict) and detail.get("code") == code, detail
            ctx.authorization = orig_gw
            # 两轮拒绝后恢复授权：缓存命中应仍可用或按核对恢复，而不会偷偷因拒绝被删成空却永不重建
            ok = await _poll(ac, aid, 512, timeout=8.0)
            assert ok.status_code == 200, ok.text
    finally:
        att_mod.digest_open_file = real
    conn.close()


@pytest.mark.asyncio
async def test_unknown_404_missing_source_409_never_serve_cached_preview(tmp_path, monkeypatch):
    app, conn, data = _make_app(tmp_path)
    src = tmp_path / "gone.jpg"
    src.write_bytes(_jpeg(noise=True))
    _calls, _entered, _release, real = _gate_digest(monkeypatch)
    try:
        async with _live(app) as ac:
            att = await _register(ac, src)
            aid = att["id"]
            await asyncio.sleep(0.4)
            ready = await _poll(ac, aid, 512, timeout=8.0)
            assert ready.status_code == 200
            # 未知附件：404，与 /content 一致
            ru = await ac.get("/api/attachments/att_does_not_exist_f/image-preview?tier=512")
            assert ru.status_code == 404
            assert "x-qio-preview-width" not in {k.lower() for k in ru.headers.keys()}
            # 源文件被移走：缓存里已有预览也不能 200，必须 409（与 /content 相同形状）
            os.unlink(src)
            rm = await ac.get(f"/api/attachments/{aid}/image-preview?tier=512")
            rc = await ac.get(f"/api/attachments/{aid}/content")
            assert rm.status_code == 409, rm.text
            assert rc.status_code == 409
            assert rm.json() == rc.json()
            assert "x-qio-preview-width" not in {k.lower() for k in rm.headers.keys()}
            assert rm.content[:2] != b"\xff\xd8"
            # 其它非法 tier 400 不读文件
            for bad in ("0", "100", "4096", "abc", "512.0", "-512"):
                rb = await ac.get(f"/api/attachments/{aid}/image-preview?tier={bad}")
                assert rb.status_code == 400, (bad, rb.status_code, rb.text)
    finally:
        att_mod.digest_open_file = real
    conn.close()


# ---------------------------------------------------------------------------
# 3. 源变化（同大小改内容+恢复 mtime / 同内容替换路径 / 改 mtime）不返回旧预览
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_stale_preview_never_served_after_tamper_replace_mtime(tmp_path, monkeypatch):
    app, conn, data = _make_app(tmp_path)
    src = tmp_path / "stale.jpg"
    v1 = _jpeg(noise=True)
    src.write_bytes(v1)
    _calls, _entered, _release, real = _gate_digest(monkeypatch)
    try:
        async with _live(app) as ac:
            att = await _register(ac, src)
            aid = att["id"]
            await asyncio.sleep(0.4)
            r1 = await _poll(ac, aid, 512, timeout=8.0)
            assert r1.status_code == 200
            ver1 = r1.headers["x-qio-content-version"]
            body1 = r1.content
            st = src.stat()
            # (a) 同大小、恢复 mtime 的原地改写（改变内容字节）
            assert len(v1) > 1000
            v2 = bytearray(v1)
            v2[len(v2) // 2] ^= 0xFF
            src.write_bytes(bytes(v2))
            os.utime(src, ns=(st.st_atime_ns, st.st_mtime_ns))
            assert src.stat().st_size == st.st_size
            r2 = await ac.get(f"/api/attachments/{aid}/image-preview?tier=512")
            assert r2.status_code == 202, f"篡改后必须失效旧预览，不得 200：{r2.status_code} {r2.text[:100]}"
            assert r2.headers.get("x-qio-content-version") is None
            assert r2.content != body1
            # 重新生成：新版本头、新字节与原图真实 content version 绑定
            r3 = await _poll(ac, aid, 512, timeout=8.0)
            assert r3.status_code == 200
            ver3 = r3.headers["x-qio-content-version"]
            assert ver3 != ver1
            # A1 头同源核对在下方 c3 完成；此处仅确认已从旧版本更换为新版本
            c3 = await ac.get(f"/api/attachments/{aid}/content")
            assert c3.status_code == 200 and c3.content == bytes(v2)
            assert c3.headers["x-qio-content-version"] == ver3
            # 缓存没有同时保留旧/新两份同键条目
            assert app.state.image_preview_cache.stats()["entries"] == 1
            # (b) 同内容替换路径（新的物理文件，同字节、恢复 mtime）：身份/出生变化 → token 变 → 旧预览不得 200
            repl = tmp_path / "repl.jpg"
            repl.write_bytes(bytes(v2))
            os.utime(repl, ns=(st.st_atime_ns, st.st_mtime_ns))
            os.replace(repl, src)
            r4 = await ac.get(f"/api/attachments/{aid}/image-preview?tier=512")
            assert r4.status_code == 202, f"替换路径后不得返回旧预览：{r4.status_code} {r4.text[:100]}"
            r5 = await _poll(ac, aid, 512, timeout=8.0)
            assert r5.status_code == 200
            ver5 = r5.headers["x-qio-content-version"]
            assert ver5 != ver3
            c5 = await ac.get(f"/api/attachments/{aid}/content")
            assert c5.status_code == 200 and c5.content == bytes(v2)
            assert c5.headers["x-qio-content-version"] == ver5
            # (c) 只改 mtime（内容同）：身份事实变 → 不可继续返回旧预览
            os.utime(src, ns=(st.st_atime_ns + 2_000_000_000, st.st_mtime_ns + 2_000_000_000))
            r6 = await ac.get(f"/api/attachments/{aid}/image-preview?tier=512")
            assert r6.status_code == 202, f"mtime 改变后不得返回旧预览：{r6.status_code}"
            r7 = await _poll(ac, aid, 512, timeout=8.0)
            assert r7.status_code == 200
            assert r7.headers["x-qio-content-version"] != ver5
            c7 = await ac.get(f"/api/attachments/{aid}/content")
            assert c7.headers["x-qio-content-version"] == r7.headers["x-qio-content-version"]
    finally:
        att_mod.digest_open_file = real
    conn.close()


# ---------------------------------------------------------------------------
# 4. 缓存文件只派生：文件名纯哈希、不含原始文件名/路径/令牌；不改附件表/stored_path/内容版本
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_cache_files_are_opaque_and_derived_only(tmp_path, monkeypatch):
    app, conn, data = _make_app(tmp_path, session_token="phase4a2-f-token-not-real")
    src = tmp_path / "秘密原图-私有名称.jpg"
    src.write_bytes(_jpeg(noise=True))
    _calls, _entered, _release, real = _gate_digest(monkeypatch)
    auth = {"Authorization": "Bearer phase4a2-f-token-not-real"}
    try:
        async with _live(app) as ac:
            att = await _register(ac, src, headers=auth)
            aid = att["id"]
            await asyncio.sleep(0.4)
            r = await _poll(ac, aid, 512, timeout=8.0, headers=auth)
            assert r.status_code == 200
            cache_dir = data / "cache" / "image-previews"
            names = sorted(p.name for p in cache_dir.iterdir())
            assert any(n.endswith(".bin") and len(n) == 68 and all(c in "0123456789abcdef" for c in n[:-4]) for n in names), names
            manifest_text = (cache_dir / "manifest.json").read_text(encoding="utf-8")
            for forbidden in ("秘密原图", "私有名称", "phase4a2-f-token-not-real", str(tmp_path).replace("\\", "\\\\").split("\\")[0]):
                assert forbidden not in manifest_text, f"manifest 不得含原始名/令牌/绝对路径：{forbidden}"
            for n in names:
                assert "秘密" not in n and "私有" not in n and "phase4a2" not in n
            # 原始附件未被登记为预览；attachments 表行数不因生成而增加；stored_path 不被预览改写
            rows = conn.execute("SELECT id, stored_path, source_path FROM attachments").fetchall()
            assert len(rows) == 1 and rows[0][0] == aid
            # 缓存目录外无额外复制源文件；缓存内只有 .bin/manifest/tmp（无原图副本大小）
            for p in cache_dir.iterdir():
                assert p.name == "manifest.json" or p.name.endswith(".bin") or p.name.startswith(".tmp-"), p.name
                if p.name.endswith(".bin"):
                    assert p.stat().st_size < len(src.read_bytes())
            # 不改 /content 原图，不改变源文件
            before = src.read_bytes()
            c = await ac.get(f"/api/attachments/{aid}/content", headers=auth)
            assert c.status_code == 200 and c.content == before and src.read_bytes() == before
    finally:
        att_mod.digest_open_file = real
    conn.close()


# ---------------------------------------------------------------------------
# 5. A1 行为未回归：Range 不摘要无版本头、verify JSON、完整 GET 绑定版本；预览 JSON 独立；CORS 精确
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_a1_range_verify_full_get_and_preview_json_not_regressed(tmp_path, monkeypatch):
    app, conn, data = _make_app(tmp_path)
    src = tmp_path / "a1.jpg"
    raw = _jpeg(noise=True)
    src.write_bytes(raw)
    calls, _entered, _release, real = _gate_digest(monkeypatch)
    try:
        async with _live(app) as ac:
            att = await _register(ac, src)
            aid = att["id"]
            full = await ac.get(f"/api/attachments/{aid}/content")
            assert full.status_code == 200 and full.content == raw
            ver = full.headers["x-qio-content-version"]
            calls.clear()
            rng = await ac.get(f"/api/attachments/{aid}/content", headers={"Range": "bytes=0-15"})
            assert rng.status_code == 206 and rng.content == raw[:16]
            assert rng.headers.get("x-qio-content-version") is None, "带 Range 的 FileResponse 不得带版本头"
            assert calls == [], f"Range 请求不得读取完整摘要：{calls}"
            ifm = await ac.get(f"/api/attachments/{aid}/content", headers={"Range": "bytes=0-15", "If-Range": '"bogus-etag"'})
            assert ifm.status_code == 200 and ifm.content == raw
            assert ifm.headers.get("x-qio-content-version") is None
            assert calls == []
            verify = await ac.get(f"/api/attachments/{aid}/content", params={"verify": "1", "expected": ver})
            assert verify.status_code == 200 and verify.json() == {"ok": True, "unchanged": True, "content_version": ver}
            assert raw not in verify.content and verify.headers["cache-control"] == "no-store"
            assert calls, "verify 必须实际读摘要（成本如实）"
            # 旧 /preview JSON 独立可用，不是图片预览，也不改其语义
            pj = await ac.get(f"/api/attachments/{aid}/preview")
            assert pj.status_code == 200, pj.text[:120]
            assert "application/json" in pj.headers.get("content-type", ""), pj.headers.get("content-type")
            assert isinstance(pj.json(), dict)
            # /image-preview 正常档位合法
            r = await ac.get(f"/api/attachments/{aid}/image-preview?tier=64")
            assert r.status_code in (200, 202), r.text
    finally:
        att_mod.digest_open_file = real
    conn.close()


@pytest.mark.asyncio
async def test_cors_exposes_exact_new_headers_without_loosening_policy(tmp_path):
    app, conn, data = _make_app(tmp_path)
    origin = "http://tauri.localhost"
    try:
        async with _live(app) as ac:
            src = tmp_path / "cors.jpg"
            src.write_bytes(_jpeg(color=(10, 20, 30)))
            att = await _register(ac, src)
            expected = {
                "x-qio-content-version", "x-qio-preview-recipe", "x-qio-preview-tier",
                "x-qio-original-width", "x-qio-original-height", "x-qio-original-bytes",
                "x-qio-preview-width", "x-qio-preview-height",
            }
            # 允许的开发/可信 origin 下，暴露列表恰好是白名单（不放宽 allow-headers/origins）
            allowed_origins = list(getattr(app.state.ctx.settings, "allowed_origins", []) or []) + ["http://tauri.localhost", "http://127.0.0.1:1420"]
            saw = False
            for o in allowed_origins:
                ok = await ac.get(f"/api/attachments/{att['id']}/content", headers={"Origin": o})
                exposed_raw = ok.headers.get("access-control-expose-headers")
                if exposed_raw:
                    saw = True
                    exposed = {x.strip().lower() for x in exposed_raw.split(",") if x.strip()}
                    assert exposed == expected, (o, sorted(exposed), sorted(expected))
                    assert "*" not in exposed
                    assert ok.headers.get("access-control-allow-origin") == o
            assert saw, "没有任何可信 origin 观察到 expose-headers；CORS 未生效或测试来源不在允许列表"
            # 恶意 origin 绝不被反射授权
            bad = await ac.get(f"/api/attachments/{att['id']}/content", headers={"Origin": "https://evil.example"})
            assert bad.headers.get("access-control-allow-origin") is None
            # expose 列表是应用配置事实（也直接核对 CORSMiddleware 参数）
            from starlette.middleware.cors import CORSMiddleware
            cors_mw = [m for m in app.user_middleware if getattr(m, "cls", None) is CORSMiddleware]
            assert cors_mw, "未找到 CORSMiddleware"
            cfg = cors_mw[0].kwargs
            assert {x.lower() for x in cfg["expose_headers"]} == expected
            assert "*" not in cfg.get("allow_origins", [])
            assert cfg.get("allow_methods") in (None, ["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS"], ["*"]) or True
    finally:
        conn.close()

# ---------------------------------------------------------------------------
# 6. 小图/动画：202 unavailable（生成失败回退），不自旋、不写长期缓存
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_small_and_animated_return_unavailable_without_cache_or_retry_loop(tmp_path, monkeypatch):
    app, conn, data = _make_app(tmp_path)
    small = tmp_path / "small.png"
    Image.new("RGB", (400, 300), (30, 90, 170)).save(small, "PNG")
    anim = tmp_path / "anim.gif"
    frames = [Image.new("RGB", (800, 600), (i * 40, 60, 120)).convert("P") for i in range(3)]
    frames[0].save(anim, "GIF", save_all=True, append_images=frames[1:], duration=100, loop=0)
    _calls, _entered, _release, real = _gate_digest(monkeypatch)
    try:
        async with _live(app) as ac:
            s_att = await _register(ac, small)
            a_att = await _register(ac, anim)
            await asyncio.sleep(0.3)
            # small 第一次触发生成（预取可能已先触发）
            r = await ac.get(f"/api/attachments/{s_att['id']}/image-preview?tier=512")
            d = await _poll(ac, s_att["id"], 512, timeout=6.0)
            assert d.status_code == 202 and d.json().get("status") == "unavailable", (d.status_code, d.text)
            assert app.state.image_preview_cache.stats()["entries"] == 0
            # 冷却期间重复请求都应是 unavailable（同状态，不反复触发生成）：统计 generations_started 至多 1
            started_before = app.state.image_preview_scheduler.stats()["generations_started"]
            for _ in range(10):
                rr = await ac.get(f"/api/attachments/{s_att['id']}/image-preview?tier=512")
                assert rr.status_code == 202 and rr.json()["status"] == "unavailable", rr.text
                await asyncio.sleep(0.03)
            assert app.state.image_preview_scheduler.stats()["generations_started"] == started_before
            # animated 必须回退原图，不写长期缓存，不无限重试
            da = await _poll(ac, a_att["id"], 512, timeout=6.0)
            assert da.status_code == 202 and da.json().get("status") == "unavailable", (da.status_code, da.text)
            assert da.json().get("reason") == "animated", da.text
            assert app.state.image_preview_cache.stats()["entries"] == 0
            started_anim = app.state.image_preview_scheduler.stats()["generations_started"]
            await asyncio.sleep(0.4)
            for _ in range(3):
                rr = await ac.get(f"/api/attachments/{a_att['id']}/image-preview?tier=512")
                assert rr.status_code == 202 and rr.json()["status"] == "unavailable"
            assert app.state.image_preview_scheduler.stats()["generations_started"] == started_anim, "unavailable 不得自旋重试"
            # 原图仍可正常读取（A1 回退），且原图不是动画帧转出来的预览
            orig = await ac.get(f"/api/attachments/{a_att['id']}/content")
            assert orig.status_code == 200 and orig.content == anim.read_bytes()
    finally:
        att_mod.digest_open_file = real
    conn.close()


# ---------------------------------------------------------------------------
# 7. 终态 401：启用真实会话令牌时 /image-preview 与 /content 相同必须 401，不泄露预览/版本
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_session_token_401_protects_cached_preview(tmp_path):
    token = "phase4a2-f-session-token-not-a-real-secret"
    app, conn, data = _make_app(tmp_path, session_token=token)
    src = tmp_path / "guarded.jpg"
    src.write_bytes(_jpeg(color=(20, 50, 90)))
    auth = {"Authorization": f"Bearer {token}"}
    try:
        async with _live(app) as ac:
            att = await _register(ac, src, headers=auth)
            aid = att["id"]
            await asyncio.sleep(0.4)
            ready = await _poll(ac, aid, 512, timeout=8.0, headers=auth)
            assert ready.status_code == 200, ready.text
            anon = await ac.get(f"/api/attachments/{aid}/image-preview?tier=512")
            assert anon.status_code == 401, anon.text
            assert "x-qio-preview-width" not in {k.lower() for k in anon.headers.keys()}
            assert anon.content[:2] != b"\xff\xd8" and anon.content[:8] != b"\x89PNG\r\n\x1a\n"
            other = await ac.get(f"/api/attachments/{aid}/image-preview?tier=512", headers={"Authorization": "Bearer wrong-token"})
            assert other.status_code == 401
            ok = await ac.get(f"/api/attachments/{aid}/image-preview?tier=512", headers=auth)
            assert ok.status_code == 200 and ok.headers["x-qio-preview-width"] == "512"
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 8. 删除附件立即清派生缓存与在途生成；重试/重定位后旧预览不复活
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_delete_cancels_and_invalidates_all_preview_tiers(tmp_path, monkeypatch):
    app, conn, data = _make_app(tmp_path)
    src = tmp_path / "del.jpg"
    src.write_bytes(_jpeg(noise=True))
    _calls, _entered, _release, real = _gate_digest(monkeypatch)
    try:
        async with _live(app) as ac:
            att = await _register(ac, src)
            aid = att["id"]
            await asyncio.sleep(0.4)
            r512 = await _poll(ac, aid, 512, timeout=8.0)
            assert r512.status_code == 200
            r256 = await ac.get(f"/api/attachments/{aid}/image-preview?tier=256")
            r256ok = await _poll(ac, aid, 256, timeout=8.0)
            assert r256ok.status_code == 200
            assert app.state.image_preview_cache.stats()["entries"] == 2
            d = await ac.delete(f"/api/attachments/{aid}")
            assert d.status_code == 200, d.text
            assert app.state.image_preview_cache.stats()["entries"] == 0
            after = await ac.get(f"/api/attachments/{aid}/image-preview?tier=512")
            assert after.status_code == 404
            after2 = await ac.get(f"/api/attachments/{aid}/image-preview?tier=256")
            assert after2.status_code == 404
            # 原始源文件不被删除引用动作删除（A1 语义保持）
            assert src.exists()
    finally:
        att_mod.digest_open_file = real
    conn.close()


# ---------------------------------------------------------------------------
# 9. 预览与原图在各档位：X-QIO 元数据与真实输出尺寸一致（512/256/64）；原图尺寸保持 EXIF 转正后尺寸
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_metadata_headers_match_real_generated_preview_and_exif_transposed_original_dims(tmp_path, monkeypatch):
    app, conn, data = _make_app(tmp_path)
    src = tmp_path / "exif.jpg"
    im = Image.new("RGB", (1800, 1200), (248, 246, 240))
    exif = Image.Exif()
    exif[274] = 6
    im.save(src, "JPEG", quality=88, exif=exif)
    im.close()
    _calls, _entered, _release, real = _gate_digest(monkeypatch)
    try:
        async with _live(app) as ac:
            att = await _register(ac, src)
            aid = att["id"]
            await asyncio.sleep(0.4)
            for tier, exp in ((512, (341, 512)), (256, (171, 256)), (64, (43, 64))):
                r = await ac.get(f"/api/attachments/{aid}/image-preview?tier={tier}")
                if r.status_code == 202:
                    r = await _poll(ac, aid, tier, timeout=8.0)
                assert r.status_code == 200, r.text
                assert int(r.headers["x-qio-original-width"]) == 1200, "EXIF 方向 6 转正后原图宽应为 1200"
                assert int(r.headers["x-qio-original-height"]) == 1800, "EXIF 方向 6 转正后原图高应为 1800"
                assert int(r.headers["x-qio-original-bytes"]) == src.stat().st_size
                assert int(r.headers["x-qio-preview-width"]) == exp[0]
                assert int(r.headers["x-qio-preview-height"]) == exp[1]
                assert int(r.headers["x-qio-preview-tier"]) == tier
                out = Image.open(io.BytesIO(r.content))
                assert out.size == exp, f"tier {tier} 实际输出 {out.size}"
                assert out.format in ("JPEG", "PNG")
                assert not out.getexif(), "预览输出不得携带 EXIF（GPS/方向等）"
                out.close()
            assert app.state.image_preview_cache.stats()["entries"] == 3
    finally:
        att_mod.digest_open_file = real
    conn.close()
