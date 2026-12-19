"""Phase 4A2：后台生成调度器（契约 §3.4）定向测试。

使用真实 Agent A 生成器（Pillow 13）与小型真图（例如 1200x900 → tier 512 只需几十 MB 内），
注入纯内存附件桩/摘要桩替代 SQLite；重点验证：
  * 专用 ThreadPoolExecutor(max_workers=1) 同时最多 1 个生成（阻塞 runner 验证）；
  * 等待队列上限 16 → 第 18 个请求 deferred；同 (附件,tier) 在途/排队合并，不同 tier 不合并；
  * 工作线程只收不可变 bytes/source/tier/cancel/recipe，绝不碰事件循环/服务对象（用线程断言）；
  * 摘要读取在事件循环 await（不阻塞 loop），后台生成在专用线程；摘要紧张时让路 deferred/稍后重试一次；
  * 取消排队/运行中、close（拒绝新任务+等待运行中+幂等）；
  * 失败最多一次、不自旋、冷却期返回 202 unavailable，冷却后可重新尝试；
  * 版本变化/附件删除/取消/迟到结果绝不写长期缓存；成功只写一次缓存；
  * 大字节写入走 to_thread，不长时间阻塞事件循环。
"""

from __future__ import annotations

import asyncio
import io
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from agent.services import image_preview_scheduler as scheduler_module
from agent.services.image_preview import (
    IMAGE_PREVIEW_RECIPE_VERSION,
    ImagePreviewFailure,
    ImagePreviewKey,
    ImagePreviewResult,
    ImagePreviewSource,
    generate_image_preview,
    probe_image_source,
)
from agent.services.image_preview_cache import ImagePreviewCache
from agent.services.image_preview_scheduler import (
    IMAGE_PREVIEW_MAX_WORKERS,
    IMAGE_PREVIEW_QUEUE_LIMIT,
    ImagePreviewScheduler,
)

RECIPE = IMAGE_PREVIEW_RECIPE_VERSION


def _png(width: int = 1200, height: int = 900, color=(180, 120, 60)) -> bytes:
    """小体积真 PNG（大面积纯色）。1200x900 在 tier 512 会生成 512x384 的预览。"""
    image = Image.new("RGB", (width, height), color)
    buf = io.BytesIO()
    image.save(buf, format="PNG", optimize=True)
    image.close()
    return buf.getvalue()


PNG_LARGE = _png(1200, 900)
PNG_SMALL = _png(100, 80)


def _version_for(payload: bytes, tag: str = "") -> str:
    import hashlib

    return "v_" + hashlib.sha256(payload + tag.encode("utf-8")).hexdigest()[:40]


class MemoryAttachments:
    """事件循环侧使用的附件桩：只暴露 resolve_verified_image_snapshot / get（同步内存），
    绝不访问 SQLite/磁盘/线程；记录调用线程与次数。"""

    def __init__(self, payload: bytes = PNG_LARGE, *, version_tag: str = "", record_calls: bool = True) -> None:
        self.payload = payload
        self.version = _version_for(payload, version_tag)
        self.record_calls = record_calls
        self.calls: list[dict] = []
        self.exists = True
        self.verify_version: str = self.version
        self.verify_fail = False
        self.digest_busy = 0

    async def resolve_verified_image_snapshot(self, attachment_id: str, *, path=None, capture_bytes=False, verify=False):
        call = {
            "attachment_id": attachment_id,
            "path": str(path) if path is not None else None,
            "capture_bytes": bool(capture_bytes),
            "verify": bool(verify),
            "thread": threading.get_ident(),
            "loop": asyncio.get_running_loop(),
        }
        self.calls.append(call)
        # 模拟真实 A1 有界摘要执行器：在事件循环 await 一个“线程池”里的纯函数（不阻塞 loop）
        def read():
            time.sleep(0.005)
            return bytes(self.payload)

        data = await asyncio.to_thread(read)
        if verify:
            if self.verify_fail or not self.exists:
                return None
            return _Snapshot(version=("" if self.verify_fail else self.verify_version), payload_bytes=None)
        if not self.exists:
            return None
        return _Snapshot(version=self.version, payload_bytes=data)

    def get(self, attachment_id: str, check: bool = False):
        if not self.exists:
            return None
        return {"id": attachment_id}


class _Snapshot:
    def __init__(self, version: str, payload_bytes: bytes | None) -> None:
        self.version = version
        self.payload_bytes = payload_bytes


def _make_cache(tmp_path: Path, **kw) -> ImagePreviewCache:
    kw.setdefault("recipe_version", RECIPE)
    return ImagePreviewCache(tmp_path / "data", **kw)


def _make_scheduler(cache, attachments, **kw) -> ImagePreviewScheduler:
    kw.setdefault("attachments", attachments)
    kw.setdefault("recipe_version", RECIPE)
    return ImagePreviewScheduler(cache, **kw)


async def _wait_until(predicate, timeout: float = 15.0, interval: float = 0.01) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        await asyncio.sleep(interval)
    return bool(predicate())


# ---------------------------------------------------------------------------
# 1. 真实生成 & 基本状态/缓存写入/统计
# ---------------------------------------------------------------------------


