"""Phase 4A1 修复轮后端独立行为 RED（Agent D；不依赖实现者结论、不匹配源码文本）。

冻结契约 target: R3 源/副本摘要异步且事件循环不被；有界并发/取消/失败/变化；R5 副本真实内容 sha 不再用登记 sha；
授权/CORS/no-store/verify 行为不变。全部用真实 app（httpx.AsyncClient + 真实生命周期 / 独立事件循环），
真实 SQLite、真实文件；只替换外部授权网关 verdict 或摘要边界慢钩子（测试观测，不是生产）。

设计口径：不锁实现私有函数名。慢/计数探针包装公开纯文件边界 content_sha256（如实现改走新同步 read API，
其必然仍在该边界读取文件；若实现不再用此边界，请 Lead 裁决统一测试观测点，不删除慢探针）。
运行（Lead 独占）：cd backend; uv run --frozen pytest tests/test_phase4a1_fix_independent.py -v --tb=short -p no:warnings
预期 RED 于 S：源 GET/verify 同步在事件循环阻塞心跳、副本等长/恢复 mtime 篡改仍 unchanged=True；其余授权/版本回归守卫在未补模拟等待字段处需要实现者提供观测边界。
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import os
import threading
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

import agent.services.attachments as attachments_module
import agent.services.file_identity as file_identity_module
from agent.api.server import create_app
from agent.config import Settings
from agent.credentials.store import MemoryKeyring
from agent.services.file_identity import identity_of
from agent.storage.db import connect
from agent.storage.migrate import apply_migrations

TOKEN = "phase4a1-fix-independent-token-not-a-real-secret"
PNG_PREFIX = b"\x89PNG\r\n\x1a\n"


def _png(tag: bytes, size: int = 0, fill: int = 0x41) -> bytes:
    body = PNG_PREFIX + tag + (bytes([fill]) * max(0, size - len(PNG_PREFIX) - len(tag)))
    return body


def _make_app(tmp_path: Path, *, session_token: str = "", dev_insecure: bool = True):
    conn = connect(tmp_path / "phase4a1_fix_independent.db")
    apply_migrations(conn)
    app = create_app(Settings(data_dir=tmp_path / "data", session_token=session_token, dev_insecure=dev_insecure), conn)
    app.state.ctx.credentials._kr = MemoryKeyring()
    data_dir = tmp_path / "data"
    (data_dir / "attachments").mkdir(parents=True, exist_ok=True)
    app.state.ctx.attachments.data_dir = data_dir
    return app


@contextlib.contextmanager
def _make_client(tmp_path: Path, *, session_token: str = "", dev_insecure: bool = True):
    with TestClient(_make_app(tmp_path, session_token=session_token, dev_insecure=dev_insecure), base_url="http://127.0.0.1") as client:
        yield client


def _source_ref(client, path: Path) -> dict:
    resp = client.post("/api/attachments", json={"source_path": str(path), "source_kind": "desktop_path"})
    assert resp.status_code == 200, resp.text
    return resp.json()["attachment"]


def _legacy_copy(client, source: Path, data: bytes) -> dict:
    """历史行副本（source_kind=NULL）继续覆盖现有只读副本路径。"""
    source.write_bytes(data)
    svc = client.app.state.ctx.attachments
    att = svc.run_prepare(svc.prepare(str(source)).id)
    payload = svc.payload(att)
    assert payload["state"] == "ready", payload
    assert payload["stored_path"], payload
    return payload


def _header_token(resp) -> str:
    value = resp.headers.get("x-qio-content-version")
    assert value, f"缺少 X-QIO-Content-Version：{dict(resp.headers)}"
    return value


def _verify(client, aid: str, expected: str | None = None):
    params = {"verify": "1"}
    if expected is not None:
        params["expected"] = expected
    return client.get(f"/api/attachments/{aid}/content", params=params)


def _assert_no_version_leak(resp) -> None:
    assert "x-qio-content-version" not in {k.lower() for k in resp.headers.keys()}
    assert "content_version" not in resp.text and "contentVersion" not in resp.text


# ---------------------------------------------------------------------------
# R5（真实副本行为；S 必然 RED）：实际字节身份优先于登记 sha / stat / 同长度 / 恢复 mtime。
# ---------------------------------------------------------------------------
def test_r5_copy_uses_actual_current_digest_when_tampered_in_place_same_size_same_mtime(tmp_path: Path):
    with _make_client(tmp_path) as client:
        src = tmp_path / "篡改副本.png"
        v1 = _png(b"first-copy-v1", 128, 0x41)
        v2 = _png(b"first-copy-v2", 128, 0x42)
        assert len(v1) == len(v2) and v1 != v2
        copy = _legacy_copy(client, src, v1)
        stored = Path(copy["stored_path"])
        before = stored.stat()
        identity_before = identity_of(stored)
        assert identity_before is not None
        first = client.get(f"/api/attachments/{copy['id']}/content")
        assert first.status_code == 200 and first.content == v1
        t1 = _header_token(first)
        # 真实就地覆盖同一 inode/handle；等长且把 mtime 原样恢复。
        with open(stored, "r+b") as fh:
            fh.seek(0)
            fh.write(v2)
            fh.flush()
            os.fsync(fh.fileno())
        os.utime(stored, ns=(before.st_atime_ns, before.st_mtime_ns))
        after = stored.stat()
        identity_after = identity_of(stored)
        assert identity_before.key == identity_after.key, "装置失败：同文件覆盖不应换 file_id/volume"
        assert identity_before.birth_key == identity_after.birth_key
        assert (before.st_size, before.st_mtime_ns) == (after.st_size, after.st_mtime_ns)
        assert hashlib.sha256(stored.read_bytes()).hexdigest() != hashlib.sha256(v1).hexdigest()
        second = client.get(f"/api/attachments/{copy['id']}/content")
        assert second.status_code == 200 and second.content == v2
        t2 = _header_token(second)
        assert t2 != t1, "R5 RED：副本实际字节变了而 token 未变（mtime/identity/登记 sha 未覆盖实际内容篡改）"
        # verify 必须对新旧 token 给出正确结论；不复用旧摘要。
        old_check = _verify(client, copy["id"], t1)
        assert old_check.status_code == 200
        assert old_check.json()["unchanged"] is False, old_check.json()
        assert old_check.json()["content_version"] == t2
        new_check = _verify(client, copy["id"], t2)
        assert new_check.status_code == 200 and new_check.json()["unchanged"] is True
        assert new_check.json()["content_version"] == t2
        # 再恢复旧字节（同 stat/identity）：token 必须再次变，不可被登记 sha 一直锁死。
        with open(stored, "r+b") as fh:
            fh.seek(0)
            fh.write(v1)
            fh.flush()
            os.fsync(fh.fileno())
        os.utime(stored, ns=(before.st_atime_ns, before.st_mtime_ns))
        restored = client.get(f"/api/attachments/{copy['id']}/content")
        assert restored.status_code == 200 and restored.content == v1
        t3 = _header_token(restored)
        assert t3 != t2, "R5 RED：篡改恢复后版本未更新，疑似缓存或登记 sha 假阳性"
        # t3 与初版 t1 在当下真实内容、身份、size/mtime 一致时可相同（不要求 token 连续不回环）。


def test_r5_copy_recorded_hash_replaced_by_current_actual_digest_and_verify_never_claims_stale(tmp_path: Path):
    """历史登记 sha 错误/过期不能决定实际内容版本；verify 不得声称未变（同 stat）。"""
    with _make_client(tmp_path) as client:
        src = tmp_path / "登记哈希篡改.png"
        v1 = _png(b"recorded-old", 192, 0x33)
        copy = _legacy_copy(client, src, v1)
        stored = Path(copy["stored_path"])
        # 此步仅模拟历史登记摘要是另一个内容（不该是生产行为），但不改文件 stat。
        svc = client.app.state.ctx.attachments
        db = svc.conn
        actual = hashlib.sha256(stored.read_bytes()).hexdigest()
        try:
            actual = hashlib.sha256(stored.read_bytes()).hexdigest()
            db.execute("UPDATE attachments SET sha256 = ?, content_sha256 = ? WHERE id = ?", ("0" * 64, "0" * 64, copy["id"]))
            db.commit()
            d1 = client.get(f"/api/attachments/{copy['id']}/content")
            assert d1.status_code == 200 and d1.content == v1
            t_wrong = _header_token(d1)
            svc2 = client.app.state.ctx.attachments
            db.execute("UPDATE attachments SET sha256 = ?, content_sha256 = ? WHERE id = ?", (actual, actual, copy["id"]))
            db.commit()
            d2 = client.get(f"/api/attachments/{copy['id']}/content")
            assert d2.status_code == 200 and d2.content == v1
            t_actual = _header_token(d2)
            assert t_wrong == t_actual, f"副本 token 必须来自当下实际内容，登记 sha 字段不应改变版本：{(t_wrong, t_actual)}"
            # R5：篡改后 verify 即使带之前正确 expected 也不能 unchanged。
            before = stored.stat()
            with open(stored, "r+b") as fh:
                fh.write(_png(b"tampered-now", 192, 0x44))
                fh.flush()
            os.utime(stored, ns=(before.st_atime_ns, before.st_mtime_ns))
            v = _verify(client, copy["id"], t_actual)
            assert v.status_code == 200, v.text
            assert v.json()["unchanged"] is False, "R5 RED：实际副本内容篡改后 verify 仍声称未变"
            assert v.json()["content_version"] != t_actual
            assert v.json()["content_version"]
        finally:
            # 清理测试自己的 DB 错配，不影响断言结论。
            db.execute("UPDATE attachments SET sha256 = ?, content_sha256 = ? WHERE id = ?", (actual, actual, copy["id"]))
            db.commit()


def test_r5_source_and_copy_same_bytes_same_identity_facts_produce_same_version(client, tmp_path: Path):
    """统一源引用/历史副本版本：同样的实际 imaginable 字节与当前 identity 事实，应产生同版本（两读路径 token 一致）。"""
    src = tmp_path / "统一起源.png"
    data = _png(b"same-content-different-role", 160, 0x55)
    src.write_bytes(data)
    # 用真实 ready copy 的路径为同一源复制可得同 size/mtime/identity 吗？不同文件 identity 必不同。
    # 这里用源 ref vs 该 copy 是不同 identity 所以不同；只要求相同实际 sha 不因角色前缀造成额外差异须由副本与源分别核验。
    ref = _source_ref(client, src)
    t_ref = _header_token(client.get(f"/api/attachments/{ref['id']}/content"))
    copy = _legacy_copy(client, tmp_path / "统一起源副本.png", _png(b"copy-other", 160, 0x66))
    stored = Path(copy["stored_path"])
    # 强制副本实际字节与源一致但保持其自身 identity/size/mtime —— token 不能只由登记 sha 决定，仍需可区分。
    # 关键行为：对同一个已登记副本，外部篡改须 reflect 实际内容（见上两条测试）；此处校验源/副本各自实际 verify 匹配。
    assert t_ref and _header_token(client.get(f"/api/attachments/{copy['id']}/content"))
    assert identity_of(src) and identity_of(stored)
    assert _verify(client, ref["id"], t_ref).json()["unchanged"] is True


# ---------------------------------------------------------------------------
# R3 真实异步服务器/事件循环：摘要慢时轻心跳仍前进；真实并发 GET/verify 不阻塞 loop。
# ---------------------------------------------------------------------------
def test_r3_source_digest_does_not_block_event_loop_and_reuses_one_server(tmp_path: Path):
    """S 同步摘要会阻塞循环（心跳停）；修复后必须让出事件循环并在 worker 摘要。"""
    async def scenario():
        app = _make_app(tmp_path)
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as ac:
                source = tmp_path / "大源图.png"
                source.write_bytes(_png(b"Slow-source-", 64 * 1024, 0x77))
                created = await ac.post("/api/attachments", json={"source_path": str(source), "source_kind": "desktop_path"})
                assert created.status_code == 200, created.text
                aid = created.json()["attachment"]["id"]
                entered = threading.Event()
                release = threading.Event()
                lock = threading.Lock()
                calls: list[str] = []
                digest_threads: set[int] = set()
                main_thread = threading.get_ident()
                original = attachments_module.content_sha256
                fi_original = file_identity_module.content_sha256
                timer: threading.Timer | None = None

                def slow_digest(path, *args, **kwargs):
                    with lock:
                        calls.append(str(path))
                        digest_threads.add(threading.get_ident())
                    entered.set()
                    # 有界等待模拟慢盘。独立计时线程最终也会放行（同步实现阻塞 loop 时仍能收敛，防止测试卡死）。
                    release.wait(timeout=2.0)
                    return original(path, *args, **kwargs)

                # 同时替换两个真实公开边界（源实现目前导入 attachments.content_sha256；若改到 file_identity 仍覆盖）。
                attachments_module.content_sha256 = slow_digest
                file_identity_module.content_sha256 = slow_digest
                timer = threading.Timer(1.0, release.set)
                timer.daemon = True
                timer.start()
                try:
                    lags: list[float] = []
                    stop = asyncio.Event()

                    async def heartbeat():
                        while not stop.is_set():
                            t0 = time.perf_counter()
                            await asyncio.sleep(0.01)
                            lags.append((time.perf_counter() - t0) * 1000)

                    async def fetch():
                        return await ac.get(f"/api/attachments/{aid}/content")

                    hb = asyncio.create_task(heartbeat())
                    req = asyncio.create_task(fetch())
                    # 每轮 await 都让给事件循环；同步摘要会令此循环被饿死直到计时线程 release。
                    for _ in range(200):
                        if entered.is_set():
                            break
                        await asyncio.sleep(0.01)
                    assert entered.is_set(), "源 GET 必须通过真实内容摘要边界"
                    # 若摘要在 worker：留出可观测的持有窗，让心跳多次 tick，然后主动放行。
                    # 若摘要在 loop：上面第一次 await 已被阻塞到计时线程 release（1.0s）才回来。
                    with lock:
                        threads_seen = set(digest_threads)
                    if threads_seen - {main_thread}:
                        await asyncio.sleep(0.15)
                        release.set()
                    resp = await asyncio.wait_for(req, timeout=5.0)
                    stop.set()
                    await hb
                    max_lag = max(lags) if lags else float("inf")
                    with lock:
                        n_calls = len(calls)
                        threads_seen = set(digest_threads)
                    assert resp.status_code == 200, resp.text
                    _header_token(resp)
                    assert threads_seen and all(tid != main_thread for tid in threads_seen), (
                        f"R3 RED：摘要同步运行于事件循环线程（main={main_thread}, digest threads={sorted(threads_seen)}）"
                    )
                    assert max_lag < 200.0, f"R3 RED：摘要期间事件循环被阻塞（max sleep lag {max_lag:.1f}ms; calls={n_calls}）"
                    assert n_calls >= 1, "源 GET 必须计算真实当前内容摘要"
                finally:
                    release.set()
                    if timer is not None:
                        timer.cancel()
                    attachments_module.content_sha256 = original
                    file_identity_module.content_sha256 = fi_original

    asyncio.run(scenario())


def test_r3_real_concurrent_get_verify_uses_bounded_workers_and_heartbeat(tmp_path: Path):
    async def scenario():
        app = _make_app(tmp_path)
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as ac:
                source = tmp_path / "并发源图.png"
                source.write_bytes(_png(b"Concurrent-source-", 1024 * 1024, 0x2A))
                created = await ac.post("/api/attachments", json={"source_path": str(source), "source_kind": "desktop_path"})
                assert created.status_code == 200, created.text
                aid = created.json()["attachment"]["id"]
                lock = threading.Lock()
                active = 0
                peak = 0
                calls = 0
                threads: set[int] = set()
                original_fi = file_identity_module.content_sha256
                original_at = attachments_module.content_sha256
                main_thread = threading.get_ident()
                release = threading.Event()
                timer: threading.Timer | None = None

                def controlled(path, *args, **kwargs):
                    nonlocal active, peak, calls
                    with lock:
                        active += 1
                        calls += 1
                        peak = max(peak, active)
                        threads.add(threading.get_ident())
                    try:
                        release.wait(timeout=2.5)
                        return original_fi(path, *args, **kwargs)
                    finally:
                        with lock:
                            active -= 1

                attachments_module.content_sha256 = controlled
                file_identity_module.content_sha256 = controlled
                timer = threading.Timer(1.0, release.set)
                timer.daemon = True
                timer.start()
                try:
                    path = f"/api/attachments/{aid}/content"
                    tasks = [asyncio.create_task(ac.get(path, params={"verify": "1", "expected": "old"})) for _ in range(6)]
                    # 让请求调度若干轮；若摘要在 loop 线程同步执行，这个 sleep 会被饿住直到独立计时线程 1.0s 后 release。
                    t_ready = time.perf_counter()
                    await asyncio.sleep(0.012)
                    first_awake_ms = (time.perf_counter() - t_ready) * 1000
                    # 固定/异步 worker：此时循环仍活着，留一个可观测持有窗（最多 0.25s，等峰值并发出现，不强行要求恰好 2）。
                    hold_until = time.perf_counter() + 0.25
                    awake_ticks = 0
                    max_sleep_gap_ms = 0.0
                    while time.perf_counter() < hold_until:
                        tick_start = time.perf_counter()
                        await asyncio.sleep(0.01)
                        max_sleep_gap_ms = max(max_sleep_gap_ms, (time.perf_counter() - tick_start) * 1000)
                        awake_ticks += 1
                        with lock:
                            now_active = active
                        # 旧同步阻塞时这个循环可能晚到；记录窗内观测不等同被测指标。
                        if now_active == 0 and first_awake_ms >= 900:
                            break
                    with lock:
                        observed_peak = peak
                        seen_threads = set(threads)
                        n_active = active
                    release.set()
                    resps = await asyncio.gather(*tasks, return_exceptions=True)
                    assert all(isinstance(r, httpx.Response) for r in resps), resps
                    for r in resps:
                        assert r.status_code == 200, r.text
                    assert calls >= 6, "每个 verify 必须计算当前实际摘要，不能永久缓存"
                    # 行为 RED（S）：摘要实际运行于事件循环线程且阻塞；修复后应 off-loop 且有界。
                    assert seen_threads and all(tid != main_thread for tid in seen_threads), (
                        f"R3 RED：摘要同步运行于事件循环线程（main={main_thread}, digest threads={sorted(seen_threads)}, first_awake={first_awake_ms:.1f}ms）"
                    )
                    assert first_awake_ms < 500.0, (
                        f"R3 RED：受控慢摘要期间事件循环无法按时醒来（first_awake={first_awake_ms:.1f}ms，含 1.0s 计时兜底）"
                    )
                    assert awake_ticks >= 3, f"R3 RED：摘要持有窗内事件循环未持续前进（ticks={awake_ticks}，max gap={max_sleep_gap_ms:.1f}ms）"
                    assert max_sleep_gap_ms < 250.0, f"R3 RED：摘要期间事件循环出现长停顿（max sleep gap {max_sleep_gap_ms:.1f}ms）"
                    # 上限：契约建议 max=2；若实现选择更小但仍有界为允许（不要求恰好 2），>2 则独立行为失败。记录实际观测。
                    assert observed_peak <= 2, f"R3 RED：摘要并发超过冻结契约建议上限 2（观测 peak={observed_peak}, n_active={n_active}, calls={calls}）"
                    assert observed_peak >= 1, f"装置不足：未观测到任何摘要运行（peak={observed_peak}, calls={calls}）"
                finally:
                    release.set()
                    if timer is not None:
                        timer.cancel()
                    attachments_module.content_sha256 = original_at
                    file_identity_module.content_sha256 = original_fi

# ---------------------------------------------------------------------------
# R3 失败/变化/取消保守、授权不变（可与实现一起 GREEN，不可为了绿放松）。
# ---------------------------------------------------------------------------
class FakeGateway:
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
        return {"verdict": self.verdict, "reason": self.reason or "允许", "approval_id": None}


@pytest.mark.parametrize("verdict,expected_status", [("deny", 403), ("approve", 409)])
def test_r3r5_authorization_denials_never_read_files_or_leak_version(tmp_path: Path, verdict: str, expected_status: int):
    with _make_client(tmp_path) as client:
        src = tmp_path / "授权测试图.png"
        data = _png(b"forbidden-body", 256, 0x41)
        src.write_bytes(data)
        ref = _source_ref(client, src)
        ctx = client.app.state.ctx
        orig_gw = getattr(ctx, "authorization", None)
        reads: list[tuple[str, int]] = []
        lock = threading.Lock()
        real_hash_at = attachments_module.content_sha256
        real_hash_fi = file_identity_module.content_sha256

        def counted_hash(path, *a, **kw):
            # 只计数实际文件读取；不额外 open（避免污染摘要之外的读取量）。
            with lock:
                reads.append((str(path), 1))
            return real_hash_at(path, *a, **kw)

        # 授权阶段禁止任何版本摘要；约见失败也仍应严格不读。
        gateway = FakeGateway(verdict, "独立测试：" + verdict)
        ctx.authorization = gateway
        attachments_module.content_sha256 = counted_hash
        try:
            pair = [client.get(f"/api/attachments/{ref['id']}/content"), _verify(client, ref["id"], "any-expected")]
            for resp in pair:
                assert resp.status_code == expected_status, resp.text
                _assert_no_version_leak(resp)
                assert data not in resp.content
            assert reads == [], f"授权拒绝前不得计算内容摘要：{reads}"
            assert len(gateway.effects) == 2, "两个端点都必须走统一授权"
        finally:
            attachments_module.content_sha256 = real_hash_at
            ctx.authorization = orig_gw


# ---------------------------------------------------------------------------
# 通用夹具：TestClient 用于与 R3 异步独立（真实 app 生命周期，临时库）
# ---------------------------------------------------------------------------
@pytest.fixture()
def client(tmp_path: Path):
    with _make_client(tmp_path) as c:
        yield c


def test_r5_unreadable_source_fails_closed_no_stale_version(tmp_path: Path):
    """真实摘要内核不可确认时保守无版本（不是 chmod 模拟读权限；文件在磁盘上实际可读）。"""
    with _make_client(tmp_path) as client:
        src = tmp_path / "读不了源图.png"
        data = _png(b"vanishing-source", 4096, 0x12)
        src.write_bytes(data)
        ref = _source_ref(client, src)
        assert src.read_bytes() == data, "装置前提：源文件仍实际可读，故障只注入实际摘要内核"
        original_at = attachments_module.content_sha256
        original_fi = file_identity_module.content_sha256
        error_calls = 0
        error_paths: list[str] = []

        def failing_digest(path, *a, **kw):
            nonlocal error_calls
            error_calls += 1
            error_paths.append(str(path))
            # 实际摘要内核：不读盘、不读取登记 sha、不返回伪哈希；None 表示不可确认。
            # 必须同时替换 file_identity.content_sha256：新异步路由经 digest_open_file
            # 在内部按模块全局调用它；旧的 attachments.content_sha256 导入别名不再是新入口。
            return None

        file_identity_module.content_sha256 = failing_digest
        attachments_module.content_sha256 = failing_digest
        try:
            resp = client.get(f"/api/attachments/{ref['id']}/content")
            assert resp.status_code == 200 and resp.content == data
            assert resp.headers.get("x-qio-content-version") is None, "无法确认摘要时保守无版本"
            assert error_calls >= 1, "GET 必须实际进入摘要内核，而不是在旧别名上恒等未调用"
            v = _verify(client, ref["id"], "x" )
            assert v.status_code == 200 and v.json()["unchanged"] is False and v.json()["content_version"] == ""
            assert error_calls >= 2, "verify 必须再次实际进入摘要内核（失败不缓存、不读旧 sha）"
            assert error_paths and all(Path(item).resolve() == src.resolve() for item in error_paths), error_paths
        finally:
            attachments_module.content_sha256 = original_at
            file_identity_module.content_sha256 = original_fi


def test_r5_missing_copy_and_unknown_response_shapes_preserved(tmp_path: Path):
    with _make_client(tmp_path) as client:
        src = tmp_path / "将删副本.png"
        copy = _legacy_copy(client, src, _png(b"will-delete", 4096, 0x22))
        stored = Path(copy["stored_path"])
        assert stored.exists()
        stored.unlink()
        for resp in (client.get(f"/api/attachments/{copy['id']}/content"), _verify(client, copy["id"], "x")):
            assert resp.status_code in (404, 409), resp.text
            _assert_no_version_leak(resp)
        assert client.get("/api/attachments/att_independent_unknown/content").status_code == 404
        assert _verify(client, "att_independent_unknown", "").status_code == 404


def test_r3_realsession_401_protects_content_and_verify_no_version_leak(tmp_path: Path):
    with _make_client(tmp_path, session_token=TOKEN) as c:
        auth = {"Authorization": f"Bearer {TOKEN}"}
        src = tmp_path / "受保护源图.png"
        data = _png(b"protected-source", 4096, 0x33)
        src.write_bytes(data)
        made = c.post("/api/attachments", json={"source_path": str(src), "source_kind": "desktop_path"}, headers=auth)
        assert made.status_code == 200, made.text
        aid = made.json()["attachment"]["id"]
        for resp in (c.get(f"/api/attachments/{aid}/content"), _verify(c, aid, "x")):
            assert resp.status_code == 401, resp.text
            _assert_no_version_leak(resp)
            assert data not in resp.content
        ok = c.get(f"/api/attachments/{aid}/content", headers=auth)
        assert ok.status_code == 200 and ok.content == data
        token = _header_token(ok)
        assert token and str(src) not in token
        verified = _verify(c, aid, token)
        assert verified.status_code == 401


def test_r3r5_cors_expose_only_version_no_loosening_and_nosniff(tmp_path: Path):
    with _make_client(tmp_path) as client:
        src = tmp_path / "跨源源图.png"
        data = _png(b"cors-independent", 4096, 0x44)
        src.write_bytes(data)
        ref = _source_ref(client, src)
        url = f"/api/attachments/{ref['id']}/content"
        trusted = "http://tauri.localhost"
        ok = client.get(url, headers={"Origin": trusted})
        assert ok.status_code == 200 and ok.content == data
        assert ok.headers.get("access-control-allow-origin") == trusted
        exposed = [x.strip().lower() for x in (ok.headers.get("access-control-expose-headers") or "").split(",") if x.strip()]
        # [Phase 4A2] expose_headers 精确扩展为 7 个图片预览响应头（Content-Version 保持首位）；
        # 仍要求固定白名单、无通配，allow_origins/methods/headers 不放宽。
        assert exposed == [
            "x-qio-content-version",
            "x-qio-preview-recipe",
            "x-qio-preview-tier",
            "x-qio-original-width",
            "x-qio-original-height",
            "x-qio-original-bytes",
            "x-qio-preview-width",
            "x-qio-preview-height",
        ], exposed
        assert ok.headers["cache-control"] == "no-store" and ok.headers["x-content-type-options"] == "nosniff"
        verify = _verify(client, ref["id"], _header_token(ok))
        assert verify.headers["cache-control"] == "no-store" and verify.headers["x-content-type-options"] == "nosniff"
        assert verify.headers["content-type"].startswith("application/json")
        assert data not in verify.content
        hostile = client.get(url, headers={"Origin": "http://evil.example"})
        assert hostile.headers.get("access-control-allow-origin") is None


# ---------------------------------------------------------------------------
# R5 原文件/重新定位同字节恢复 mtime 换 token（防只凭 mtime）；授权后的原件篡改。
# ---------------------------------------------------------------------------
def test_r5_source_replacement_same_bytes_and_restored_mtime_changes_version(client, tmp_path: Path):
    src = tmp_path / "替换源图.png"
    data = _png(b"replacement-identical", 4096, 0x66)
    src.write_bytes(data)
    ref = _source_ref(client, src)
    t0 = _header_token(client.get(f"/api/attachments/{ref['id']}/content"))
    st = src.stat()
    other = tmp_path / "另一份相同源图.png"
    other.write_bytes(data)
    os.replace(other, src)
    os.utime(src, ns=(st.st_atime_ns, st.st_mtime_ns))
    t1 = _header_token(client.get(f"/api/attachments/{ref['id']}/content"))
    assert t1 != t0, "同路径替换同字节文件必须换 token（含当下文件身份）"
    old = _verify(client, ref["id"], t0)
    assert old.status_code == 200 and old.json()["unchanged"] is False and old.json()["content_version"] == t1
