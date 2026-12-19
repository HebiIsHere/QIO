"""Phase 4A2：按需图片预览的后台生成调度器（契约 §3.4）。

分工（严格不变量）：
  * 事件循环侧（async 方法）负责所有 DB/附件/授权/版本核对与缓存写入；
  * 专用 ThreadPoolExecutor(max_workers=1) 里的工作线程只做纯计算：
    不可变 bytes 快照 + tier + recipe + threading.Event 取消标志 → Agent A 的
    probe_image_source / generate_image_preview（不碰 SQLite/AttachmentService/asyncio/loop）；
  * 工作线程完成后用 loop.call_soon_threadsafe 把结果交回事件循环；事件循环再次核对
    取消/附件仍存在/内容版本仍一致，只有全部通过才写长期缓存（迟到/旧版本结果绝不写）。

资源与队列：
  * 同时最多 1 个生成任务执行；等待队列上限 16；同 (attachment_id, tier) 在途/排队合并；
    不同 tier 不合并；队列满立即返回 deferred（不阻塞请求）。
  * 申请摘要（resolve_verified_image_snapshot capture_bytes=True verify=False）前先看
    attachments.digest_executor_snapshot()：admitted 已满（>= max_admitted，含 active+queued）
    或 active+queued 明显紧张（>= max_active + 1）时返回 deferred（最多再试一次，短等），
    不排队等摘要、不抢占前台摘要。
  * 失败最多一次（不自动重试/不自旋）：记录 short cooldown；生成类失败在冷却期内同键显式
    请求返回 unavailable + 安全 reason code；摘要紧张/版本变化类失败冷却期内返回 deferred。
  * cancel_attachment(id) 撤出排队（不占线程）+ 标记运行中任务的取消事件 + 提升 generation
    使迟到结果作废；close() 拒绝新任务、撤出排队、等待运行中任务结束，幂等。

所有统计/快照仅含计数与安全短码，不含路径/令牌/文件名。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from agent.services import image_preview_cache as cache_module

logger = logging.getLogger(__name__)

IMAGE_PREVIEW_QUEUE_LIMIT = 16
IMAGE_PREVIEW_MAX_WORKERS = 1
IMAGE_PREVIEW_MAX_ATTEMPTS = 1
DEFAULT_FAILURE_COOLDOWN_S = 30.0
DEFAULT_DIGEST_RETRY_DELAY_S = 0.05
DEFAULT_DIGEST_RETRY_ATTEMPTS = 1
_CLOSE_JOIN_TIMEOUT_S = 30.0
#: 与 server.DEFAULT_IMAGE_CONTENT_SUFFIXES 同口径的可内联图片后缀（仅用于预取类型判断）。
PREFETCH_IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"})
_IMAGE_MEDIA_HINTS = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
}

_REASON_RE = re.compile(r"^[a-z][a-z0-9_]{0,47}$")


def safe_reason(value: Any, default: str = "generation_failed") -> str:
    raw = str(value or "").strip().lower()
    return raw if _REASON_RE.match(raw) else default


def media_type_hint_for_name(name: Any) -> str:
    suffix = Path(str(name or "")).suffix.lower()
    return _IMAGE_MEDIA_HINTS.get(suffix, "")


def _default_generate_runner(
    source: Any, tier: int, cancel: threading.Event | None, recipe_version: str
) -> Any:
    """默认 runner：调用 Agent A 的纯函数生成器（延迟导入，便于测试注入/独立演进）。"""
    from agent.services.image_preview import generate_image_preview

    return generate_image_preview(
        source,
        tier=int(tier),
        cancel=cancel,
        recipe_version=recipe_version,
    )


def _default_probe(payload: bytes, *, original_bytes: int, media_type: str) -> Any:
    from agent.services.image_preview import probe_image_source

    return probe_image_source(payload, original_bytes=original_bytes, media_type=media_type)


def _failure_reason(exc: BaseException) -> str:
    """从 Agent A 的 ImagePreviewFailure/Error 或普通异常提取安全短码。"""
    for attr in ("reason", "code"):
        raw = getattr(exc, attr, None)
        if raw is not None and str(raw).strip():
            return safe_reason(raw)
    return "generation_failed"


def _is_cancel_exception(exc: BaseException) -> bool:
    return safe_reason(_failure_reason(exc)) == "cancelled" or bool(
        getattr(exc, "cancelled", False)
    )


def _failure_retryable(exc: BaseException) -> bool:
    return bool(getattr(exc, "retryable", False))


# ---------------------------------------------------------------------------
# 内部数据结构
# ---------------------------------------------------------------------------


class _GenerationJob:
    __slots__ = (
        "attachment_id",
        "tier",
        "recipe_version",
        "generation",
        "content_version",
        "state",
        "cancel_event",
        "loop",
        "source_hint",
        "started_ns",
        "finished_ns",
        "future",
    )

    def __init__(
        self,
        *,
        attachment_id: str,
        tier: int,
        recipe_version: str,
        generation: int,
        cancel_event: threading.Event,
        loop: asyncio.AbstractEventLoop,
    ) -> None:
        self.attachment_id = str(attachment_id)
        self.tier = int(tier)
        self.recipe_version = str(recipe_version)
        self.generation = int(generation)
        self.content_version = ""
        self.state = "queued"  # queued → preparing → running → finished / cancelled / failed
        self.cancel_event = cancel_event
        self.loop = loop
        self.source_hint = ""
        self.started_ns = 0
        self.finished_ns = 0
        self.future: Any = None


@dataclass
class _WorkerOutcome:
    """工作线程 → 事件循环的不可变回传（不携带路径/令牌）。"""

    job: _GenerationJob
    ok: bool
    cancelled: bool = False
    result: Any = None
    failure_reason: str = ""
    retryable: bool = False
    error_type: str = ""
    started_ns: int = 0
    finished_ns: int = 0
    thread_id: int | None = None
    thread_name: str = ""


class _Cancelled(Exception):
    pass


class ImagePreviewScheduler:
    """单一后台生成调度器：每应用实例一个，挂在 app.state.image_preview_scheduler。"""

    def __init__(
        self,
        cache: Any | None,
        *,
        attachments: Any | None = None,
        queue_limit: int = IMAGE_PREVIEW_QUEUE_LIMIT,
        max_workers: int = IMAGE_PREVIEW_MAX_WORKERS,
        recipe_version: str | None = None,
        runner: Callable[..., Any] | None = None,
        probe: Callable[..., Any] | None = None,
        digest_snapshot: Callable[[], dict] | None = None,
        digest_retry_attempts: int = DEFAULT_DIGEST_RETRY_ATTEMPTS,
        digest_retry_delay_s: float = DEFAULT_DIGEST_RETRY_DELAY_S,
        failure_cooldown_s: float = DEFAULT_FAILURE_COOLDOWN_S,
        on_cache_written: Callable[[str, int], None] | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.cache = cache
        self.attachments = attachments
        self.queue_limit = max(1, int(queue_limit))
        self.max_workers = max(1, int(max_workers))
        self._recipe_version = str(
            recipe_version
            if recipe_version is not None
            else cache_module.default_image_preview_recipe_version()
        )
        self._runner = runner or _default_generate_runner
        self._probe = probe
        self._digest_snapshot = digest_snapshot
        self._digest_retry_attempts = max(0, int(digest_retry_attempts))
        self._digest_retry_delay_s = max(0.0, float(digest_retry_delay_s))
        self._failure_cooldown_s = max(0.0, float(failure_cooldown_s))
        self._on_cache_written = on_cache_written
        self._clock: Callable[[], float] = clock or time.monotonic
        self._pool = ThreadPoolExecutor(
            max_workers=self.max_workers, thread_name_prefix="qio-image-preview"
        )
        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        # 每个 (attachment_id, tier) 的排队/准备中/运行中 job（合并与容量依据）
        self._inflight: dict[tuple[str, int], _GenerationJob] = {}
        # 已提交到专用线程池（运行中）的 job，用于 close 等待
        self._running: dict[tuple[str, int], _GenerationJob] = {}
        # 后台“准备”任务（事件循环侧 await A1 摘要 + 提交线程池）：不阻塞 HTTP 请求；
        # id(job) -> asyncio.Task；close 会撤出/等待它们，绝不让任务在 loop 关闭后还写缓存。
        self._prepare_tasks: dict[int, asyncio.Task] = {}
        self._last_prepare_task: asyncio.Task | None = None
        # (附件, tier) -> (until, reason) 仅生成类失败使用冷却
        self._failure_cooldown: dict[tuple[str, int], tuple[float, str]] = {}
        # (附件, tier) -> (reason, at) 暂态失败（不冷却，下次显式请求可重试）
        self._last_transient: dict[tuple[str, int], tuple[str, float]] = {}
        # (附件, tier) 当前活跃 generation（cancel/invalidate 后旧 job 的结果必须丢弃）
        self._generation_counter: dict[tuple[str, int], int] = {}
        self._closed = False
        self._closing = False
        self._workers = 0
        self._counters: dict[str, int] = {
            "generations_started": 0,
            "generations_completed": 0,
            "generations_cancelled": 0,
            "generations_failed": 0,
            "deferred": 0,
            "merged": 0,
            "cache_writes": 0,
            "cache_write_skipped": 0,
            "late_discarded": 0,
            "version_changed": 0,
            "invalidated": 0,
            "cancelled_queued": 0,
            "cancelled_running": 0,
            "digest_busy": 0,
            "digest_calls": 0,
            "digest_retry": 0,
            "digest_failed": 0,
            "probe_failed": 0,
            "unavailable": 0,
            "close_calls": 0,
            "merged_running": 0,
        }

    # ------------------------------------------------------------------ 基础属性

    @property
    def recipe_version(self) -> str:
        return self._recipe_version

    @property
    def closed(self) -> bool:
        with self._lock:
            return self._closed or self._closing

    def _now(self) -> float:
        try:
            return float(self._clock())
        except Exception:  # noqa: BLE001
            return time.monotonic()

    def _next_generation_locked(self, attachment_id: str, tier: int) -> int:
        key = (str(attachment_id), int(tier))
        value = int(self._generation_counter.get(key, 0)) + 1
        self._generation_counter[key] = value
        return value

    # ------------------------------------------------------------------ 摘要紧张检测

    def _digest_tight(self) -> tuple[bool, dict]:
        """申请摘要前的前台优先检查：A1 有界执行器 admitted/active 紧张即让路（返回 deferred）。

        默认实现读 attachments.digest_executor_snapshot()（max_active=2，max_admitted=8）；
        也可注入 digest_snapshot。取不到快照时保守按「不紧张」继续。
        """
        snapshot: dict = {}
        getter = self._digest_snapshot
        if getter is None:
            try:
                from agent.services import attachments as attachments_module

                getter = getattr(attachments_module, "digest_executor_snapshot", None)
                if getter is None and self.attachments is not None:
                    getter = getattr(self.attachments, "digest_executor_snapshot", None)
            except Exception:  # noqa: BLE001
                getter = None
        if getter is None:
            return False, snapshot
        try:
            raw = getter()
        except Exception:  # noqa: BLE001
            return False, snapshot
        if not isinstance(raw, dict):
            return False, snapshot
        try:
            snapshot = {
                "active": int(raw.get("active", 0) or 0),
                "admitted": int(raw.get("admitted", 0) or 0),
                "queued": int(raw.get("queued", 0) or 0),
                "max_active": int(raw.get("max_active", 2) or 2),
                "max_admitted": int(raw.get("max_admitted", 8) or 8),
            }
        except (TypeError, ValueError):
            return False, {}
        # 前台摘要优先：admitted 已满，或 active 已满且已有排队，或 active+queued 超过阈值
        # （阈值 = max_active + 1：给前台留至少一个 active 槽与大部分排队空间）即退让。
        if snapshot["admitted"] >= snapshot["max_admitted"]:
            return True, snapshot
        if snapshot["active"] >= snapshot["max_active"] and snapshot["queued"] >= 1:
            return True, snapshot
        if snapshot["active"] + snapshot["queued"] >= snapshot["max_active"] + 1:
            return True, snapshot
        return False, snapshot

    # ------------------------------------------------------------------ 取消/失效

    def cancel_attachment(self, attachment_id: str) -> dict:
        """取消该附件所有排队/运行中的预览生成；提升 generation 使迟到结果作废（幂等）。"""
        aid = str(attachment_id or "")
        with self._lock:
            if not aid:
                return {"queued": 0, "running": 0}
            # 提升该附件所有档位/key 的 generation：任何在途旧 job 的回写都判为迟到。
            bumped: set[tuple[str, int]] = set()
            for key in list(self._generation_counter.keys()):
                if key[0] == aid:
                    self._generation_counter[key] = int(self._generation_counter.get(key, 0)) + 1
                    bumped.add(key)
            for key in list(self._inflight.keys()):
                if key[0] == aid and key not in bumped:
                    self._generation_counter[key] = int(self._generation_counter.get(key, 0)) + 1
                    bumped.add(key)
            queued = 0
            running = 0
            for key, job in list(self._inflight.items()):
                if key[0] != aid:
                    continue
                job.cancel_event.set()
                if job.state in ("queued", "preparing"):
                    job.state = "cancelled"
                    self._inflight.pop(key, None)
                    queued += 1
                    self._counters["cancelled_queued"] += 1
                    self._counters["generations_cancelled"] += 1
                    self._failure_cooldown.pop(key, None)
                    self._last_transient.pop(key, None)
                    if job.future is not None:
                        try:
                            job.future.cancel()
                        except Exception:  # noqa: BLE001
                            pass
                else:
                    running += 1
                    self._counters["cancelled_running"] += 1
            # 生命周期边界（删除/重定位/重试/失效）之后是全新状态：该附件所有档位的失败冷却与
            # 暂态记录一并清除，允许下一次显式请求重新尝试（仍然每次最多一次、不自旋）。
            for key in [k for k in list(self._failure_cooldown.keys()) if k[0] == aid]:
                self._failure_cooldown.pop(key, None)
            for key in [k for k in list(self._last_transient.keys()) if k[0] == aid]:
                self._last_transient.pop(key, None)
            if queued or running:
                self._counters["invalidated"] += 1
            self._cond.notify_all()
            return {"queued": queued, "running": running}

    def invalidate_attachment(self, attachment_id: str) -> dict:
        """取消生成 + 清缓存（供生命周期边界统一调用；cache 可能不存在）。"""
        result = self.cancel_attachment(attachment_id)
        removed = 0
        if self.cache is not None:
            try:
                removed = int(self.cache.invalidate_attachment(attachment_id) or 0)
            except Exception:  # noqa: BLE001
                logger.warning("image preview cache invalidate failed")
        return {
            "cancelled_queued": result.get("queued", 0),
            "cancelled_running": result.get("running", 0),
            "cache_removed": removed,
        }

    # ------------------------------------------------------------------ 状态快照

    def _snapshot_locked(self) -> dict:
        active = len(self._running)
        preparing = sum(1 for job in self._inflight.values() if job.state == "preparing")
        queued = len(self._inflight) - active
        stats: dict[str, Any] = {
            "active_generations": active,
            "queued": queued,
            "preparing": preparing,
            "in_flight": len(self._inflight),
            "queue_limit": self.queue_limit,
            "max_workers": self.max_workers,
            "busy_limit": self.max_workers + self.queue_limit,
            "closed": bool(self._closed or self._closing),
            "accepting": not (self._closed or self._closing),
            "workers_started": len(self._running),
            "prepare_tasks": len(self._prepare_tasks),
            "recipe_version": self._recipe_version,
        }
        stats.update({key: int(value) for key, value in self._counters.items()})
        return stats

    def stats(self) -> dict:
        with self._lock:
            return self._snapshot_locked()

    def snapshot(self) -> dict:
        with self._lock:
            out = self._snapshot_locked()
            out["inflight_keys"] = [
                {"tier": key[1], "state": job.state}
                for key, job in sorted(self._inflight.items(), key=lambda item: (item[0][0], item[0][1]))
            ]
            out["cooldown_entries"] = len(self._failure_cooldown)
            out["transient_entries"] = len(self._last_transient)
            return out

    # ------------------------------------------------------------------ 工作线程：纯计算

    def _emit_worker_outcome(self, job: _GenerationJob, outcome: _WorkerOutcome) -> None:
        try:
            job.loop.call_soon_threadsafe(self._on_worker_done, outcome)
        except Exception:  # noqa: BLE001 - loop 已关闭（关闭/退出竞态）：结果丢弃
            logger.debug("image preview worker outcome after loop closed; result discarded")
            with self._lock:
                self._cond.notify_all()

    def _run_in_worker(self, job: _GenerationJob, payload: bytes, source_hint: str) -> _WorkerOutcome:
        """专用线程池里执行的唯一计算函数：纯计算；绝不碰 DB/服务对象/asyncio。"""
        started = time.monotonic()
        thread_id = threading.get_ident()
        thread_name = threading.current_thread().name

        def _done(**kwargs: Any) -> _WorkerOutcome:
            return _WorkerOutcome(
                job=job,
                started_ns=int(started * 1_000_000_000),
                finished_ns=int(time.monotonic() * 1_000_000_000),
                thread_id=thread_id,
                thread_name=thread_name,
                **kwargs,
            )

        try:
            if job.cancel_event.is_set():
                raise _Cancelled()
            # 1) 轻量探测（不完整解码、不放宽 Pillow 保护）：Agent A 的 probe_image_source
            source = None
            probe_fn = self._probe
            if probe_fn is None:
                try:
                    from agent.services import image_preview as _image_preview_module

                    probe_fn = getattr(_image_preview_module, "probe_image_source", None)
                    if probe_fn is None:
                        probe_fn = getattr(_image_preview_module, "inspect_image_source", None)
                except Exception:  # noqa: BLE001 - A 未落盘/导入失败：交给注入的 runner 自行处理
                    probe_fn = None
            if probe_fn is not None:
                try:
                    source = probe_fn(payload, original_bytes=len(payload), media_type=source_hint)
                except BaseException as exc:
                    if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                        raise
                    if _is_cancel_exception(exc) or job.cancel_event.is_set():
                        raise _Cancelled() from None
                    # 探测失败本身是业务终态（invalid_format/corrupt/animated/too_large/unavailable…）
                    reason = _failure_reason(exc)
                    return _done(
                        ok=False,
                        cancelled=False,
                        failure_reason=reason,
                        retryable=False,
                        error_type=type(exc).__name__,
                    )
            if job.cancel_event.is_set():
                raise _Cancelled()
            # 1b) 把本次作业的真实附件 id/内容版本绑定到不可变源描述上（若它是 Agent A 的
            # ImagePreviewSource 冻结数据类）：generate_image_preview 会据此填充 Result.key，
            # 使结果自带与快照一致的 (attachment_id, content_version)。只替换为同值新对象，
            # 不修改源对象、不接触任何外部状态。
            if source is not None and job.attachment_id and job.content_version:
                try:
                    import dataclasses as _dataclasses

                    field_names = {f.name for f in _dataclasses.fields(source)}
                    if {"attachment_id", "content_version"} <= field_names:
                        source = _dataclasses.replace(
                            source,
                            attachment_id=job.attachment_id,
                            content_version=job.content_version,
                        )
                except Exception:  # noqa: BLE001 - 注入的测试源对象可能不是 dataclass：保持原样
                    pass
            # 2) 完整生成：返回 ImagePreviewResult（key/payload 等）
            result = self._runner(source, job.tier, job.cancel_event, job.recipe_version)
            if job.cancel_event.is_set():
                raise _Cancelled()
            return _done(ok=True, result=result)
        except _Cancelled:
            return _done(
                ok=False,
                cancelled=True,
                failure_reason="cancelled",
                retryable=False,
                error_type="cancelled",
            )
        except asyncio.CancelledError:
            # 工作线程里不应出现 asyncio 取消；按取消处理，不向外抛。
            return _done(
                ok=False,
                cancelled=True,
                failure_reason="cancelled",
                retryable=False,
                error_type="cancelled",
            )
        except BaseException as exc:  # noqa: BLE001 - Agent A 的 failure 或编码异常
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
            cancel_now = job.cancel_event.is_set() or _is_cancel_exception(exc)
            reason = "cancelled" if cancel_now else _failure_reason(exc)
            return _done(
                ok=False,
                cancelled=bool(cancel_now),
                failure_reason=reason,
                retryable=False if cancel_now else _failure_retryable(exc),
                error_type=type(exc).__name__,
            )

    def _worker_entry(self, job: _GenerationJob, payload: bytes, source_hint: str) -> None:
        """线程池入口：登记运行态 → 纯计算 → loop.call_soon_threadsafe 回传事件循环。"""
        if job.cancel_event.is_set() or job.state == "cancelled":
            # 排队期间已被取消：直接回传取消结果，不登记运行态、不触碰任何计算。
            self._emit_worker_outcome(
                job,
                _WorkerOutcome(
                    job=job,
                    ok=False,
                    cancelled=True,
                    failure_reason="cancelled",
                    retryable=False,
                    error_type="cancelled",
                ),
            )
            return
        with self._lock:
            if job.cancel_event.is_set() or job.state == "cancelled":
                cancelled_early = True
            else:
                cancelled_early = False
                job.state = "running"
                job.started_ns = int(time.monotonic() * 1_000_000_000)
                key = (job.attachment_id, job.tier)
                self._running[key] = job
                self._workers += 1
                self._cond.notify_all()
        if cancelled_early:
            self._emit_worker_outcome(
                job,
                _WorkerOutcome(
                    job=job,
                    ok=False,
                    cancelled=True,
                    failure_reason="cancelled",
                    retryable=False,
                    error_type="cancelled",
                ),
            )
            return
        try:
            try:
                outcome = self._run_in_worker(job, payload, source_hint)
            except BaseException as exc:  # noqa: BLE001 - 绝不能把异常丢在线程池里无人接
                outcome = _WorkerOutcome(
                    job=job,
                    ok=False,
                    cancelled=job.cancel_event.is_set(),
                    failure_reason="cancelled" if job.cancel_event.is_set() else _failure_reason(exc),
                    retryable=False,
                    error_type=type(exc).__name__,
                    thread_id=threading.get_ident(),
                    thread_name=threading.current_thread().name,
                )
            try:
                job.loop.call_soon_threadsafe(self._on_worker_done, outcome)
            except Exception:  # noqa: BLE001 - loop 已关闭（关闭/退出竞态）：结果丢弃
                logger.debug("image preview worker finished after loop closed; result discarded")
                with self._lock:
                    if self._running.get((job.attachment_id, job.tier)) is job:
                        self._running.pop((job.attachment_id, job.tier), None)
                    self._cond.notify_all()
        finally:
            with self._lock:
                job.finished_ns = int(time.monotonic() * 1_000_000_000)
                self._workers = max(0, self._workers - 1)
                self._cond.notify_all()

    # ------------------------------------------------------------------ 事件循环：调度/提交

    def _reserve_locked(self, attachment_id: str, tier: int) -> tuple[str, _GenerationJob | None]:
        """纯同步占位决策：返回 ('merged'|'deferred'|'unavailable'|'accepted', job)。"""
        key = (attachment_id, tier)
        existing = self._inflight.get(key)
        if existing is not None:
            if existing.state in ("queued", "preparing", "running"):
                self._counters["merged"] += 1
                if existing.state == "running":
                    self._counters["merged_running"] += 1
                return "merged", existing
            self._inflight.pop(key, None)
        now = self._now()
        cooldown = self._failure_cooldown.get(key)
        if cooldown is not None:
            until, reason = cooldown
            if now < until:
                # 冷却期内不再触发生成：请求直接得到 unavailable + 上次失败的安全原因码
                self._counters["unavailable"] += 1
                return "unavailable", None
            self._failure_cooldown.pop(key, None)
        # 容量：运行中 + 准备中 + 排队中（每个占一个等待位）不得超过 max_workers + queue_limit
        if len(self._inflight) >= self.max_workers + self.queue_limit:
            self._counters["deferred"] += 1
            return "deferred", None
        # 前台摘要优先：申请摘要前先看 A1 有界执行器是否紧张（admitted 满 / active 满且有排队 /
        # active+queued 超阈值）→ 立即让路 deferred（不占摘要槽、不排队等待、不阻塞 HTTP）。
        tight, _snap = self._digest_tight()
        if tight:
            self._counters["digest_busy"] += 1
            self._counters["deferred"] += 1
            return "digest_busy", None
        generation = self._next_generation_locked(attachment_id, tier)
        job = _GenerationJob(
            attachment_id=attachment_id,
            tier=tier,
            recipe_version=self._recipe_version,
            generation=generation,
            cancel_event=threading.Event(),
            loop=asyncio.get_running_loop(),
        )
        job.state = "preparing"
        self._inflight[key] = job
        self._counters["generations_started"] += 1
        return "accepted", job

    async def request_generation(
        self,
        attachment_id: str,
        tier: int,
        *,
        path: Any,
        media_type_hint: str = "",
        prefetch: bool = False,
        wait: bool = False,
    ) -> dict:
        """请求（或在途合并）一次后台生成。由路由/预取钩子在授权通过后调用。

        关键语义（Phase 4A2 修复）：**默认立即返回**，绝不等待源摘要/生成：
          * 新任务：同步占位后立刻把"取快照 + 提交专用线程池"作为后台 asyncio 任务启动，
            返回 {"status": "pending", "tier": T}；HTTP 首次 202 不因完整摘要而阻塞。
          * 合并：返回 {"status": "pending", "tier": T, "merged": True}。
          * 容量满：{"status": "deferred", "tier": T}。
          * 生成类失败冷却期内：{"status": "unavailable", "tier": T, "reason": <安全短码>}。
        后台准备任务属于调度器（不属于请求）：请求断开后任务继续，直到完成/取消/关闭；
        调度器 cancel_attachment/close 会撤出准备中任务并置取消事件。

        wait=True 仅用于测试/诊断：等待该 job 离开准备阶段（完成/失败/取消）后再返回；
        生产路由不使用。
        """
        aid = str(attachment_id or "")
        try:
            tier_value = int(tier)
        except (TypeError, ValueError):
            return {"status": "deferred", "tier": 0, "reason": "invalid_tier"}
        task: asyncio.Task | None = None
        with self._lock:
            if self._closed or self._closing:
                return {"status": "deferred", "tier": tier_value, "reason": "shutting_down"}
            decision, job = self._reserve_locked(aid, tier_value)
            if decision == "merged":
                return {"status": "pending", "tier": tier_value, "merged": True}
            if decision == "deferred":
                return {"status": "deferred", "tier": tier_value}
            if decision == "unavailable":
                reason = ""
                cooldown = self._failure_cooldown.get((aid, tier_value))
                if cooldown is not None:
                    reason = cooldown[1]
                return {"status": "unavailable", "tier": tier_value, "reason": reason}
            if decision == "digest_busy":
                return {"status": "deferred", "tier": tier_value, "reason": "digest_busy"}
            assert job is not None
            # 后台准备任务：属于调度器，不随 HTTP 请求生命周期取消。
            loop = job.loop
            task = loop.create_task(
                self._prepare_and_submit(job, path=path, media_type_hint=media_type_hint)
            )
            self._prepare_tasks[id(job)] = task
            task.add_done_callback(self._on_prepare_task_done)
        # 锁外立即返回 pending：_prepare_and_submit 第一个 await 前的代码在下一 tick 才运行。
        if wait:
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                # 调用方取消等待：后台任务属于调度器，继续运行（不撤出）。
                pass
            return {"status": "pending", "tier": tier_value}
        return {"status": "pending", "tier": tier_value}

    def _on_prepare_task_done(self, task: asyncio.Task) -> None:
        """后台准备任务收尾：记录异常/清理登记（绝不让异常无人取走）。"""
        # 按 task 身份移除登记（后台任务不携带外部闭包/服务对象）
        with self._lock:
            for key, value in list(self._prepare_tasks.items()):
                if value is task:
                    self._prepare_tasks.pop(key, None)
            self._last_prepare_task = task
            self._cond.notify_all()
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.warning(
                "image preview prepare task failed: %s", type(exc).__name__
            )

    async def _prepare_and_submit(self, job: _GenerationJob, *, path: Any, media_type_hint: str) -> None:
        """后台任务（事件循环侧）：取同一快照 bytes+version（A1 有界摘要执行器），再交给专用线程池。

        不阻塞 HTTP 请求；取消/关闭时由 cancel_attachment/close 置取消事件并撤出（见 _withdraw_preparing）。
        摘要紧张时按 digest_tight/retry 策略让路（deferred 记录，不占前台摘要槽）。
        """
        aid = job.attachment_id
        tier_value = job.tier
        attachments = self.attachments
        try:
            if attachments is None:
                with self._lock:
                    self._fail_job_locked(job, "service_unavailable", retryable=True)
                return

            snapshot = None
            attempts = 1 + self._digest_retry_attempts
            for attempt in range(attempts):
                if job.cancel_event.is_set() or self._job_is_stale(job):
                    break
                tight, _snap = self._digest_tight()
                if tight:
                    with self._lock:
                        self._counters["digest_busy"] += 1
                    if attempt < attempts - 1:
                        with self._lock:
                            self._counters["digest_retry"] += 1
                        await asyncio.sleep(self._digest_retry_delay_s)
                        continue
                    with self._lock:
                        self._fail_job_locked(job, "digest_busy", retryable=True)
                    return
                with self._lock:
                    self._counters["digest_calls"] += 1
                try:
                    snapshot = await attachments.resolve_verified_image_snapshot(
                        aid,
                        path=path,
                        capture_bytes=True,
                        verify=False,
                    )
                except asyncio.CancelledError:
                    # 后台任务被取消（只在 close 撤出时）：按取消收敛，不向外泄漏异常。
                    with self._lock:
                        self._finish_cancelled(job)
                    return
                except Exception:  # noqa: BLE001 - 摘要失败/超额 → 不写缓存，不重试（最多一次）
                    snapshot = None
                if snapshot is not None:
                    break
                if job.cancel_event.is_set() or self._job_is_stale(job):
                    break
                if attempt < attempts - 1:
                    with self._lock:
                        self._counters["digest_retry"] += 1
                    continue
            if job.cancel_event.is_set() or self._job_is_stale(job):
                with self._lock:
                    self._finish_cancelled(job)
                return
            if snapshot is None:
                with self._lock:
                    self._counters["digest_failed"] += 1
                    self._fail_job_locked(job, "digest_failed", retryable=True)
                return
            payload = getattr(snapshot, "payload_bytes", None)
            version = str(getattr(snapshot, "version", "") or "")
            if not isinstance(payload, (bytes, bytearray, memoryview)) or not payload or not version:
                with self._lock:
                    self._counters["digest_failed"] += 1
                    self._fail_job_locked(job, "digest_failed", retryable=True)
                return
            frozen = bytes(payload)
            with self._lock:
                if job.cancel_event.is_set() or self._job_is_stale(job) or job.state != "preparing":
                    self._finish_cancelled(job)
                    return
                job.content_version = version
                job.source_hint = str(media_type_hint or "")
                job.state = "queued"
                try:
                    job.future = self._pool.submit(self._worker_entry, job, frozen, job.source_hint)
                except RuntimeError:
                    # 线程池已关闭（close 竞态）：撤出并收敛，不写缓存。
                    self._finish_cancelled(job)
                    return
        except asyncio.CancelledError:
            with self._lock:
                self._finish_cancelled(job)
            raise
        except Exception:  # noqa: BLE001 - 后台任务任何意外：保守失败、不写长期缓存、不抛给无人 await 的 task
            with self._lock:
                if self._inflight.get((job.attachment_id, job.tier)) is job and job.state in ("preparing", "queued"):
                    self._fail_job_locked(job, "prepare_failed", retryable=True)

    # ------------------------------------------------------------------ 事件循环：完成/失败回传

    def _job_is_stale(self, job: _GenerationJob) -> bool:
        with self._lock:
            latest = self._generation_counter.get((job.attachment_id, job.tier))
            if latest is not None and job.generation != int(latest):
                return True
            current = self._inflight.get((job.attachment_id, job.tier))
            return current is not job

    def _finish_cancelled(self, job: _GenerationJob) -> None:
        key = (job.attachment_id, job.tier)
        if self._inflight.get(key) is job:
            self._inflight.pop(key, None)
        if self._running.get(key) is job:
            self._running.pop(key, None)
        if job.state != "cancelled":
            job.state = "cancelled"
            self._counters["generations_cancelled"] += 1
        self._cond.notify_all()

    def _fail_job_locked(self, job: _GenerationJob, reason: str, *, retryable: bool = False) -> None:
        key = (job.attachment_id, job.tier)
        if self._inflight.get(key) is job:
            self._inflight.pop(key, None)
        if self._running.get(key) is job:
            self._running.pop(key, None)
        job.state = "failed"
        self._counters["generations_failed"] += 1
        safe = safe_reason(reason)
        if retryable:
            # 摘要紧张/版本变化/摘要失败等暂态：不设长冷却，下次显式请求可重试（每次最多尝试一次，
            # 不自旋）；仅记录最近暂态原因供诊断。
            self._last_transient[key] = (safe, self._now())
        elif self._failure_cooldown_s > 0:
            # 生成类失败：冷却期内同键显式请求返回 202 unavailable + 安全 reason，不重复触发生成。
            self._failure_cooldown[key] = (self._now() + self._failure_cooldown_s, safe)
        self._cond.notify_all()

    def _on_worker_done(self, outcome: _WorkerOutcome) -> None:
        """事件循环回调：失败/取消记账；成功则异步核对并写缓存（不阻塞 loop）。"""
        job = outcome.job
        if outcome.cancelled or job.cancel_event.is_set():
            with self._lock:
                self._finish_cancelled(job)
                self._cond.notify_all()
            return
        if not outcome.ok:
            with self._lock:
                if self._job_is_stale(job):
                    self._finish_cancelled(job)
                    return
                reason = safe_reason(outcome.failure_reason)
                if reason in ("unavailable", "animated"):
                    self._counters["unavailable"] += 1
                self._fail_job_locked(job, reason, retryable=False)
            return
        try:
            task = job.loop.create_task(self._finalize_success(job, outcome.result))
        except Exception:  # noqa: BLE001 - loop 关闭中：结果丢弃
            with self._lock:
                self._finish_cancelled(job)
            return
        task.add_done_callback(self._note_task_failure)

    @staticmethod
    def _note_task_failure(task: asyncio.Task) -> None:
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.warning("image preview finalize task failed: %s", type(exc).__name__)

    async def _finalize_success(self, job: _GenerationJob, result: Any) -> None:
        aid = job.attachment_id
        tier_value = job.tier
        key = (aid, tier_value)
        try:
            if job.cancel_event.is_set() or self._job_is_stale(job):
                with self._lock:
                    self._counters["late_discarded"] += 1
                    self._finish_cancelled(job)
                return
            # 1) 结果形态核对：必须绑定同一快照版本、档位；payload 为不可变 bytes 且不超上限
            payload = getattr(result, "payload", None)
            if payload is None:
                payload = getattr(result, "payload_bytes", None)
            if not isinstance(payload, (bytes, bytearray, memoryview)):
                raise ValueError("preview result has no bytes")
            frozen = bytes(payload)
            if not frozen:
                raise ValueError("preview result is empty")
            result_key = getattr(result, "key", None)
            # generate_image_preview 被调用时不知道附件 id / 内容版本（纯函数只收源字节与档位），
            # 它产出的 Result.key 可能把 attachment_id/content_version 留空；这两项由调度器用
            # 本次快照的真实 id/version 绑定。recipe/tier 必须与请求一致；若结果自带非空
            # id/version，也必须吻合，否则视为错配、绝不写缓存。
            result_attachment = str(getattr(result_key, "attachment_id", "") or "")
            result_version = str(getattr(result_key, "content_version", "") or "")
            result_recipe = str(getattr(result_key, "recipe_version", "") or "")
            result_tier = int(getattr(result_key, "tier", tier_value))
            if (
                (result_attachment and result_attachment != aid)
                or result_tier != tier_value
                or result_recipe != job.recipe_version
                or (result_version and result_version != job.content_version)
            ):
                raise ValueError("preview result key mismatch")
            # 2) 回写前核对：附件仍存在、内容版本仍等于快照版本（再次 verify，不捕获 bytes）
            current_version = ""
            still_exists = False
            attachments = self.attachments
            try:
                if attachments is not None:
                    att = attachments.get(aid, check=False)
                    still_exists = att is not None
                    if still_exists:
                        verify_outcome = await attachments.resolve_verified_image_snapshot(
                            aid, path=None, capture_bytes=False, verify=True
                        )
                        if verify_outcome is not None:
                            current_version = str(getattr(verify_outcome, "version", "") or "")
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - 核对失败按「不可确认」保守不写
                current_version = ""
            if job.cancel_event.is_set() or self._job_is_stale(job):
                with self._lock:
                    self._counters["late_discarded"] += 1
                    self._finish_cancelled(job)
                return
            if not still_exists:
                with self._lock:
                    self._counters["late_discarded"] += 1
                    self._finish_cancelled(job)
                return
            if not current_version or current_version != job.content_version:
                with self._lock:
                    self._counters["version_changed"] += 1
                    self._fail_job_locked(job, "version_changed", retryable=True)
                return
            # 3) 写入长期缓存（to_thread 单次，避免大写入阻塞 loop）；写入前后均核对取消
            if job.cancel_event.is_set() or self._job_is_stale(job):
                with self._lock:
                    self._counters["late_discarded"] += 1
                    self._finish_cancelled(job)
                return
            cache = self.cache
            if cache is None:
                with self._lock:
                    self._fail_job_locked(job, "cache_unavailable", retryable=True)
                return
            key_obj = self._result_key(job, result)
            written = await asyncio.to_thread(self._store_result, cache, key_obj, result, frozen)
            if job.cancel_event.is_set() or self._job_is_stale(job):
                # 迟到：写入后才发现被取消/失效 → 尽力撤销刚写的条目，绝不留旧版本
                with self._lock:
                    self._counters["late_discarded"] += 1
                if written is not None:
                    try:
                        await asyncio.to_thread(
                            self._discard_written,
                            cache,
                            job.attachment_id,
                            job.tier,
                            job.content_version,
                        )
                    except Exception:  # noqa: BLE001
                        pass
                with self._lock:
                    self._finish_cancelled(job)
                return
            if written is None:
                with self._lock:
                    self._counters["cache_write_skipped"] += 1
                    self._fail_job_locked(job, "cache_write_failed", retryable=True)
                return
            with self._lock:
                self._counters["cache_writes"] += 1
                if self._inflight.get(key) is job:
                    self._inflight.pop(key, None)
                if self._running.get(key) is job:
                    self._running.pop(key, None)
                job.state = "finished"
                self._counters["generations_completed"] += 1
                self._cond.notify_all()
            if self._on_cache_written is not None:
                try:
                    self._on_cache_written(aid, tier_value)
                except Exception:  # noqa: BLE001
                    pass
        except asyncio.CancelledError:
            with self._lock:
                if self._inflight.get(key) is job:
                    self._counters["late_discarded"] += 1
                    self._finish_cancelled(job)
            raise
        except Exception:  # noqa: BLE001 - 结果形态/内部异常：不写长期缓存，记录失败
            with self._lock:
                if self._inflight.get(key) is job:
                    self._fail_job_locked(job, "generation_failed", retryable=False)

    @staticmethod
    def _result_key(job: _GenerationJob, result: Any) -> Any:
        from agent.services.image_preview import ImagePreviewKey

        return ImagePreviewKey(
            attachment_id=job.attachment_id,
            content_version=job.content_version,
            recipe_version=job.recipe_version,
            tier=job.tier,
        )

    @staticmethod
    def _store_result(cache: Any, key_obj: Any, result: Any, frozen: bytes) -> Any:
        """工作线程里调用 cache.store；payload 统一用已核对的不可变 bytes。"""
        try:
            view = _FrozenResult(result, frozen)
            return cache.store(key_obj, view)
        except Exception:  # noqa: BLE001
            logger.warning("image preview cache store failed in worker", exc_info=True)
            return None

    @staticmethod
    def _discard_written(cache: Any, attachment_id: str, tier: int, content_version: str) -> None:
        try:
            entry = cache.get(attachment_id, tier)
            if entry is not None and getattr(entry, "content_version", "") == content_version:
                cache.invalidate_attachment(attachment_id)
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ 关闭

    async def close(self) -> None:
        """应用关闭：拒绝新任务、撤出排队、等待运行中任务结束（幂等，有界等待）。"""
        with self._lock:
            if self._closed:
                return
            self._closing = True
            prepare_tasks: list[asyncio.Task] = []
            for job in list(self._inflight.values()):
                job.cancel_event.set()
                if job.state in ("queued", "preparing"):
                    if job.state == "preparing":
                        task = self._prepare_tasks.get(id(job))
                        if task is not None and not task.done():
                            prepare_tasks.append(task)
                    job.state = "cancelled"
                    self._inflight.pop((job.attachment_id, job.tier), None)
                    self._counters["cancelled_queued"] += 1
                    self._counters["generations_cancelled"] += 1
                    if job.future is not None:
                        try:
                            job.future.cancel()
                        except Exception:  # noqa: BLE001
                            pass
                else:
                    self._counters["cancelled_running"] += 1
            self._cond.notify_all()
        # 撤出仍 await 摘要/准备中的后台任务（它们已收到取消事件；cancel 促使其尽快返回；
        # 摘要线程本身不可强停，但其结果会被丢弃、绝不写缓存）。
        for task in prepare_tasks:
            task.cancel()
        for task in prepare_tasks:
            with contextlib.suppress(BaseException):
                await task
        try:
            await asyncio.to_thread(self._join_running)
        except Exception:  # noqa: BLE001
            logger.warning("image preview scheduler join failed")
        finally:
            with self._lock:
                self._running.clear()
                self._inflight.clear()
                self._prepare_tasks.clear()
                self._closed = True
                self._closing = False
                self._counters["close_calls"] += 1
                self._cond.notify_all()
            try:
                await asyncio.to_thread(self._pool.shutdown, wait=False, cancel_futures=True)
            except Exception:  # noqa: BLE001
                logger.warning("image preview executor shutdown failed")
            try:
                cache = self.cache
                if cache is not None and hasattr(cache, "close"):
                    await asyncio.to_thread(cache.close)
            except Exception:  # noqa: BLE001
                logger.warning("image preview cache flush on close failed")

    def _join_running(self, timeout: float | None = None) -> bool:
        """阻塞等待运行中的工作线程退出（只在 to_thread 里调用）。"""
        deadline = time.monotonic() + (timeout if timeout is not None else _CLOSE_JOIN_TIMEOUT_S)
        with self._lock:
            while self._workers > 0 and not self._closed:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._cond.wait(min(0.5, remaining))
            return self._workers == 0


class _FrozenResult:
    """把已核对的不可变 payload 包装成与 ImagePreviewResult 同形的只读视图（供 cache.store）。"""

    __slots__ = ("_result", "payload")

    def __init__(self, result: Any, payload: bytes) -> None:
        self._result = result
        self.payload = payload

    def __getattr__(self, name: str) -> Any:
        if name == "payload_bytes":
            return self.payload
        return getattr(self._result, name)


# ---------------------------------------------------------------------------
# 应用挂载与生命周期辅助（server.py / preview_routes.py 只调用这些公开函数）
# ---------------------------------------------------------------------------


def services_of(app: Any) -> tuple[Any | None, ImagePreviewScheduler | None]:
    """取 app 上已构建的 (cache, scheduler)；测试可替换 app.state / ctx 上的同名属性。"""
    state = getattr(app, "state", None)
    ctx = getattr(state, "ctx", None) if state is not None else None
    cache = getattr(state, "image_preview_cache", None) if state is not None else None
    if cache is None and ctx is not None:
        cache = getattr(ctx, "image_preview_cache", None)
    scheduler = getattr(state, "image_preview_scheduler", None) if state is not None else None
    if scheduler is None and ctx is not None:
        scheduler = getattr(ctx, "image_preview_scheduler", None)
    if scheduler is not None and not (
        callable(getattr(scheduler, "request_generation", None))
        or callable(getattr(scheduler, "cancel_attachment", None))
        or callable(getattr(scheduler, "close", None))
    ):
        scheduler = None
    return cache, scheduler


def attach_image_preview_services(app: Any, cache: Any, scheduler: Any) -> None:
    """挂到 app.state 与 ctx（两处同一实例；测试注入以 app.state 为准）。"""
    app.state.image_preview_cache = cache
    app.state.image_preview_scheduler = scheduler
    ctx = getattr(getattr(app, "state", None), "ctx", None)
    if ctx is not None:
        try:
            ctx.image_preview_cache = cache
            ctx.image_preview_scheduler = scheduler
        except Exception:  # noqa: BLE001
            pass


def build_image_preview_services(
    app: Any,
    *,
    data_dir: str | os.PathLike[str],
    cache_max_bytes: int = cache_module.DEFAULT_IMAGE_PREVIEW_CACHE_MAX_BYTES,
    **scheduler_kwargs: Any,
) -> tuple[Any, ImagePreviewScheduler]:
    """构建并挂载 cache/scheduler（create_app 使用；也供预览路由懒初始化兜底）。"""
    cache = cache_module.ImagePreviewCache(data_dir, max_bytes=cache_max_bytes)
    scheduler = ImagePreviewScheduler(cache, **scheduler_kwargs)
    attach_image_preview_services(app, cache, scheduler)
    return cache, scheduler


def ensure_image_preview_services(app: Any) -> tuple[Any, ImagePreviewScheduler]:
    """路由/预取取服务：优先 app.state 注入；缺失时按 ctx.settings.data_dir 懒初始化一次。"""
    cache, scheduler = services_of(app)
    if cache is not None and scheduler is not None:
        return cache, scheduler
    state = getattr(app, "state", None)
    ctx = getattr(state, "ctx", None) if state is not None else None
    settings = getattr(ctx, "settings", None)
    data_dir = getattr(settings, "data_dir", None)
    if ctx is None or data_dir is None:
        raise RuntimeError("image preview services unavailable")
    attachments = getattr(ctx, "attachments", None)
    return build_image_preview_services(app, data_dir=data_dir, attachments=attachments)


def invalidate_image_preview(app: Any, attachment_id: str) -> dict:
    """生命周期边界（删除/重定位/重试/清理）：cancel 生成 + invalidate 派生缓存。

    同步、幂等、永不抛；不碰原附件/DB。返回安全计数。
    """
    result = {"cancelled_queued": 0, "cancelled_running": 0, "cache_removed": 0}
    aid = str(attachment_id or "")
    if not aid:
        return result
    try:
        cache, scheduler = services_of(app)
        if scheduler is not None and callable(getattr(scheduler, "cancel_attachment", None)):
            cancelled = scheduler.cancel_attachment(aid)
            if isinstance(cancelled, dict):
                result["cancelled_queued"] = int(cancelled.get("queued", 0) or 0)
                result["cancelled_running"] = int(cancelled.get("running", 0) or 0)
            if cache is None:
                cache = getattr(scheduler, "cache", None)
        if cache is not None:
            result["cache_removed"] = int(cache.invalidate_attachment(aid) or 0)
        if scheduler is not None and cache is not None:
            try:
                scheduler.cache = cache
            except Exception:  # noqa: BLE001
                pass
    except Exception:  # noqa: BLE001 - 清理边界绝不能让删除/重定位本身失败
        logger.warning("image preview invalidate failed", exc_info=True)
    return result


def _gateway_mode(gateway: Any) -> str:
    if gateway is None:
        return "restricted"
    try:
        getter = getattr(gateway, "mode", None)
        raw = getter() if callable(getter) else getter
        raw = getattr(raw, "value", raw)
        return str(raw or "restricted").strip().lower()
    except Exception:  # noqa: BLE001
        return "restricted"


async def prefetch_image_preview(app: Any, attachment_id: str, *, tier: int | None = None) -> str:
    """上传/登记 ready 后的低优先级预取钩子（不调用 authorize，不创建审批）。

    只有当前网关策略明确为 unrestricted（读取必然 allow 且不会产生待审批）时，才异步
    入队 tier=512 一次。restricted / read_only / 网关未接入 / 需审批 → 不读取、不预取，
    由首次覆盖请求按授权结果入队。永不抛异常给上传/登记响应。
    返回安全短状态：'prefetched' | 'skipped:<reason>'。
    """
    try:
        aid = str(attachment_id or "")
        if not aid:
            return "skipped:no_attachment"
        cache, scheduler = services_of(app)
        if cache is None or scheduler is None:
            try:
                ensure_image_preview_services(app)
                cache, scheduler = services_of(app)
            except Exception:  # noqa: BLE001
                return "skipped:no_scheduler"
        if scheduler is None or bool(getattr(scheduler, "closed", False)):
            return "skipped:no_scheduler"
        ctx = getattr(app.state, "ctx", None)
        from agent.services import attachment_access

        gateway = attachment_access.gateway_of(ctx)
        if gateway is None:
            return "skipped:no_gateway"
        mode = _gateway_mode(gateway)
        if mode != "unrestricted":
            # restricted / read_only / 未知模式：不主动预取，避免触发审批或越权读取
            return "skipped:mode_" + (mode or "unknown")
        store = getattr(ctx, "attachments", None)
        if store is None:
            return "skipped:no_store"
        att = store.get(aid, check=False)
        if att is None:
            return "skipped:missing"
        from agent.services.attachments import STATE_READY

        if str(getattr(att, "state", "") or "") != STATE_READY:
            return "skipped:not_ready"
        suffix = Path(str(getattr(att, "original_name", "") or "")).suffix.lower()
        if suffix not in PREFETCH_IMAGE_SUFFIXES:
            return "skipped:not_image"
        # 读取目标核对：与 /content 同口径（不读内容，不触发完整摘要）
        if bool(getattr(store, "is_source_ref", lambda _att: False)(att)):
            resolved = store.resolve_source(aid, hash_io=False)
            path = resolved.path
            if path is None or str(getattr(resolved, "state", "")) == "missing":
                return "skipped:source_missing"
        else:
            try:
                path, _name = store.content_target(aid)
            except Exception:  # noqa: BLE001
                return "skipped:not_readable"
        if tier is None:
            try:
                from agent.services.image_preview import IMAGE_PREVIEW_DEFAULT_TIER

                tier_value = int(IMAGE_PREVIEW_DEFAULT_TIER)
            except Exception:  # noqa: BLE001
                tier_value = 512
        else:
            tier_value = int(tier)
        # 低优先级：只有当前没有任何排队/运行任务时才预取；不挤占显式请求，不预取六档。
        with scheduler._lock:
            busy = len(scheduler._inflight)
        if busy > 0:
            return "skipped:busy"
        result = await scheduler.request_generation(
            aid,
            tier_value,
            path=path,
            media_type_hint=media_type_hint_for_name(att.original_name),
            prefetch=True,
        )
        status = str(result.get("status") or "deferred")
        return "prefetched" if status == "pending" else "skipped:" + status
    except Exception:  # noqa: BLE001 - 预取永不阻断上传/登记响应
        logger.debug("image preview prefetch failed", exc_info=True)
        return "skipped:error"