async def test_real_generation_writes_cache_once_and_reports_pending(tmp_path: Path):
    cache = _make_cache(tmp_path)
    attachments = MemoryAttachments(PNG_LARGE)
    scheduler = _make_scheduler(cache, attachments)
    loop_thread = threading.get_ident()
    try:
        result = await scheduler.request_generation(
            "att_real", 512, path=Path("memory://att_real.png"), media_type_hint="image/png"
        )
        assert result == {"status": "pending", "tier": 512}
        assert await _wait_until(lambda: scheduler.stats()["generations_completed"] == 1)
        stats = scheduler.stats()
        assert stats["cache_writes"] == 1
        assert stats["generations_started"] == 1 and stats["generations_failed"] == 0
        assert stats["active_generations"] == 0 and stats["queued"] == 0
        # 摘要读取（capture_bytes=True verify=False）与回写前核对（verify=True capture_bytes=False）都在事件循环线程
        assert len(attachments.calls) == 2, attachments.calls
        assert all(call["thread"] == loop_thread for call in attachments.calls)
        assert attachments.calls[0]["capture_bytes"] is True and attachments.calls[0]["verify"] is False
        assert attachments.calls[1]["capture_bytes"] is False and attachments.calls[1]["verify"] is True
        assert str(attachments.calls[0]["path"]).endswith("att_real.png")
        # 缓存条目：字段与真实生成一致（1200x900 → 512x384），版本绑定当前内容版本
        entry = cache.get("att_real", 512)
        assert entry is not None
        assert entry.content_version == attachments.version
        assert entry.recipe_version == RECIPE
        assert entry.media_type == "image/png" or entry.media_type == "image/jpeg"
        assert entry.original_width == 1200 and entry.original_height == 900
        assert entry.preview_width == 512 and entry.preview_height == 384
        assert entry.original_bytes == len(PNG_LARGE) and entry.size > 0
        payload = cache.read_payload(entry)
        assert payload is not None and len(payload) == entry.size
        # 读到的预览是真实可解码的图片，最长边 = 512
        decoded = Image.open(io.BytesIO(payload))
        assert max(decoded.size) == 512
        # 成功清 in-flight；同键再请求会重新生成（不是永久合并），但命中缓存由路由负责不入队
        assert scheduler.snapshot()["inflight_keys"] == []
        # 统计/快照不含路径/令牌/文件名
        import json as _json

        text = _json.dumps(scheduler.snapshot(), ensure_ascii=False)
        assert "memory://att_real" not in text and str(tmp_path) not in text
        assert "token" not in text.lower() and "secret" not in text.lower()
    finally:
        await scheduler.close()


async def test_small_image_and_animated_fall_back_as_unavailable_without_retry_loop(tmp_path: Path):
    cache = _make_cache(tmp_path)
    # 1) 小图：真实 Agent A 生成器抛 unavailable（max(100,80)=100 <= tier 512）
    small_attachments = MemoryAttachments(PNG_SMALL)
    scheduler = _make_scheduler(cache, small_attachments)
    try:
        await scheduler.request_generation("att_small", 512, path=Path("memory://small.png"), media_type_hint="image/png")
        assert await _wait_until(lambda: scheduler.stats()["generations_failed"] == 1)
        stats = scheduler.stats()
        assert stats["unavailable"] == 1 and stats["cache_writes"] == 0
        assert cache.get("att_small", 512) is None
        assert stats["generations_failed"] == 1, "不无限重试：只失败一次"
        # 冷却期内：显式请求不再触发生成，直接 unavailable + 安全 reason；且不等待/不自旋
        before = scheduler.stats()
        start = time.monotonic()
        again = await scheduler.request_generation("att_small", 512, path=Path("memory://small.png"))
        elapsed = time.monotonic() - start
        assert again["status"] == "unavailable" and again["tier"] == 512
        assert again["reason"] == "unavailable"
        assert elapsed < 1.0, f"冷却期内回答应立即返回（实际 {elapsed:.2f}s）"
        after = scheduler.stats()
        assert after["generations_started"] == before["generations_started"]
        assert after["unavailable"] == before["unavailable"] + 1
        # 冷却过期（模拟时间推进）/取消清除后，显式请求可重试一次（仍然只生成一次，然后再次冷却）
        scheduler._failure_cooldown.clear()
        third = await scheduler.request_generation("att_small", 512, path=Path("memory://small.png"))
        assert third["status"] == "pending"
        assert await _wait_until(lambda: scheduler.stats()["generations_failed"] == 2)
        assert scheduler.stats()["generations_started"] == 2
        assert cache.get("att_small", 512) is None
    finally:
        await scheduler.close()

    # 2) 动画 GIF：probe 抛 animated → unavailable（回退原图），不写缓存
    frames = [Image.new("RGB", (1200, 900), (i * 80 % 255, 40, 80)) for i in range(3)]
    buf = io.BytesIO()
    frames[0].save(buf, format="GIF", save_all=True, append_images=frames[1:], duration=80, loop=0)
    for frame in frames:
        frame.close()
    gif_bytes = buf.getvalue()
    anim_attachments = MemoryAttachments(gif_bytes)
    scheduler2 = _make_scheduler(cache, anim_attachments)
    try:
        await scheduler2.request_generation("att_anim", 512, path=Path("memory://anim.gif"), media_type_hint="image/gif")
        assert await _wait_until(lambda: scheduler2.stats()["generations_failed"] == 1)
        stats2 = scheduler2.stats()
        assert stats2["unavailable"] == 1 and stats2["cache_writes"] == 0
        assert stats2["generations_failed"] == 1
        assert cache.get("att_anim", 512) is None
        again = await scheduler2.request_generation("att_anim", 512, path=Path("memory://anim.gif"))
        assert again["status"] == "unavailable" and again["reason"] == "animated"
        assert scheduler2.stats()["generations_started"] == 1
    finally:
        await scheduler2.close()


# ---------------------------------------------------------------------------
# 2. 并发上限 1 / 队列上限 16 / 合并 / deferred
# ---------------------------------------------------------------------------


