"""Phase 4A1 修复轮 R3/R5 后端运行时 RED（Agent C，Phase 1）。

契约冻结（.tmp/phase4a1-fix-contract.md，R3/R5）：
* 图片内容版本摘要不得在事件循环线程执行；只能做纯文件 I/O 的受限 worker，
  active 上限 2、总准入（执行中+排队）上限 8（排队上限 6），不得使用默认无界线程池；
* 慢摘要期间轻量请求/心跳必须继续推进；并发 verify 的实际摘要峰值 <= 2、
  待决请求 <= 8；取消/失败释放（取消执行中仅在 worker 真正结束后释放）不得泄漏槽位；
* 计算失败、被取消、读取期间变化、超额拒绝都保守返回空版本：verify 200 JSON
  unchanged=false/content_version=""，普通 GET 仍 200 兼容读取但不带版本头；
* 不得永久缓存摘要或复用登记 sha 冒充副本当下实际内容；
* 源引用与历史副本统一：副本原地等长篡改并恢复 mtime、只改 mtime、同路径换另一份
  同字节文件都必须改变 token；GET 头与 verify JSON 的 content_version / unchanged 一致。

本文件只新增行为验收；真实异步运行时 = FastAPI lifespan + httpx.ASGITransport，
不依赖 sync TestClient 的线程。摘要真实边界是 file_identity.content_sha256（及
attachments 模块的绑定），测试的闸门只拦截/放慢实际摘要调用，不替换真实哈希结果；
每个测试另有同一份数据的真实哈希/字节断言。
"""

from __future__ import annotations

import asyncio
import os
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest

import agent.api.server as server_module
import agent.services.attachments as attachments_module
import agent.services.file_identity as file_identity_module
from agent.api.server import create_app
from agent.config import Settings
from agent.credentials.store import MemoryKeyring
from agent.services.file_identity import identity_of

PNG_PREFIX = b"\x89PNG\r\n\x1a\n"
#: 观测/产品响应预算（秒）：测试等待「超额 verify 应立即拒绝」「worker 应进入摘要闸门」
#: 等可观测条件的上限；它只约束测试观察，不是闸门的保持时长。
OBSERVE_TIMEOUT = 2.0
#: 闸门自释放的防挂死上限（秒），必须远大于所有观测预算（这里最大观测等待为
#: OBSERVE_TIMEOUT + 2.0）。正常路径由用例显式 release.set() 放行；只有超过它
#: worker 才会自行放行并记 timed_out。所有计数断言前都显式断言 timed_out == 0，
#: 因此自释放不会被静默当成产品行为，也不会把「只准入 8 个」误读成多完成/多准入
#: （CI run 52511753522 的 `5 != 4` 即旧 2.0s 自释放落在 2.5s 观测预算内所致）。
GATE_RELEASE_TIMEOUT = 15.0