class GateRunner:
    """受控 runner：记录同时进入的生成数/线程名；用 gate 阻塞，用于观测 max_workers=1 与队列。"""

    def __init__(self, gate: threading.Event, *, fail_times: int = 0, failure=None) -> None:
        self.gate = gate
        self.active = 0
        self.max_active = 0
        self.calls: list[dict] = []
        self.lock = threading.Lock()
        self.fail_times = fail_times
        self.failure = failure
        self.started = threading.Event()
        self.entered: list[str] = []
        self.threads: list[str] = []

    def __call__(self, source, tier, cancel, recipe):
        with self.lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            self.calls.append(
                {
                    "tier": tier,
                    "recipe": recipe,
                    "cancel_type": type(cancel).__name__,
                    "thread": threading.get_ident(),
                    "thread_name": threading.current_thread().name,
                    "source_type": type(source).__name__,
                    "source_is_bytes": isinstance(getattr(source, "payload_bytes", None), bytes),
                }
            )
            self.entered.append(f"{tier}")
            self.threads.append(threading.current_thread().name)
            self.started.set()
        try:
            if not self.gate.wait(15.0):
                raise TimeoutError("gate not released")
            if len(self.calls) <= self.fail_times:
                if self.failure is not None:
                    raise self.failure
                raise ImagePreviewFailure("encode_failed")
            source = probe_image_source(source.payload_bytes, original_bytes=len(source.payload_bytes))
            return generate_image_preview(source, tier=tier, cancel=cancel, recipe_version=recipe)
        finally:
            with self.lock:
                self.active -= 1


async def test_single_worker_executes_one_generation_at_a_time(tmp_path: Path):
    cache = _make_cache(tmp_path)
    attachments = MemoryAttachments(PNG_LARGE)
    gate = threading.Event()
    runner = GateRunner(gate)
    scheduler = _make_scheduler(cache, attachments, runner=runner, queue_limit=16)
    loop_thread = threading.get_ident()
    try:
        # 17 个不同键（不同 tier 或不同附件）→ 1 个运行 + 16 个排队；第 18 个被 deferred
        statuses = []
        for index in range(17):
            aid = f"att_seq_{index:02d}"
            attachments_local = attachments
            status = await scheduler.request_generation(
                aid, 512, path=Path(f"memory://{aid}.png"), media_type_hint="image/png"
            )
            statuses.append(status["status"])
        assert statuses == ["pending"] * 17
        stats = scheduler.stats()
        assert stats["in_flight"] == 17
        # 后台准备任务逐一把任务提交到专用线程池：等全部进入 1 running + 16 等待（其中最早的就绪后阻塞 runner）
        assert await _wait_until(lambda: scheduler.stats()["active_generations"] == 1 and scheduler.stats()["queued"] == 16 and scheduler.stats()["preparing"] == 0, timeout=10.0)
        stats = scheduler.stats()
        assert stats["active_generations"] == 1 and stats["queued"] == 16 and stats["in_flight"] == 17 and stats["preparing"] == 0
        # 第 18 个：容量 = max_workers(1) + queue_limit(16) = 17 → deferred，不阻塞
        t0 = time.monotonic()
        deferred = await scheduler.request_generation(
            "att_overflow", 512, path=Path("memory://overflow.png"), media_type_hint="image/png"
        )
        assert deferred == {"status": "deferred", "tier": 512}
        assert time.monotonic() - t0 < 1.0
        assert scheduler.stats()["deferred"] == 1
        # 放行闸门：让第 1 个真正进入 runner 并阻塞
        assert await _wait_until(runner.started.is_set, timeout=10.0)
        assert await _wait_until(lambda: scheduler.stats()["active_generations"] == 1)
        await asyncio.sleep(0.15)
        snapshot = scheduler.stats()
        assert snapshot["active_generations"] == 1, "专用线程池 max_workers=1：同时只能 1 个生成"
        assert snapshot["queued"] == 16
        assert runner.active == 1 and runner.max_active == 1
        # 事件循环不被后台生成阻塞：并发心跳在 gate 阻塞期间持续推进
        ticks = 0
        async def heartbeat():
            nonlocal ticks
            while True:
                await asyncio.sleep(0.01)
                ticks += 1
        hb = asyncio.create_task(heartbeat())
        await asyncio.sleep(0.2)
        assert ticks >= 5, "后台生成阻塞期间事件循环必须仍能推进"
        hb.cancel()
        with pytest.raises(asyncio.CancelledError):
            await hb
        # 全部放行，逐个完成且 max_active 始终为 1
        gate.set()
        assert await _wait_until(lambda: scheduler.stats()["generations_completed"] == 17, timeout=20.0)
        final = scheduler.stats()
        assert runner.max_active == 1, runner.max_active
        assert final["active_generations"] == 0 and final["queued"] == 0
        assert final["cache_writes"] == 17 and final["generations_failed"] == 0
        # 线程池名为 qio-image-preview（专用池，不是默认池/事件循环线程）
        assert all("qio-image-preview" in name for name in runner.threads), set(runner.threads)
        assert all(c["thread"] != loop_thread for c in runner.calls)
        assert all(c["cancel_type"] == "Event" for c in runner.calls)
        assert all(c["recipe"] == RECIPE for c in runner.calls)
        assert all(c["source_is_bytes"] for c in runner.calls)
        # 每个附件都写入了独立缓存条目
        for index in range(17):
            assert cache.get(f"att_seq_{index:02d}", 512) is not None
        assert final["max_workers"] == IMAGE_PREVIEW_MAX_WORKERS == 1
        assert final["queue_limit"] == IMAGE_PREVIEW_QUEUE_LIMIT == 16
    finally:
        gate.set()
        await scheduler.close()


async def test_same_key_coalesces_but_different_tiers_do_not(tmp_path: Path):
    cache = _make_cache(tmp_path)
    attachments = MemoryAttachments(PNG_LARGE)
    gate = threading.Event()
    runner = GateRunner(gate)
    scheduler = _make_scheduler(cache, attachments, runner=runner)
    try:
        # 同 (att, 512) 并发 5 次 → 一次入队 + 4 次合并；不同 tier (256/1024) 各自入队
        r1 = await scheduler.request_generation("att_merge", 512, path=Path("memory://m1.png"))
        assert r1["status"] == "pending" and "merged" not in r1
        assert await _wait_until(runner.started.is_set, timeout=10.0)
        # 确保第一个任务已在 runner 运行（in-flight 状态 running）
        assert await _wait_until(lambda: scheduler.stats()["active_generations"] == 1)
        merged_results = [
            await scheduler.request_generation("att_merge", 512, path=Path("memory://m1.png"))
            for _ in range(4)
        ]
        assert all(r["status"] == "pending" and r["merged"] is True for r in merged_results), merged_results
        stats = scheduler.stats()
        assert stats["merged"] == 4 and stats["generations_started"] == 1
        assert stats["active_generations"] == 1 and stats["queued"] == 0
        # 不同 tier 不合并：各自 accept 并排队
        other_tier = await scheduler.request_generation("att_merge", 256, path=Path("memory://m1.png"))
        assert other_tier["status"] == "pending" and "merged" not in other_tier
        another_tier = await scheduler.request_generation("att_merge", 1024, path=Path("memory://m1.png"))
        assert another_tier["status"] == "pending" and "merged" not in another_tier
        stats = scheduler.stats()
        assert stats["generations_started"] == 3 and stats["merged"] == 4
        assert stats["active_generations"] == 1 and stats["queued"] == 2
        # 不同附件的相同 tier 不合并
        other_att = await scheduler.request_generation("att_merge_other", 512, path=Path("memory://m2.png"))
        assert other_att["status"] == "pending" and "merged" not in other_att
        assert scheduler.stats()["generations_started"] == 4
        assert scheduler.stats()["queued"] == 3
        # 摘要只读一次（合并的请求不重复读取/生成）；4 个 accepted 任务各一次，等后台准备各自完成
        assert await _wait_until(lambda: len([c for c in attachments.calls if c["capture_bytes"]]) == 4, timeout=10.0)
        capture_calls = [c for c in attachments.calls if c["capture_bytes"]]
        assert len(capture_calls) == 4, "每个 accepted 任务各读一次快照；合并请求不得重复读"
        assert await _wait_until(lambda: scheduler.stats()["active_generations"] == 1 and scheduler.stats()["queued"] == 3, timeout=10.0)
        gate.set()
        assert await _wait_until(lambda: scheduler.stats()["generations_completed"] == 4, timeout=20.0)
        stats = scheduler.stats()
        assert stats["generations_failed"] == 0 and stats["cache_writes"] == 4
        assert runner.max_active == 1
        for tier in (256, 512, 1024):
            assert cache.get("att_merge", tier) is not None
            assert cache.get("att_merge", tier).tier == tier
        assert cache.get("att_merge_other", 512) is not None
    finally:
        gate.set()
        await scheduler.close()


async def test_queued_key_is_withdrawn_on_cancel_and_admits_new_work(tmp_path: Path):
    cache = _make_cache(tmp_path)
    attachments = MemoryAttachments(PNG_LARGE)
    gate = threading.Event()
    runner = GateRunner(gate)
    scheduler = _make_scheduler(cache, attachments, runner=runner, queue_limit=2)
    try:
        # 3 个键占满（1 running + 2 queued）；第 4 个 deferred
        await scheduler.request_generation("att_q0", 512, path=Path("memory://q0.png"))
        assert await _wait_until(runner.started.is_set, timeout=10.0)
        await scheduler.request_generation("att_q1", 512, path=Path("memory://q1.png"))
        await scheduler.request_generation("att_q2", 512, path=Path("memory://q2.png"))
        overflow = await scheduler.request_generation("att_q3", 512, path=Path("memory://q3.png"))
        assert overflow["status"] == "deferred"
        # 取消排队中的 q2（不同附件）：立即撤出，不占线程，不计失败；容量释放后可再入队
        cancelled = scheduler.cancel_attachment("att_q2")
        assert cancelled == {"queued": 1, "running": 0}
        stats = scheduler.stats()
        assert stats["cancelled_queued"] == 1 and stats["active_generations"] == 1 and stats["queued"] == 1
        freed = await scheduler.request_generation("att_q3", 512, path=Path("memory://q3.png"))
        assert freed["status"] == "pending"
        gate.set()
        assert await _wait_until(lambda: scheduler.stats()["generations_completed"] == 3, timeout=20.0)
        # q2 从未进入 runner、从未写缓存；q3 正常完成
        called_tiers = [c["tier"] for c in runner.calls]
        assert len(runner.calls) == 3
        assert cache.get("att_q2", 512) is None
        assert cache.get("att_q0", 512) is not None and cache.get("att_q1", 512) is not None and cache.get("att_q3", 512) is not None
        stats = scheduler.stats()
        assert stats["generations_completed"] == 3 and stats["generations_cancelled"] == 1
    finally:
        gate.set()
        await scheduler.close()


# ---------------------------------------------------------------------------
# 3. 取消运行中 / 迟到结果不写缓存 / 版本变化
# ---------------------------------------------------------------------------


async def test_cancel_running_sets_event_and_late_result_never_writes_cache(tmp_path: Path):
    cache = _make_cache(tmp_path)
    attachments = MemoryAttachments(PNG_LARGE)
    gate = threading.Event()
    runner = GateRunner(gate)
    scheduler = _make_scheduler(cache, attachments, runner=runner)
    try:
        await scheduler.request_generation("att_run", 512, path=Path("memory://r.png"))
        assert await _wait_until(runner.started.is_set, timeout=10.0)
        assert await _wait_until(lambda: scheduler.stats()["active_generations"] == 1)
        entry_before = cache.get("att_run", 512)
        assert entry_before is None
        # 运行中取消：立即标记取消（worker 正阻塞在 gate）；请求合并/新请求期间不写缓存
        result = scheduler.cancel_attachment("att_run")
        assert result == {"queued": 0, "running": 1}
        stats = scheduler.stats()
        assert stats["cancelled_running"] == 1
        # 放行：runner 完成后因 cancel_event 已置位（GateRunner 调用 generate 后，scheduler 检查
        # cancel_event → 结果判为取消/迟到），绝不写长期缓存
        gate.set()
        assert await _wait_until(lambda: scheduler.stats()["generations_cancelled"] >= 1, timeout=10.0)
        await asyncio.sleep(0.15)
        assert cache.get("att_run", 512) is None, "取消的迟到结果绝不能写入长期缓存"
        stats = scheduler.stats()
        assert stats["cache_writes"] == 0 and stats["generations_completed"] == 0
        assert stats["active_generations"] == 0 and stats["in_flight"] == 0
        # 取消后同键可重新请求并成功生成
        gate.clear()
        runner.gate = threading.Event()
        runner.gate.set()  # 后续不阻塞
        await scheduler.request_generation("att_run", 512, path=Path("memory://r.png"))
        assert await _wait_until(lambda: scheduler.stats()["generations_completed"] == 1, timeout=10.0)
        assert cache.get("att_run", 512) is not None
    finally:
        gate.set()
        await scheduler.close()