def _png(tag: bytes, total: int = 64) -> bytes:
    """可区分、等长可复现的假 PNG 载荷（只按字节哈希/长度比较，不要求可解码）。"""
    head = PNG_PREFIX + tag + b"|"
    assert total > len(head) + 8
    pattern = bytes((i * 37 + 11) % 251 for i in range(257))
    body = (pattern * ((total - len(head)) // len(pattern) + 1))[: total - len(head)]
    data = head + body
    assert len(data) == total
    return data


@asynccontextmanager
async def _live(app):
    """真实 lifespan + 同事件循环的 ASGITransport；不启动 uvicorn/不占用固定端口。"""
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as ac:
            yield ac


@pytest.fixture()
def runtime(db_conn, tmp_path):
    data_dir = tmp_path / "data"
    (data_dir / "attachments").mkdir(parents=True, exist_ok=True)
    app = create_app(Settings(data_dir=data_dir, dev_insecure=True), db_conn)
    app.state.ctx.credentials._kr = MemoryKeyring()
    app.state.ctx.attachments.data_dir = data_dir
    yield app


async def _register_source(ac: httpx.AsyncClient, path: Path) -> dict:
    resp = await ac.post(
        "/api/attachments",
        json={"source_path": str(path), "source_kind": "desktop_path"},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["attachment"]


def _legacy_copy(app, source: Path, data: bytes) -> dict:
    """历史行副本夹具（source_kind=NULL）：与旧测试同一真实准备路径。"""
    source.write_bytes(data)
    svc = app.state.ctx.attachments
    att = svc.run_prepare(svc.prepare(str(source)).id)
    payload = svc.payload(att)
    assert payload["state"] == "ready", payload
    assert payload.get("stored_path"), payload
    return payload


def _content_url(ref) -> str:
    att_id = ref["id"] if isinstance(ref, dict) else str(ref)
    return f"/api/attachments/{att_id}/content"


async def _verify_token(ac: httpx.AsyncClient, att_id: str, token: str):
    return await ac.get(
        _content_url(att_id), params={"verify": "1", "expected": token}
    )


def _version_header(resp) -> str:
    value = resp.headers.get("x-qio-content-version")
    assert value, f"缺少 X-QIO-Content-Version 响应头：{dict(resp.headers)}"
    return value


def _key(path) -> str:
    return os.path.normcase(os.path.abspath(os.fspath(path)))


def _assert_digest_ran_off_loop(gate: "DigestGate", loop_thread: int) -> None:
    assert gate.calls, (
        "没有观察到真实摘要边界被调用：GET/verify 必须 await 当下真实内容摘要，",
        "不能沿用登记 sha 或永远复用缓存",
    )
    on_loop = [
        {"path": c["path"], "thread_name": c["thread_name"]}
        for c in gate.calls
        if c["thread_id"] == loop_thread
    ]
    assert not on_loop, (
        "摘要在事件循环线程同步执行（会卡住所有交互请求）：", on_loop
    )


async def _wait_tasks_done(tasks, count: int, timeout: float, *, description: str) -> None:
    """显式等待 tasks 中第 count 个完成（asyncio.Event，不轮询、不忽略等待结果）。

    旧实现把 `await _wait_until(...)` 的返回值丢掉：超时后仍继续做计数断言，
    失败信息会绕到「5 != 4」这类下游现象上。现在超时直接显式失败并带出进度。
    """
    if count <= 0:
        raise ValueError("count 必须 > 0")
    done = asyncio.Event()
    seen = {"n": 0}

    def _on_done(_task: asyncio.Task) -> None:
        seen["n"] += 1
        if seen["n"] >= count:
            done.set()

    for task in tasks:
        task.add_done_callback(_on_done)
    try:
        await asyncio.wait_for(done.wait(), timeout=timeout)
    except asyncio.TimeoutError as exc:
        raise AssertionError(
            f"等待超时（{timeout}s）：{description}；"
            f"已完成 {seen['n']}/{len(tasks)} 个任务"
        ) from exc


class DigestGate:
    """真实摘要边界上的受控慢 I/O 闸门与并发观测探针。

    wrapper 最终一定调用原来的 file_identity.content_sha256（真实读盘+hash）；
    闸门只在调用前等待/（可选）在读取前改文件/故障注入，并记录线程、实际 active。

    ``release_timeout`` 只是防挂死上限，不是产品响应预算：测试必须显式
    ``release.set()`` 才放行；真的触发超时会累计 ``timed_out``，用例必须对此失败。
    """

    def __init__(self, release_timeout: float = GATE_RELEASE_TIMEOUT, *, fail_factory=None):
        self.release_timeout = float(release_timeout)
        self.fail_factory = fail_factory or (lambda: OSError("controlled digest read failure"))
        self.lock = threading.RLock()
        self.cond = threading.Condition(self.lock)
        self.release = threading.Event()
        self.paths = None
        self.enabled = True
        self.wait_in_digest = True
        self.calls = []
        self.active = 0
        self.max_active = 0
        self.timed_out = 0
        self.started_paths = []  # 真实进入的 each hook call 次序（不以集合抹掉同路径并发次数）
        self.mutations = {}
        self.mutation_errors = []
        self.fail_remaining = 0

    def add_mutation(self, key: str, callback) -> None:
        with self.lock:
            self.mutations.setdefault(key, []).append(callback)

    def arm(self) -> None:
        """清空观测统计并重新上闸（调用时不应有 active 摘要）。"""
        self.release.clear()
        with self.cond:
            self.calls.clear()
            self.max_active = self.active
            self.started_paths = []
            self.timed_out = 0
            self.cond.notify_all()

    def wait_active(self, count: int, timeout: float) -> bool:
        deadline = time.perf_counter() + timeout
        with self.cond:
            while self.active < count:
                remaining = deadline - time.perf_counter()
                if remaining <= 0:
                    return False
                self.cond.wait(remaining)
            return True

    def enter(self, path, real_fn, args, kwargs):
        key = _key(path)
        rec = {
            "path": key,
            "thread_id": threading.get_ident(),
            "thread_name": threading.current_thread().name,
            "started": time.perf_counter(),
        }
        with self.cond:
            self.calls.append(rec)
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            self.started_paths.append(key)
            self.cond.notify_all()
            target = bool(self.enabled and (self.paths is None or key in self.paths))
        try:
            if target:
                if self.wait_in_digest:
                    released = self.release.wait(self.release_timeout)
                    if not released:
                        with self.cond:
                            self.timed_out += 1
                        rec["timed_out"] = True
                callback = None
                with self.cond:
                    queue = self.mutations.get(key)
                    if queue:
                        callback = queue.pop(0)
                if callback is not None:
                    try:
                        callback(path)
                    except BaseException as exc:  # 装置失败必须显式暴露，不冒充产品行为
                        with self.cond:
                            self.mutation_errors.append(f"{type(exc).__name__}: {exc}")
                        raise
                should_fail = False
                with self.cond:
                    if self.fail_remaining > 0:
                        self.fail_remaining -= 1
                        should_fail = True
                if should_fail:
                    rec["failed"] = True
                    raise self.fail_factory()
            result = real_fn(path, *args, **kwargs)
            rec["hashed"] = bool(result)
            return result
        except BaseException as exc:
            rec["error"] = type(exc).__name__
            raise
        finally:
            rec["elapsed_ms"] = round((time.perf_counter() - rec["started"]) * 1000.0, 3)
            with self.cond:
                self.active -= 1
                self.cond.notify_all()


def _install_digest_hook(monkeypatch, gate: DigestGate):
    """把闸门同时装在实际摘要函数的模块引用与 attachments 的导入绑定上。"""
    original = file_identity_module.content_sha256

    def hooked(path, *args, **kwargs):
        return gate.enter(path, original, args, kwargs)

    monkeypatch.setattr(file_identity_module, "content_sha256", hooked)
    monkeypatch.setattr(attachments_module, "content_sha256", hooked)
    if hasattr(server_module, "content_sha256"):
        monkeypatch.setattr(server_module, "content_sha256", hooked)
    return original


async def _preflight_gated_get(ac, url: str, gate: DigestGate, loop_thread: int):
    """确认慢 GET 在 worker 里被闸住（RED 时同步实现在 loop 里超时，快速失败）。"""
    task = asyncio.create_task(ac.get(url))
    held = False
    reached = False
    try:
        reached = await asyncio.to_thread(gate.wait_active, 1, OBSERVE_TIMEOUT + 2.0)
        with gate.lock:
            held = bool(gate.active > 0 and gate.timed_out == 0)
    finally:
        gate.release.set()
        resp = await asyncio.wait_for(task, timeout=15.0)
    _assert_digest_ran_off_loop(gate, loop_thread)
    assert reached and held, (
        "摘要没有在 worker 中保持计算（可能仍在事件循环同步执行）：",
        {"reached": reached, "held": held, "active": gate.active, "timed_out": gate.timed_out},
    )
    assert resp.status_code == 200, resp.text
    return resp


class FakeGateway:
    """与旧授权测试相同的网关桩：只按预设 verdict 返回记录 effect，不做判定。"""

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


# ---------------------------------------------------------------------------
# 1) worker 线程 / 事件循环推进
# ---------------------------------------------------------------------------


async def test_digest_worker_thread_and_light_requests_progress(runtime, tmp_path, monkeypatch):
    data = _png(b"slow-digest", 256 * 1024)
    source = tmp_path / "慢摘要-探针.png"
    source.write_bytes(data)
    async with _live(runtime) as ac:
        ref = await _register_source(ac, source)
        url = _content_url(ref)
        gate = DigestGate(GATE_RELEASE_TIMEOUT)
        _install_digest_hook(monkeypatch, gate)
        loop_thread = threading.get_ident()
        ticks = 0

        async def heartbeat():
            nonlocal ticks
            while True:
                await asyncio.sleep(0.01)
                ticks += 1

        hb = asyncio.create_task(heartbeat())
        slow = asyncio.create_task(ac.get(url))
        held = False
        before = after = None
        health = None
        health_ms = None
        try:
            await asyncio.to_thread(gate.wait_active, 1, OBSERVE_TIMEOUT + 2.0)
            with gate.lock:
                held = bool(gate.active > 0 and gate.timed_out == 0)
            if held:
                before = ticks
                await asyncio.sleep(0.25)
                after = ticks
                t0 = time.perf_counter()
                health = await asyncio.wait_for(ac.get("/api/health"), timeout=1.0)
                health_ms = (time.perf_counter() - t0) * 1000.0
        finally:
            gate.release.set()
            hb.cancel()
            try:
                await hb
            except asyncio.CancelledError:
                pass
            resp = await asyncio.wait_for(slow, timeout=15.0)
        _assert_digest_ran_off_loop(gate, loop_thread)
        assert held, (
            "慢摘要期间 worker 没有被观测到保持计算：摘要可能仍在事件循环同步执行；",
            {"timed_out": gate.timed_out, "active_now": gate.active},
        )
        assert before is not None and after is not None and after > before, (
            "慢摘要把事件循环心跳卡住了：", {"before": before, "after": after}
        )
        assert health is not None and health.status_code == 200, "慢摘要期间轻量 /api/health 没有返回"
        assert health_ms is not None and health_ms < 800.0, (
            "慢摘要期间轻量 /api/health 延迟过高：", health_ms
        )
        assert resp.status_code == 200 and resp.content == data
        assert resp.headers["cache-control"] == "no-store"
        assert resp.headers["x-content-type-options"] == "nosniff"
        token = _version_header(resp)
        verified = await _verify_token(ac, ref["id"], token)
        assert verified.status_code == 200, verified.text
        body = verified.json()
        assert body["ok"] is True and body["unchanged"] is True and body["content_version"] == token


# ---------------------------------------------------------------------------
# 2) 并发 verify：实际峰值 <=2，总准入 <=8（多余立即保守拒绝）
# ---------------------------------------------------------------------------


async def test_concurrent_verify_peak_two_and_total_admitted_eight(runtime, tmp_path, monkeypatch):
    data = _png(b"concurrent-verify", 96 * 1024)
    source = tmp_path / "并发校验.png"
    source.write_bytes(data)
    async with _live(runtime) as ac:
        ref = await _register_source(ac, source)
        url = _content_url(ref)
        initial = await ac.get(url)
        assert initial.status_code == 200 and initial.content == data
        token0 = _version_header(initial)
        gate = DigestGate(GATE_RELEASE_TIMEOUT)
        _install_digest_hook(monkeypatch, gate)
        loop_thread = threading.get_ident()
        await _preflight_gated_get(ac, url, gate, loop_thread)
        gate.arm()
        tasks = [
            asyncio.create_task(ac.get(url, params={"verify": "1", "expected": token0}))
            for _ in range(20)
        ]
        try:
            reached = await asyncio.to_thread(gate.wait_active, 2, 3.0)
            await _wait_tasks_done(
                tasks, 12, 2.5, description="20 个并发 verify 应立即拒绝 12 个（准入 8）"
            )
            await asyncio.sleep(0.15)
            with gate.lock:
                active_at_hold = gate.active
                max_at_hold = gate.max_active
                timed_out = gate.timed_out
                started_at_hold = len(gate.calls)
                started_paths_at_hold = len(set(gate.started_paths))  # 同一路径并发两次必须算 2 个真实开始
                started_calls_at_hold = list(gate.started_paths)
            early = [t for t in tasks if t.done()]
            done_early_count = len(early)
            early_responses = [t.result() for t in early]
        finally:
            gate.release.set()
            responses = await asyncio.wait_for(asyncio.gather(*tasks), timeout=30.0)
        _assert_digest_ran_off_loop(gate, loop_thread)
        assert reached and timed_out == 0, "慢摘要没有在 worker 里并发保持"
        assert active_at_hold == 2 and max_at_hold == 2, (
            "实际执行中的摘要峰值必须恰为 2（上限 2）：",
            {"active": active_at_hold, "max": max_at_hold},
        )
        assert started_at_hold == 2 and len(started_calls_at_hold) == 2, (
            "闸门按住 2 个 worker 时只能有 2 个摘要真正开始：",
            {"calls": started_at_hold, "call_paths": started_calls_at_hold},
        )
        assert started_paths_at_hold == 1, (
            "同一附件的两个并发 verify 各自真实进入摘要（经过相同路径），不能合并成一个结果：",
            started_calls_at_hold,
        )
        assert len(set(started_calls_at_hold)) == 1, (
            "并发 20 个 verify 应对同一份源文件真实摘要（不是不同文件）：",
            started_calls_at_hold,
        )
        assert done_early_count == 12, (
            "20 个并发 verify 在超载时应立即拒绝 12 个（准入 8 = 2 执行 + 6 排队）：",
            done_early_count,
        )
        assert len(early_responses) == 12
        for resp in early_responses:
            assert resp.status_code == 200, resp.text
            body = resp.json()
            assert body["ok"] is True and body["unchanged"] is False and body["content_version"] == ""
            assert resp.headers["cache-control"] == "no-store"
            assert resp.headers["x-content-type-options"] == "nosniff"
            assert len(resp.content) < 1024 and data not in resp.content
        assert len(responses) == 20
        accepted = [r for r in responses if r.json()["content_version"]]
        refused = [r for r in responses if r.json()["content_version"] == ""]
        assert len(accepted) == 8 and len(refused) == 12, (len(accepted), len(refused))
        for resp in accepted:
            assert resp.status_code == 200, resp.text
            body = resp.json()
            assert body["ok"] is True and body["unchanged"] is True
            assert body["content_version"] == token0
            assert resp.headers["cache-control"] == "no-store"
            assert resp.headers["x-content-type-options"] == "nosniff"
            assert len(resp.content) < 1024 and data not in resp.content
        for resp in refused:
            assert resp.status_code == 200
            assert resp.json()["unchanged"] is False and resp.json()["content_version"] == ""
        assert len(gate.calls) == 8, "只允许被准入的 8 个摘要真正执行，排队 6 个不提前进入真实读盘"
        with gate.lock:
            assert gate.max_active == 2 and gate.active == 0
            assert gate.timed_out == 0


# ---------------------------------------------------------------------------
# 3) 取消执行中的摘要：槽位只随 worker 真正结束释放，不泄漏/不误投结果
# ---------------------------------------------------------------------------


async def test_cancel_running_digest_keeps_slot_until_worker_finishes_then_recovers(
    runtime, tmp_path, monkeypatch
):
    data = _png(b"cancel-running", 32 * 1024)
    source = tmp_path / "取消执行中.png"
    source.write_bytes(data)
    async with _live(runtime) as ac:
        ref = await _register_source(ac, source)
        url = _content_url(ref)
        initial = await ac.get(url)
        assert initial.status_code == 200 and initial.content == data
        token0 = _version_header(initial)
        gate = DigestGate(GATE_RELEASE_TIMEOUT)
        _install_digest_hook(monkeypatch, gate)
        loop_thread = threading.get_ident()
        await _preflight_gated_get(ac, url, gate, loop_thread)
        gate.arm()
        params = {"verify": "1", "expected": token0}
        worker_a = asyncio.create_task(ac.get(url, params=params))
        worker_b = asyncio.create_task(ac.get(url, params=params))
        extra_tasks = []
        resp_b = None
        extra_responses = []
        done_extra = []
        active_after_cancel = None
        active_at_extra = None
        calls_at_extra = 0
        timed_out_at_extra = 0
        reached = False
        try:
            reached = await asyncio.to_thread(gate.wait_active, 2, 3.0)
            assert reached, "两个慢 verify 没有同时进入 worker 摘要"
            with pytest.raises(asyncio.CancelledError):
                worker_a.cancel()
                await worker_a
            await asyncio.sleep(0.05)
            with gate.lock:
                active_after_cancel = gate.active
            assert active_after_cancel == 2, (
                "取消 awaiter 后，已经进入线程的摘要仍实际在执行，active 必须保持 2：",
                active_after_cancel,
            )
            extra_tasks = [
                asyncio.create_task(ac.get(url, params=params)) for _ in range(8)
            ]
            await _wait_tasks_done(
                extra_tasks,
                2,
                2.5,
                description="取消执行中的 A 后，8 个新 verify 应立即拒绝 2 个",
            )
            await asyncio.sleep(0.1)
            done_extra = [t for t in extra_tasks if t.done()]
            with gate.lock:
                active_at_extra = gate.active
                calls_at_extra = len(gate.calls)
                timed_out_at_extra = gate.timed_out
        finally:
            gate.release.set()
            if worker_b is not None:
                resp_b = await asyncio.wait_for(worker_b, timeout=20.0)
            if extra_tasks:
                extra_responses = await asyncio.wait_for(
                    asyncio.gather(*extra_tasks), timeout=30.0
                )
        _assert_digest_ran_off_loop(gate, loop_thread)
        assert reached and active_at_extra == 2, "取消执行中的等待者不得提前释放 active 槽位"
        assert timed_out_at_extra == 0, (
            "闸门在观测窗口内自释放（已记 timed_out）：不能用提前完成的请求做准入计数：",
            {
                "active": active_at_extra,
                "calls": calls_at_extra,
                "timed_out": timed_out_at_extra,
            },
        )
        assert calls_at_extra == 2, (
            "放行前只应有 A（已取消但线程仍在跑）与 B 两个摘要真正开始：",
            {"calls": calls_at_extra, "active": active_at_extra},
        )
        assert len(done_extra) == 2, (
            "取消仍在执行的 A 后，B+worker A 仍占 2 个 active；8 个新 verify 只能入队 6 个、立即拒绝 2 个：",
            len(done_extra),
        )
        for resp in done_extra:
            if isinstance(resp, asyncio.Task):
                resp = resp.result()
            assert resp.status_code == 200
            body = resp.json()
            assert body["ok"] is True and body["unchanged"] is False and body["content_version"] == ""
        assert resp_b is not None and resp_b.status_code == 200
        b_body = resp_b.json()
        assert b_body["ok"] is True and b_body["unchanged"] is True and b_body["content_version"] == token0
        accepted_extra = [r for r in extra_responses if r.json()["content_version"]]
        refused_extra = [r for r in extra_responses if r.json()["content_version"] == ""]
        assert len(accepted_extra) == 6 and len(refused_extra) == 2, (
            "取消执行中不得提前释放准入：已取消 A 的线程结束前只应新准入 6 个；",
            len(accepted_extra), len(refused_extra),
        )
        for resp in accepted_extra:
            assert resp.status_code == 200
            body = resp.json()
            assert body["ok"] is True and body["unchanged"] is True and body["content_version"] == token0
        for resp in refused_extra:
            assert resp.status_code == 200
            assert resp.json()["unchanged"] is False and resp.json()["content_version"] == ""
        with gate.lock:
            assert gate.max_active == 2 and gate.active == 0
            assert len(gate.calls) == 8, (
                "实际摘要 = A(已取消但线程跑完，结果丢弃) + B + 6 个新增；不得泄漏/复用结果：",
                len(gate.calls),
            )
        # 稳定后容量完全恢复（未泄漏槽位或失败计数）
        gate.arm()
        batch = [
            asyncio.create_task(ac.get(url, params=params)) for _ in range(12)
        ]
        done_before_release = 0
        active_batch = 0
        max_batch = 0
        calls_at_hold = 0
        timed_out_at_hold = 0
        held_responses = []
        try:
            reached2 = await asyncio.to_thread(gate.wait_active, 2, 3.0)
            assert reached2, "恢复后的 12 并发没有 2 个摘要同时进入 worker"
            await _wait_tasks_done(
                batch,
                4,
                2.5,
                description="稳定后 12 个并发 verify 应立即拒绝 4 个（恢复准入 8）",
            )
            await asyncio.sleep(0.1)
            held_tasks = [t for t in batch if t.done()]
            done_before_release = len(held_tasks)
            held_responses = [t.result() for t in held_tasks]
            with gate.lock:
                active_batch = gate.active
                max_batch = gate.max_active
                calls_at_hold = len(gate.calls)
                timed_out_at_hold = gate.timed_out
        finally:
            gate.release.set()
            batch_responses = await asyncio.wait_for(asyncio.gather(*batch), timeout=30.0)
        _assert_digest_ran_off_loop(gate, loop_thread)
        assert reached2 and active_batch == 2 and max_batch == 2
        assert timed_out_at_hold == 0, (
            "闸门在观测窗口内自释放（已记 timed_out）：提前完成的请求会把计数读成多准入：",
            {
                "active": active_batch,
                "max": max_batch,
                "calls": calls_at_hold,
                "timed_out": timed_out_at_hold,
                "done": done_before_release,
            },
        )
        assert calls_at_hold == 2, (
            "放行前只应有 2 个摘要真正开始，其余 6 个仍在排队：",
            {"calls": calls_at_hold, "active": active_batch},
        )
        assert done_before_release == 4, ("12 并发恢复后应仍只准入 8 个：", done_before_release)
        assert len(held_responses) == 4
        for resp in held_responses:
            assert resp.status_code == 200, resp.text
            body = resp.json()
            assert body["ok"] is True and body["unchanged"] is False and body["content_version"] == ""
        resumed = [r for r in batch_responses if r.json()["content_version"]]
        rejected = [r for r in batch_responses if r.json()["content_version"] == ""]
        assert len(resumed) == 8 and len(rejected) == 4
        for resp in resumed:
            assert resp.status_code == 200
            body = resp.json()
            assert body["ok"] is True and body["unchanged"] is True and body["content_version"] == token0
        with gate.lock:
            assert gate.active == 0 and gate.max_active == 2 and len(gate.calls) == 8


# ---------------------------------------------------------------------------
# 4) 取消排队中的摘要：立即撤出队列并释放准入，不迟到执行
# ---------------------------------------------------------------------------


async def test_cancel_queued_digest_withdraws_job_and_frees_admission(
    runtime, tmp_path, monkeypatch
):
    # 每个附件必须有自己的内容，verify(expected=token0) 才可以判「当前内容等于 token0」。
    payloads = [_png(f"cancel-queued-{index}".encode("ascii"), 4096) for index in range(11)]
    assert len(set(payloads)) == 11
    paths = []
    for index in range(11):
        path = tmp_path / f"排队-{index}.png"
        path.write_bytes(payloads[index])
        paths.append(path)
    urls_by_index = []
    keys = []
    for path in paths:
        keys.append(_key(path))
    async with _live(runtime) as ac:
        refs = []
        for path in paths:
            refs.append(await _register_source(ac, path))
        urls = [_content_url(ref) for ref in refs]
        tokens = []
        for index in range(11):
            resp0 = await ac.get(urls[index])
            assert resp0.status_code == 200 and resp0.content == payloads[index]
            tokens.append(_version_header(resp0))
        assert len(set(tokens)) == 11, "11 个不同文件应有 11 个不同的当前版本"
        gate = DigestGate(GATE_RELEASE_TIMEOUT)
        _install_digest_hook(monkeypatch, gate)
        loop_thread = threading.get_ident()
        await _preflight_gated_get(ac, urls[0], gate, loop_thread)
        gate.arm()
        tasks = []
        for index in range(10):
            params = {"verify": "1", "expected": tokens[index]}
            tasks.append(asyncio.create_task(ac.get(urls[index], params=params)))
            await asyncio.sleep(0)
        await _wait_tasks_done(
            tasks, 2, 2.5, description="10 个 verify 应立即拒绝 2 个（准入 8）"
        )
        await asyncio.sleep(0.1)
        pending = [(i, t) for i, t in enumerate(tasks) if not t.done()]
        with gate.lock:
            started_before = set(gate.started_paths)
            active_now = gate.active
            max_now = gate.max_active
        assert len(pending) == 8, ("10 个 verify 应 2 执行 + 6 排队 + 2 立即拒绝：", len(pending))
        cancel_item = next(
            ((i, t) for i, t in pending if keys[i] not in started_before), None
        )
        assert cancel_item is not None, "没有找到仍在排队、尚未开始摘要的请求"
        cancel_index, cancel_task = cancel_item
        cancel_key = keys[cancel_index]
        new_index = 10
        new_task = None
        new_done_before_release = None
        remaining = []
        new_response = None
        try:
            with pytest.raises(asyncio.CancelledError):
                cancel_task.cancel()
                await cancel_task
            new_task = asyncio.create_task(
                ac.get(urls[new_index], params={"verify": "1", "expected": tokens[new_index]})
            )
            await asyncio.sleep(0.25)
            new_done_before_release = new_task.done()
            with gate.lock:
                active_before_release = gate.active
            assert active_before_release == active_now == 2
        finally:
            gate.release.set()
            remaining = [t for i, t in enumerate(tasks) if i != cancel_index]
            if new_task is not None:
                remaining = remaining + [new_task]
            all_responses = await asyncio.wait_for(asyncio.gather(*remaining), timeout=30.0)
        _assert_digest_ran_off_loop(gate, loop_thread)
        assert len(pending) == 8 and active_now == 2 and max_now == 2
        new_response = all_responses[-1] if new_task is not None else None
        if new_task is not None:
            assert new_done_before_release is False, (
                "取消排队中的任务后新请求应立刻补入队列等待，而不是因队列未撤回被拒绝：",
                new_done_before_release,
            )
            assert new_response is not None and new_response.status_code == 200
            new_body = new_response.json()
            assert new_body["ok"] is True and new_body["unchanged"] is True
            assert new_body["content_version"] == tokens[new_index]
        if new_task is not None:
            initial_responses = list(all_responses[:-1])
        else:
            initial_responses = list(all_responses)
        accepted_initial = [r for r in initial_responses if r.json()["content_version"]]
        refused_initial = [r for r in initial_responses if r.json()["content_version"] == ""]
        assert len(initial_responses) == 9
        assert len(accepted_initial) == 7 and len(refused_initial) == 2, (
            "取消的排队任务不得迟到执行；剩余原始任务应 7 个准入成功 + 2 个立即拒绝：",
            len(accepted_initial), len(refused_initial),
        )
        remaining_indices = [i for i in range(10) if i != cancel_index]
        assert len(remaining_indices) == 9
        for index_of_original, resp in zip(remaining_indices, initial_responses):
            assert resp.status_code == 200
            body = resp.json()
            assert body["ok"] is True
            if body["content_version"]:
                assert body["unchanged"] is True and body["content_version"] == tokens[index_of_original]
            else:
                assert body["unchanged"] is False
        for resp in refused_initial:
            assert resp.status_code == 200
            body = resp.json()
            assert body["ok"] is True and body["unchanged"] is False and body["content_version"] == ""
        with gate.lock:
            final_started = list(gate.started_paths)
            assert gate.max_active == 2 and gate.active == 0
            assert len(gate.calls) == 8, ("实际执行的摘要应为 2+5+1=8：", len(gate.calls))
        assert cancel_key not in final_started, (
            "已取消的排队任务在放行后仍然开始读盘/计算（未撤出队列）：", cancel_key
        )
        assert all(not (c["path"] == cancel_key) for c in gate.calls)


# ---------------------------------------------------------------------------
# 5) 计算失败：无复用 token、GET 兼容仍 200、槽位不泄漏
# ---------------------------------------------------------------------------


async def test_digest_failure_returns_no_token_and_releases_admission(
    runtime, tmp_path, monkeypatch
):
    data = _png(b"digest-failure", 24 * 1024)
    source = tmp_path / "摘要失败.png"
    source.write_bytes(data)
    async with _live(runtime) as ac:
        ref = await _register_source(ac, source)
        url = _content_url(ref)
        initial = await ac.get(url)
        assert initial.status_code == 200 and initial.content == data
        token0 = _version_header(initial)
        gate = DigestGate(GATE_RELEASE_TIMEOUT)
        _install_digest_hook(monkeypatch, gate)
        gate.release.set()  # 失败注入不等待；闸门只用于真实摘要峰值
        loop_thread = threading.get_ident()
        gate.fail_remaining = 1
        failed_get = await ac.get(url)
        assert failed_get.status_code == 200, failed_get.text
        assert failed_get.content == data
        assert failed_get.headers["x-content-type-options"] == "nosniff"
        assert failed_get.headers["cache-control"] == "no-store"
        assert str(failed_get.headers.get("content-type", "")).startswith("image/png")
        assert not failed_get.headers.get("x-qio-content-version"), (
            "摘要失败不得返回可复用版本：", dict(failed_get.headers),
        )
        _assert_digest_ran_off_loop(gate, loop_thread)
        assert len(gate.calls) == 1 and gate.calls[0].get("failed") is True
        with gate.lock:
            assert gate.active == 0
        gate.fail_remaining = 7
        failed_verifies = [await _verify_token(ac, ref["id"], token0) for _ in range(7)]
        for resp in failed_verifies:
            assert resp.status_code == 200, resp.text
            assert resp.headers["cache-control"] == "no-store"
            assert resp.headers["x-content-type-options"] == "nosniff"
            body = resp.json()
            assert body["ok"] is True and body["unchanged"] is False and body["content_version"] == ""
            assert len(resp.content) < 1024 and data not in resp.content
        assert len(gate.calls) == 8 and all(c.get("failed") is True for c in gate.calls)
        _assert_digest_ran_off_loop(gate, loop_thread)
        with gate.lock:
            assert gate.active == 0 and gate.max_active <= 2 and gate.fail_remaining == 0
        # 故障不是永久缓存，也不得消耗槽位：恢复后 10 并发仍只准入 8（2 执行 + 6 排队）
        gate.arm()
        tasks = [
            asyncio.create_task(ac.get(url, params={"verify": "1", "expected": token0}))
            for _ in range(10)
        ]
        done_before_release = 0
        active_at_hold = max_at_hold = 0
        try:
            reached = await asyncio.to_thread(gate.wait_active, 2, 3.0)
            await _wait_tasks_done(
                tasks, 2, 2.5, description="恢复后 10 个并发 verify 应立即拒绝 2 个（准入 8）"
            )
            await asyncio.sleep(0.1)
            done_before_release = sum(t.done() for t in tasks)
            with gate.lock:
                active_at_hold = gate.active
                max_at_hold = gate.max_active
        finally:
            gate.release.set()
            responses = await asyncio.wait_for(asyncio.gather(*tasks), timeout=30.0)
        _assert_digest_ran_off_loop(gate, loop_thread)
        assert reached and active_at_hold == 2 and max_at_hold == 2
        assert done_before_release == 2, ("恢复后超载应立即拒绝 2 个：", done_before_release)
        accepted = [r for r in responses if r.json()["content_version"]]
        refused = [r for r in responses if r.json()["content_version"] == ""]
        assert len(accepted) == 8 and len(refused) == 2
        for resp in accepted:
            assert resp.status_code == 200
            body = resp.json()
            assert body["ok"] is True and body["unchanged"] is True and body["content_version"] == token0
        for resp in refused:
            assert resp.status_code == 200
            body = resp.json()
            assert body["ok"] is True and body["unchanged"] is False and body["content_version"] == ""
        assert len(gate.calls) == 8 and not any(c.get("failed") for c in gate.calls)
        with gate.lock:
            assert gate.active == 0 and gate.max_active == 2


# ---------------------------------------------------------------------------
# 6) 摘要计算期间文件变化（源引用与历史副本统一）→ 保守空版本
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["source", "copy"])
async def test_change_during_digest_returns_empty_version_for_verify_and_get(
    runtime, tmp_path, monkeypatch, kind
):
    v1 = _png(b"during-v1", 8192)
    v2 = _png(b"during-v2", 8192)
    v3 = _png(b"during-v3", 8192)
    assert len(v1) == len(v2) == len(v3) and len({v1, v2, v3}) == 3
    async with _live(runtime) as ac:
        if kind == "source":
            target = tmp_path / "期间变化-源.png"
            target.write_bytes(v1)
            ref = await _register_source(ac, target)
        else:
            source = tmp_path / "期间变化-副本源.png"
            source.write_bytes(v1)
            ref = _legacy_copy(runtime, source, v1)
            target = Path(ref["stored_path"])
        url = _content_url(ref)
        first = await ac.get(url)
        assert first.status_code == 200 and first.content == v1
        token1 = _version_header(first)
        gate = DigestGate(GATE_RELEASE_TIMEOUT)
        _install_digest_hook(monkeypatch, gate)
        loop_thread = threading.get_ident()
        key = _key(target)
        original = target.stat()
        assert target.read_bytes() == v1

        def mutation(new_bytes: bytes, mtime_delta_s: int):
            def apply(_path=None):
                with open(target, "r+b") as handle:
                    handle.seek(0)
                    handle.write(new_bytes)
                    handle.truncate()
                os.utime(target, ns=(original.st_atime_ns, original.st_mtime_ns + mtime_delta_s * 1_000_000_000))

            return apply

        gate.add_mutation(key, mutation(v2, 2))
        gate.add_mutation(key, mutation(v3, 4))
        gate.arm()
        verify_task = asyncio.create_task(_verify_token(ac, ref["id"], token1))
        reached_verify = False
        held_verify = False
        try:
            reached_verify = await asyncio.to_thread(gate.wait_active, 1, OBSERVE_TIMEOUT + 0.8)
            with gate.lock:
                held_verify = bool(gate.active > 0 and gate.timed_out == 0)
        finally:
            gate.release.set()
            vr = await asyncio.wait_for(verify_task, timeout=20.0)
        assert not gate.mutation_errors, gate.mutation_errors
        _assert_digest_ran_off_loop(gate, loop_thread)
        assert reached_verify and held_verify, "计算期间变化的 verify 没有在 worker 保持执行"
        assert target.read_bytes() == v2, "装置：计算期间应已实际改写文件"
        assert vr.status_code == 200, vr.text
        assert vr.headers["cache-control"] == "no-store"
        assert vr.headers["x-content-type-options"] == "nosniff"
        vb = vr.json()
        assert vb["ok"] is True and vb["unchanged"] is False and vb["content_version"] == "", (
            "摘要计算期间文件已变化，verify 不得返回可复用版本：", vb,
        )
        assert len(vr.content) < 1024
        # 第二次 GET：计算期间再次变化 → 不返回版本头，仍兼容返回完整字节
        gate.release.clear()
        with gate.lock:
            gate.timed_out = 0
        get_task = asyncio.create_task(ac.get(url))
        reached_get = False
        held_get = False
        try:
            reached_get = await asyncio.to_thread(gate.wait_active, 1, OBSERVE_TIMEOUT + 0.8)
            with gate.lock:
                held_get = bool(gate.active > 0 and gate.timed_out == 0)
        finally:
            gate.release.set()
            gr = await asyncio.wait_for(get_task, timeout=20.0)
        assert not gate.mutation_errors, gate.mutation_errors
        _assert_digest_ran_off_loop(gate, loop_thread)
        assert reached_get and held_get, "计算期间变化的 GET 没有在 worker 保持执行"
        assert target.read_bytes() == v3, "装置：GET 计算期间应已实际改写文件"
        assert gr.status_code == 200, gr.text
        assert not gr.headers.get("x-qio-content-version"), (
            "摘要期间变化 → GET 不带可复用版本头：", dict(gr.headers),
        )
        assert gr.content in (v2, v3), "GET 仍应返回完整、单一版本的字节（不是混合/截断）"
        assert gr.headers["cache-control"] == "no-store"
        assert gr.headers["x-content-type-options"] == "nosniff"
        # 稳定后再请求：必须重新计算真实当前内容摘要+身份，产生新 token 并与 verify 一致
        gate.enabled = False
        fresh = await ac.get(url)
        assert fresh.status_code == 200 and fresh.content == v3
        token2 = _version_header(fresh)
        assert token2 != token1
        mismatch = await _verify_token(ac, ref["id"], token1)
        assert mismatch.status_code == 200
        mb = mismatch.json()
        assert mb["ok"] is True and mb["unchanged"] is False and mb["content_version"] == token2
        matched = await _verify_token(ac, ref["id"], token2)
        assert matched.status_code == 200
        rb = matched.json()
        assert rb["ok"] is True and rb["unchanged"] is True and rb["content_version"] == token2
        _assert_digest_ran_off_loop(gate, loop_thread)


# ---------------------------------------------------------------------------
# 7) 运行时下授权顺序不变：deny/approve 根本不计算摘要；allow 才由 worker 计算
# ---------------------------------------------------------------------------


async def test_authorization_precedes_digest_and_allow_runs_in_worker(
    runtime, tmp_path, monkeypatch
):
    data = _png(b"auth-runtime", 4096)
    source = tmp_path / "授权顺序-图.png"
    source.write_bytes(data)
    async with _live(runtime) as ac:
        ref = await _register_source(ac, source)
        url = _content_url(ref)
        gate = DigestGate(GATE_RELEASE_TIMEOUT)
        _install_digest_hook(monkeypatch, gate)
        gate.release.set()
        ctx = runtime.state.ctx
        original_gateway = getattr(ctx, "authorization", None)
        loop_thread = threading.get_ident()
        try:
            for verdict, status in (("deny", 403), ("approve", 409)):
                gw = FakeGateway(verdict, f"{verdict}-runtime-reason")
                ctx.authorization = gw
                gate.arm()
                gate.release.set()
                r1 = await ac.get(url)
                r2 = await _verify_token(ac, ref["id"], "any-expected")
                assert r1.status_code == status, r1.text
                assert r2.status_code == status, r2.text
                for resp in (r1, r2):
                    assert not resp.headers.get("x-qio-content-version")
                    assert "content_version" not in resp.text
                    assert data not in resp.content
                if verdict == "approve":
                    detail = r1.json().get("detail")
                    assert isinstance(detail, dict) and detail.get("code") == "pending_approval"
                    detail2 = r2.json().get("detail")
                    assert isinstance(detail2, dict) and detail2.get("code") == "pending_approval"
                assert len(gw.effects) == 2, "两次请求都必须真的经过统一授权网关"
                assert gate.calls == [], f"{verdict} 在授权前/未允许不得计算摘要：{gate.calls}"
            allow = FakeGateway("allow")
            ctx.authorization = allow
            gate.arm()
            gate.release.set()
            ok = await ac.get(url)
            assert ok.status_code == 200 and ok.content == data
            token = _version_header(ok)
            okv = await _verify_token(ac, ref["id"], token)
            assert okv.status_code == 200, okv.text
            body = okv.json()
            assert body["ok"] is True and body["unchanged"] is True and body["content_version"] == token
            assert len(allow.effects) == 2
            assert len(gate.calls) >= 2, "allow 之后 GET 与 verify 必须各自重新计算当下真实摘要"
            _assert_digest_ran_off_loop(gate, loop_thread)
        finally:
            ctx.authorization = original_gateway


# ---------------------------------------------------------------------------
# 8) R5：历史副本不能沿用登记 sha；原地等长篡改并恢复 mtime 必须换 token
# ---------------------------------------------------------------------------


async def test_legacy_copy_same_length_in_place_tamper_with_restored_mtime_changes_token(
    runtime, tmp_path
):
    v1 = _png(b"copy-v1", 4096)
    v2 = _png(b"copy-v2", 4096)
    assert len(v1) == len(v2) and v1 != v2
    source = tmp_path / "历史副本-被篡改.png"
    async with _live(runtime) as ac:
        copy = _legacy_copy(runtime, source, v1)
        stored = Path(copy["stored_path"])
        assert stored.read_bytes() == v1
        url = _content_url(copy)
        first = await ac.get(url)
        assert first.status_code == 200 and first.content == v1
        t1 = _version_header(first)
        before = stored.stat()
        ident_before = identity_of(stored)
        assert ident_before is not None
        # 同一 inode/file_id 原地等长改写，再把 mtime 恢复原值（登记 sha 仍是 v1）
        with open(stored, "r+b") as handle:
            handle.seek(0)
            handle.write(v2)
            handle.truncate()
        os.utime(stored, ns=(before.st_atime_ns, before.st_mtime_ns))
        after = stored.stat()
        ident_after = identity_of(stored)
        assert after.st_size == before.st_size and after.st_mtime_ns == before.st_mtime_ns
        assert ident_after is not None and ident_after.key == ident_before.key
        assert ident_after.birth_key == ident_before.birth_key
        assert stored.read_bytes() == v2
        second = await ac.get(url)
        assert second.status_code == 200 and second.content == v2
        t2 = _version_header(second)
        assert t2 != t1, (
            "副本原地等长篡改并恢复 mtime 后 token 不得沿用旧值（登记 sha 不能冒充当下内容）：",
            {"t1": t1[:16], "t2": t2[:16]},
        )
        mismatch = await _verify_token(ac, copy["id"], t1)
        assert mismatch.status_code == 200, mismatch.text
        assert mismatch.headers["cache-control"] == "no-store"
        assert mismatch.headers["x-content-type-options"] == "nosniff"
        mb = mismatch.json()
        assert mb["ok"] is True and mb["unchanged"] is False and mb["content_version"] == t2, mb
        matched = await _verify_token(ac, copy["id"], t2)
        assert matched.status_code == 200 and matched.json()["unchanged"] is True
        assert matched.json()["content_version"] == t2
        assert len(mismatch.content) < 1024 and v2 not in mismatch.content
        third = await ac.get(url)
        assert third.status_code == 200 and third.content == v2
        assert _version_header(third) == t2, "内容与身份稳定时同一文件 token 必须相同"


# ---------------------------------------------------------------------------
# 9) 源引用/历史副本：GET 与 verify 一致；mtime-only 与同字节替换都换 token
#    （同时要求每次 GET/verify 当下重算，且摘要在 worker）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["source", "copy"])
async def test_get_verify_agree_across_mtime_and_same_bytes_replacement(
    runtime, tmp_path, monkeypatch, kind
):
    data = _png(b"agree-identity", 8192)
    async with _live(runtime) as ac:
        if kind == "source":
            target = tmp_path / "一致-源.png"
            target.write_bytes(data)
            ref = await _register_source(ac, target)
        else:
            source = tmp_path / "一致-副本源.png"
            source.write_bytes(data)
            ref = _legacy_copy(runtime, source, data)
            target = Path(ref["stored_path"])
        url = _content_url(ref)
        gate = DigestGate(GATE_RELEASE_TIMEOUT)
        gate.release.set()
        _install_digest_hook(monkeypatch, gate)
        loop_thread = threading.get_ident()
        first = await ac.get(url)
        assert first.status_code == 200 and first.content == data
        t1 = _version_header(first)
        matched = await _verify_token(ac, ref["id"], t1)
        assert matched.status_code == 200, matched.text
        assert matched.headers["cache-control"] == "no-store"
        assert matched.headers["x-content-type-options"] == "nosniff"
        assert matched.json()["unchanged"] is True and matched.json()["content_version"] == t1
        wrong = await _verify_token(ac, ref["id"], "not-this-token")
        assert wrong.status_code == 200
        assert wrong.json()["unchanged"] is False and wrong.json()["content_version"] == t1
        again = await ac.get(url)
        assert again.status_code == 200 and again.content == data
        assert _version_header(again) == t1, "未变化同一文件 token 必须稳定"
        _assert_digest_ran_off_loop(gate, loop_thread)
        assert len(gate.calls) >= 4, ("每次默认 GET 与 verify 都要重算当下真实摘要：", len(gate.calls))
        original = target.stat()
        os.utime(target, ns=(original.st_atime_ns, original.st_mtime_ns + 2_000_000_000))
        mtime_get = await ac.get(url)
        assert mtime_get.status_code == 200 and mtime_get.content == data
        tm = _version_header(mtime_get)
        assert tm != t1, "只改 mtime 也必须改变 token（身份/stat 事实变化）"
        vm_old = await _verify_token(ac, ref["id"], t1)
        assert vm_old.status_code == 200
        assert vm_old.json()["unchanged"] is False and vm_old.json()["content_version"] == tm
        vm_new = await _verify_token(ac, ref["id"], tm)
        assert vm_new.status_code == 200 and vm_new.json()["unchanged"] is True
        assert vm_new.json()["content_version"] == tm
        # 同字节新文件替换同一路径，并把 mtime 恢复到最初值 → 仅身份/生命周期变化
        replacement = tmp_path / f"一致-同字节替换-{kind}.png"
        replacement.write_bytes(data)
        os.utime(replacement, ns=(original.st_atime_ns, original.st_mtime_ns))
        os.replace(replacement, target)
        os.utime(target, ns=(original.st_atime_ns, original.st_mtime_ns))
        assert target.stat().st_size == original.st_size
        assert target.stat().st_mtime_ns == original.st_mtime_ns
        assert target.read_bytes() == data
        replaced_get = await ac.get(url)
        assert replaced_get.status_code == 200 and replaced_get.content == data
        tr = _version_header(replaced_get)
        assert tr not in (t1, tm), "同路径替换为另一份同字节/同 mtime 文件必须换 token"
        vr_old = await _verify_token(ac, ref["id"], tm)
        assert vr_old.status_code == 200
        assert vr_old.json()["unchanged"] is False and vr_old.json()["content_version"] == tr
        vr_new = await _verify_token(ac, ref["id"], tr)
        assert vr_new.status_code == 200 and vr_new.json()["unchanged"] is True
        assert vr_new.json()["content_version"] == tr
        assert len(gate.calls) >= 10, ("全部 GET/verify 都必须各自当下重算：", len(gate.calls))
        _assert_digest_ran_off_loop(gate, loop_thread)
        with gate.lock:
            assert gate.max_active <= 2 and gate.active == 0


# ---------------------------------------------------------------------------
# 10) 闸门装置自身：自释放必须可观测，等待超时必须显式失败（负向回归）
# ---------------------------------------------------------------------------


def test_digest_gate_self_release_is_observable_and_bounded():
    """闸门超时自释放只能是防挂死上限，且必须留下 timed_out 证据。

    观测预算（OBSERVE_TIMEOUT / 各用例的 2.5s 等待）与闸门保持上限必须分开；
    若前者逼近后者，worker 会在用例仍读到「应被闸住」的计数前自释放
    （CI run 52511753522：12 并发恢复本应恰好 4 个拒绝，却读成 5）。
    """
    assert GATE_RELEASE_TIMEOUT > OBSERVE_TIMEOUT * 5, (
        "防挂死上限必须远大于观测预算：",
        {"release": GATE_RELEASE_TIMEOUT, "observe": OBSERVE_TIMEOUT},
    )
    default_gate = DigestGate()
    assert default_gate.release_timeout == GATE_RELEASE_TIMEOUT

    short = DigestGate(0.05)
    seen = []
    finished = threading.Event()

    def _worker():
        try:
            seen.append(short.enter("/nonexistent/负向回归.png", lambda _p: "hash", (), {}))
        finally:
            finished.set()

    worker = threading.Thread(target=_worker, daemon=True)
    worker.start()
    assert finished.wait(5.0), "闸门自释放上限没有生效：worker 一直卡在 release.wait"
    worker.join(timeout=5.0)
    assert seen == ["hash"]
    with short.lock:
        assert short.timed_out == 1, ("自释放必须累计 timed_out：", short.timed_out)
        assert short.calls[0].get("timed_out") is True
        assert short.active == 0 and short.max_active == 1
    short.arm()
    with short.lock:
        assert short.timed_out == 0, "arm() 必须清掉上一轮的 timed_out"


async def test_rejection_observation_timeout_fails_loudly():
    """等待不到应有的完成数时必须显式失败，不能像旧 _wait_until 那样被忽略。"""

    class _NeverDone:
        def add_done_callback(self, callback):
            pass  # 故意永不完成

    with pytest.raises(AssertionError, match="等待超时"):
        await _wait_tasks_done([_NeverDone()], 1, 0.01, description="负向：应失败")