async def test_late_result_after_cancel_during_finalize_is_discarded(tmp_path: Path):
    """取消发生在 worker 完成之后、回写核对期间：最终不得留下缓存条目。"""

    cache = _make_cache(tmp_path)
    attachments = MemoryAttachments(PNG_LARGE)
    scheduler_holder: dict[str, ImagePreviewScheduler] = {}
    entered_verify = threading.Event()
    allow_verify = threading.Event()
    original_resolve = attachments.resolve_verified_image_snapshot

    async def slow_resolve(attachment_id, *, path=None, capture_bytes=False, verify=False):
        if verify:
            entered_verify.set()
            # 不阻塞事件循环：在线程里等允许
            await asyncio.to_thread(allow_verify.wait, 15.0)
        return await original_resolve(attachment_id, path=path, capture_bytes=capture_bytes, verify=verify)

    attachments.resolve_verified_image_snapshot = slow_resolve  # type: ignore[method-assign]
    scheduler = _make_scheduler(cache, attachments)
    scheduler_holder["s"] = scheduler
    try:
        await scheduler.request_generation("att_late", 512, path=Path("memory://late.png"), media_type_hint="image/png")
        # 进入 verify（回写前核对）后取消；放行后结果必须判为迟到 → 不写缓存
        assert await asyncio.to_thread(entered_verify.wait, 10.0)
        assert cache.get("att_late", 512) is None
        cancelled = scheduler.cancel_attachment("att_late")
        assert cancelled["running"] == 1
        allow_verify.set()
        assert await _wait_until(lambda: scheduler.stats()["in_flight"] == 0, timeout=10.0)
        await asyncio.sleep(0.1)
        assert cache.get("att_late", 512) is None, "取消后的迟到成功结果绝不能写缓存"
        stats = scheduler.stats()
        assert stats["cache_writes"] == 0 and stats["late_discarded"] >= 1
    finally:
        allow_verify.set()
        await scheduler.close()


async def test_version_change_during_generation_never_writes_stale_cache(tmp_path: Path):
    cache = _make_cache(tmp_path)
    attachments = MemoryAttachments(PNG_LARGE)
    # 第一份快照版本 version=v1；生成期间源内容变化 → 回写前 verify 得到 v2
    started = threading.Event()
    release = threading.Event()

    def slow_runner(source, tier, cancel, recipe):
        started.set()
        assert release.wait(10.0)
        return generate_image_preview(source, tier=tier, cancel=cancel, recipe_version=recipe)

    scheduler = _make_scheduler(cache, attachments, runner=slow_runner)
    try:
        pending = await scheduler.request_generation("att_ver", 512, path=Path("memory://v.png"), media_type_hint="image/png")
        assert pending["status"] == "pending"
        assert await asyncio.to_thread(started.wait, 10.0)
        # 生成期间内容版本变化
        attachments.verify_version = _version_for(b"changed-content")
        assert attachments.verify_version != attachments.version
        release.set()
        assert await _wait_until(lambda: scheduler.stats()["version_changed"] == 1, timeout=10.0)
        await asyncio.sleep(0.1)
        assert cache.get("att_ver", 512) is None, "版本变化后的迟到结果绝不写长期缓存（旧版本不污染新内容）"
        stats = scheduler.stats()
        assert stats["cache_writes"] == 0 and stats["generations_completed"] == 0
        assert stats["in_flight"] == 0
        # 暂态失败不设长冷却：下次显式请求会重新生成（用新版本，verify 通过后写入）
        attachments.verify_version = attachments.version = "v_new_current"
        again = await scheduler.request_generation("att_ver", 512, path=Path("memory://v.png"), media_type_hint="image/png")
        assert again["status"] == "pending"
        assert await _wait_until(lambda: scheduler.stats()["cache_writes"] == 1, timeout=10.0)
        entry = cache.get("att_ver", 512)
        assert entry is not None and entry.content_version == "v_new_current"
    finally:
        release.set()
        await scheduler.close()


async def test_attachment_deleted_before_finalize_never_writes_cache(tmp_path: Path):
    cache = _make_cache(tmp_path)
    attachments = MemoryAttachments(PNG_LARGE)
    started = threading.Event()
    release = threading.Event()

    def slow_runner(source, tier, cancel, recipe):
        started.set()
        assert release.wait(10.0)
        return generate_image_preview(source, tier=tier, cancel=cancel, recipe_version=recipe)

    scheduler = _make_scheduler(cache, attachments, runner=slow_runner)
    try:
        await scheduler.request_generation("att_del", 512, path=Path("memory://d.png"), media_type_hint="image/png")
        assert await asyncio.to_thread(started.wait, 10.0)
        # 生成期间附件被删除（回写前核对：仍存在/版本）
        attachments.exists = False
        release.set()
        assert await _wait_until(lambda: scheduler.stats()["in_flight"] == 0, timeout=10.0)
        await asyncio.sleep(0.1)
        assert cache.get("att_del", 512) is None
        assert scheduler.stats()["cache_writes"] == 0
        assert scheduler.stats()["late_discarded"] >= 1
    finally:
        release.set()
        await scheduler.close()


# ---------------------------------------------------------------------------
# 4. 失败不无限重试 / 冷却 / 摘要紧张让路 / 不占事件循环
# ---------------------------------------------------------------------------


async def test_failure_no_infinite_retry_and_cooldown_returns_unavailable(tmp_path: Path):
    cache = _make_cache(tmp_path)
    attachments = MemoryAttachments(PNG_LARGE)
    gate = threading.Event()
    gate.set()
    runner = GateRunner(gate, fail_times=100, failure=ImagePreviewFailure("encode_failed"))
    scheduler = _make_scheduler(cache, attachments, runner=runner, failure_cooldown_s=60.0)
    try:
        first = await scheduler.request_generation("att_fail", 512, path=Path("memory://f.png"), media_type_hint="image/png")
        assert first["status"] == "pending"
        assert await _wait_until(lambda: scheduler.stats()["generations_failed"] == 1, timeout=10.0)
        await asyncio.sleep(0.2)
        assert len(runner.calls) == 1, "失败只尝试一次，不自旋、不自动重试"
        stats = scheduler.stats()
        assert stats["cache_writes"] == 0 and cache.get("att_fail", 512) is None
        # 冷却期内多次显式请求：直接 unavailable + 安全 reason；不再触发生成
        for _ in range(3):
            again = await scheduler.request_generation("att_fail", 512, path=Path("memory://f.png"))
            assert again == {"status": "unavailable", "tier": 512, "reason": "encode_failed"}
        assert len(runner.calls) == 1 and scheduler.stats()["generations_started"] == 1
        # 取消/失效会清掉冷却：冷却清除后可以显式重试（一次）
        scheduler.cancel_attachment("att_fail")
        retry = await scheduler.request_generation("att_fail", 512, path=Path("memory://f.png"))
        assert retry["status"] == "pending"
        assert await _wait_until(lambda: scheduler.stats()["generations_failed"] == 2, timeout=10.0)
        assert len(runner.calls) == 2
        # 失败原因只能是安全短码（不含路径/令牌）
        import json as _json

        text = _json.dumps(scheduler.snapshot(), ensure_ascii=False)
        assert "memory://" not in text and str(tmp_path) not in text
    finally:
        await scheduler.close()


async def test_digest_tight_yields_deferred_without_blocking_or_taking_digest_slots(tmp_path: Path):
    cache = _make_cache(tmp_path)
    attachments = MemoryAttachments(PNG_LARGE)
    # 1) admitted 已满（前台占用 2 active + 6 queued = 8）
    state = {"active": 2, "admitted": 8, "queued": 6, "max_active": 2, "max_admitted": 8}
    scheduler = _make_scheduler(cache, attachments, digest_snapshot=lambda: dict(state), digest_retry_attempts=1, digest_retry_delay_s=0.02)
    try:
        start = time.monotonic()
        result = await scheduler.request_generation("att_tight", 512, path=Path("memory://t.png"), media_type_hint="image/png")
        elapsed = time.monotonic() - start
        assert result == {"status": "deferred", "tier": 512, "reason": "digest_busy"}
        assert elapsed < 1.0, "摘要紧张时必须立即让路，不得排队等待/抢占前台摘要"
        assert attachments.calls == [], "摘要紧张时不得调用 resolve_verified_image_snapshot（不占前台摘要槽）"
        stats = scheduler.stats()
        assert stats["digest_busy"] == 1 and stats["digest_retry"] == 0
        assert stats["digest_calls"] == 0 and stats["generations_started"] == 0
        assert stats["generations_failed"] == 0 and stats["in_flight"] == 0 and stats["cache_writes"] == 0
        assert stats["deferred"] == 1
        assert cache.get("att_tight", 512) is None
        # 2) 紧张解除后（只占用 1 active）→ 立即正常生成，仅调用 1 次摘要
        state.update({"active": 1, "admitted": 1, "queued": 0})
        again = await scheduler.request_generation("att_tight2", 512, path=Path("memory://t2.png"), media_type_hint="image/png")
        assert again["status"] == "pending"
        assert await _wait_until(lambda: scheduler.stats()["generations_completed"] == 1, timeout=10.0)
        capture_calls = [c for c in attachments.calls if c["capture_bytes"]]
        assert len(capture_calls) == 1
        assert cache.get("att_tight2", 512) is not None
    finally:
        await scheduler.close()
    # 3) 阈值边界：active=1 queued=1（admitted=2, active+queued=2 >= max_active(2)? 否：max_active+1=3）
    # 仅当 active+queued >= max_active + 1 = 3 才退让；前台 1 active + 1 queued 时后台仍可进入。
    cache2 = _make_cache(tmp_path / "second")
    attachments2 = MemoryAttachments(PNG_LARGE)
    state2 = {"active": 1, "admitted": 2, "queued": 1, "max_active": 2, "max_admitted": 8}
    scheduler2 = _make_scheduler(cache2, attachments2, digest_snapshot=lambda: dict(state2))
    try:
        ok = await scheduler2.request_generation("att_room", 512, path=Path("memory://r.png"), media_type_hint="image/png")
        assert ok["status"] == "pending"
        assert await _wait_until(lambda: scheduler2.stats()["generations_completed"] == 1, timeout=10.0)
        # 前台 2 active + 1 queued（admitted=3 < 8，但 active+queued=3 >= 3）→ 让路
        state2.update({"active": 2, "admitted": 3, "queued": 1})
        tight = await scheduler2.request_generation("att_room2", 512, path=Path("memory://r2.png"), media_type_hint="image/png")
        assert tight["status"] == "deferred"
        assert all(c["attachment_id"] != "att_room2" for c in attachments2.calls)
    finally:
        await scheduler2.close()


async def test_default_digest_snapshot_is_read_before_capturing_snapshot(tmp_path: Path, monkeypatch):
    """不注入 digest_snapshot 时，默认读取 attachments.digest_executor_snapshot()（A1 有界执行器）。"""
    cache = _make_cache(tmp_path)
    attachments = MemoryAttachments(PNG_LARGE)
    snapshots = iter(
        [
            {"active": 2, "admitted": 8, "queued": 6, "max_active": 2, "max_admitted": 8},
            {"active": 0, "admitted": 0, "queued": 0, "max_active": 2, "max_admitted": 8},
        ]
    )
    seen: list[int] = []

    def fake_snapshot():
        value = next(snapshots)
        seen.append(value["admitted"])
        return value

    # 不注入 digest_snapshot：调度器默认读取 attachments.digest_executor_snapshot()
    import agent.services.attachments as attachments_module

    monkeypatch.setattr(attachments_module, "digest_executor_snapshot", fake_snapshot)
    scheduler = _make_scheduler(cache, attachments, digest_retry_attempts=1, digest_retry_delay_s=0.01)
    try:
        result = await scheduler.request_generation("att_default_probe", 512, path=Path("memory://p.png"), media_type_hint="image/png")
        assert result == {"status": "deferred", "tier": 512, "reason": "digest_busy"}
        assert seen == [8], "占位前读一次前台摘要快照；紧张则立即 deferred，不启动后台准备/摘要"
        assert attachments.calls == []
        assert scheduler.stats()["generations_started"] == 0
        assert cache.get("att_default_probe", 512) is None
    finally:
        await scheduler.close()


async def test_large_cache_write_happens_off_event_loop(tmp_path: Path, monkeypatch):
    cache = _make_cache(tmp_path)
    attachments = MemoryAttachments(PNG_LARGE)
    loop_thread = threading.get_ident()
    store_threads: list[int] = []
    real_store = cache.store

    def spy_store(key, result):
        store_threads.append(threading.get_ident())
        return real_store(key, result)

    monkeypatch.setattr(cache, "store", spy_store)
    scheduler = _make_scheduler(cache, attachments)
    try:
        await scheduler.request_generation("att_offloop", 512, path=Path("memory://o.png"), media_type_hint="image/png")
        assert await _wait_until(lambda: scheduler.stats()["generations_completed"] == 1, timeout=10.0)
        assert store_threads and all(t != loop_thread for t in store_threads), (
            f"cache.store（含大字节写盘/fsync）不得在事件循环线程执行：{store_threads} loop={loop_thread}"
        )
        assert cache.get("att_offloop", 512) is not None
    finally:
        await scheduler.close()


# ---------------------------------------------------------------------------
# 5. close()：拒绝新任务、撤出排队、等待运行中、幂等
# ---------------------------------------------------------------------------


async def test_close_rejects_new_withdraws_queued_waits_running_and_is_idempotent(tmp_path: Path):
    cache = _make_cache(tmp_path)
    attachments = MemoryAttachments(PNG_LARGE)
    gate = threading.Event()
    runner = GateRunner(gate)
    scheduler = _make_scheduler(cache, attachments, runner=runner)
    try:
        await scheduler.request_generation("att_c0", 512, path=Path("memory://c0.png"))
        assert await _wait_until(runner.started.is_set, timeout=10.0)
        await scheduler.request_generation("att_c1", 512, path=Path("memory://c1.png"))
        await scheduler.request_generation("att_c2", 512, path=Path("memory://c2.png"))
        assert await _wait_until(lambda: scheduler.stats()["active_generations"] == 1)
        assert scheduler.stats()["queued"] == 2
        close_task = asyncio.create_task(scheduler.close())
        # close 期间：拒绝新任务；排队任务已撤出；运行中等待其结束（gate 尚未放行）
        await asyncio.sleep(0.3)
        assert not close_task.done(), "close 必须等待运行中的生成结束"
        new_task = await scheduler.request_generation("att_c_new", 512, path=Path("memory://cnew.png"))
        assert new_task["status"] == "deferred" and new_task.get("reason") == "shutting_down"
        assert scheduler.closed is True
        # 放行运行中任务（它已收到取消事件；GateRunner 返回后 worker 判取消）→ close 完成
        gate.set()
        await asyncio.wait_for(close_task, timeout=15.0)
        stats = scheduler.stats()
        assert stats["closed"] is True and stats["in_flight"] == 0 and stats["active_generations"] == 0
        assert stats["cancelled_queued"] == 2
        assert stats["generations_completed"] == 0 and stats["cache_writes"] == 0
        for aid in ("att_c0", "att_c1", "att_c2", "att_c_new"):
            assert cache.get(aid, 512) is None
        # 幂等：再次 close 立即返回、不重复计数
        before = scheduler.stats()
        await asyncio.wait_for(scheduler.close(), timeout=2.0)
        after = scheduler.stats()
        assert after["closed"] == before["closed"] and after["cancelled_queued"] == before["cancelled_queued"]
        # close 后请求一律拒绝
        after_close = await scheduler.request_generation("att_after", 512, path=Path("memory://after.png"))
        assert after_close["status"] == "deferred" and after_close.get("reason") == "shutting_down"
    finally:
        gate.set()
        await scheduler.close()


async def test_close_with_idle_scheduler_returns_quickly_and_no_worker_leaks(tmp_path: Path):
    cache = _make_cache(tmp_path)
    attachments = MemoryAttachments(PNG_LARGE)
    scheduler = _make_scheduler(cache, attachments)
    start = time.monotonic()
    await asyncio.wait_for(scheduler.close(), timeout=2.0)
    assert time.monotonic() - start < 1.0
    await asyncio.wait_for(scheduler.close(), timeout=1.0)
    stats = scheduler.stats()
    assert stats["closed"] is True and stats["in_flight"] == 0
    assert scheduler.closed is True


# ---------------------------------------------------------------------------
# 6. prefetch 规则：restricted 不预取、不调用 authorize；unrestricted 才低优先级入队 tier=512
# ---------------------------------------------------------------------------


class _FakeGateway:
    def __init__(self, mode: str = "restricted", verdict: str = "allow") -> None:
        self._mode = mode
        self.verdict = verdict
        self.effects: list = []
        self.authorize_calls = 0

    def mode(self):
        return self._mode

    def instruction(self):
        return None

    async def authorize(self, effect, ctx=None):
        self.authorize_calls += 1
        self.effects.append(effect)
        return {"verdict": self.verdict, "reason": "test", "approval_id": None}


class _FakeStore:
    def __init__(self, attachments: dict | None = None) -> None:
        self.items = attachments or {}

    def get(self, attachment_id, check: bool = False):
        return self.items.get(attachment_id)

    def is_source_ref(self, att) -> bool:
        return bool(getattr(att, "source_kind", None))

    def content_target(self, attachment_id: str):
        return Path("memory://image.png"), "图片.png"

    def resolve_source(self, attachment_id: str, hash_io: bool = False):
        class _Resolved:
            path = Path("memory://image.png")
            state = "available"
            reason = ""
        return _Resolved()


class _State:
    def __init__(self, ctx) -> None:
        self.ctx = ctx


class _FakeApp:
    def __init__(self, ctx, cache=None, scheduler=None) -> None:
        self.state = _State(ctx)
        if cache is not None:
            self.state.image_preview_cache = cache
        if scheduler is not None:
            self.state.image_preview_scheduler = scheduler


def _ready_att(name: str = "图片.png", *, state: str = "ready", source_kind: str = "browser_upload"):
    return type(
        "Att",
        (),
        {
            "id": "att_prefetch",
            "original_name": name,
            "state": state,
            "source_kind": source_kind,
            "source_path": "memory://image.png",
            "stored_path": None,
        },
    )()


async def test_prefetch_only_in_unrestricted_mode_and_never_calls_authorize(tmp_path: Path):
    cache = _make_cache(tmp_path)
    gate = threading.Event()
    gate.set()
    runner = GateRunner(gate)
    attachments = MemoryAttachments(PNG_LARGE)

    class _Ctx:
        pass

    ctx = _Ctx()
    ctx.authorization = _FakeGateway("restricted")
    ctx.attachments = _FakeStore({"att_prefetch": _ready_att()})
    scheduler = _make_scheduler(cache, attachments, runner=runner)
    app = _FakeApp(ctx, cache=cache, scheduler=scheduler)
    try:
        # restricted：不预取、不读取、不创建审批（authorize 调用次数 0）
        status = await scheduler_module.prefetch_image_preview(app, "att_prefetch")
        assert status.startswith("skipped:mode_restricted"), status
        await asyncio.sleep(0.1)
        assert ctx.authorization.authorize_calls == 0, "预取绝不能调用 authorize 触发审批/审查"
        assert runner.calls == [] and attachments.calls == []
        assert scheduler.stats()["generations_started"] == 0
        assert cache.get("att_prefetch", 512) is None
        # read_only 同样不预取
        ctx.authorization = _FakeGateway("read_only")
        status_ro = await scheduler_module.prefetch_image_preview(app, "att_prefetch")
        assert status_ro.startswith("skipped:mode_read_only"), status_ro
        # 网关缺失：不预取
        ctx.authorization = None
        status_none = await scheduler_module.prefetch_image_preview(app, "att_prefetch")
        assert status_none == "skipped:no_gateway", status_none
        # unrestricted：低优先级入队 tier=512（一次，仅 512 档），不调用 authorize
        ctx.authorization = _FakeGateway("unrestricted")
        status_ok = await scheduler_module.prefetch_image_preview(app, "att_prefetch")
        assert status_ok == "prefetched", status_ok
        assert await _wait_until(lambda: scheduler.stats()["generations_completed"] == 1, timeout=10.0)
        assert ctx.authorization.authorize_calls == 0, "unrestricted 预取也不得调用 authorize"
        entry = cache.get("att_prefetch", 512)
        assert entry is not None and entry.tier == 512
        assert [c["tier"] for c in runner.calls] == [512], "预取只入队 tier=512，不预生成六档"
        # 已有在途/排队任务时预取让路（低优先级、不挤占显式请求）
        ctx.authorization = _FakeGateway("unrestricted")
        gate2 = threading.Event()
        scheduler2 = _make_scheduler(cache, attachments, runner=GateRunner(gate2))
        app.state.image_preview_scheduler = scheduler2
        pending = await scheduler2.request_generation("att_other", 256, path=Path("memory://other.png"))
        assert pending["status"] == "pending"
        busy_status = await scheduler_module.prefetch_image_preview(app, "att_prefetch")
        assert busy_status == "skipped:busy", busy_status
        gate2.set()
        await _wait_until(lambda: scheduler2.stats()["in_flight"] == 0, timeout=10.0)
        await scheduler2.close()
    finally:
        gate.set()
        await scheduler.close()


# ---------------------------------------------------------------------------
# 7. 生命周期辅助：invalidate_image_preview（cancel + cache invalidate）
# ---------------------------------------------------------------------------


async def test_invalidate_image_preview_cancels_and_clears_cache(tmp_path: Path):
    cache = _make_cache(tmp_path)
    gate = threading.Event()
    gate.set()
    runner = GateRunner(gate)
    attachments = MemoryAttachments(PNG_LARGE)
    scheduler = _make_scheduler(cache, attachments, runner=runner)
    app = _FakeApp(type("Ctx", (), {})(), cache=cache, scheduler=scheduler)
    try:
        await scheduler.request_generation("att_inv", 512, path=Path("memory://i.png"), media_type_hint="image/png")
        assert await _wait_until(lambda: scheduler.stats()["generations_completed"] == 1, timeout=10.0)
        assert cache.get("att_inv", 512) is not None
        result = scheduler_module.invalidate_image_preview(app, "att_inv")
        assert result["cache_removed"] == 1
        assert cache.get("att_inv", 512) is None
        # 幂等 + 未知 id 不抛
        assert scheduler_module.invalidate_image_preview(app, "att_inv")["cache_removed"] == 0
        assert scheduler_module.invalidate_image_preview(app, "att_unknown")["cache_removed"] == 0
        assert scheduler_module.invalidate_image_preview(app, "")["cache_removed"] == 0
    finally:
        await scheduler.close()
