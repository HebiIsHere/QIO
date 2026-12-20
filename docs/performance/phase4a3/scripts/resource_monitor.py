#!/usr/bin/env python3
"""QIO Phase 4A3 资源生命周期只读采样器（仅标准库 + psutil）。

定位与边界
----------
* 本脚本是独立的测量辅助工具，不属于 QIO 产品；它只调用 psutil 的只读查询，
  不连接后端、不启动/结束任何被测进程、不发送信号、不改调度优先级、不强制 GC。
* 可独立常驻（命令行），也可由 Lead 的测量脚本导入 MonitorThread 内嵌到测量进程中。
* 只读采样自身不能证明被测进程的 GPU/VRAM、页面缓存归属、浏览器内部 GC 时机；
  阈值命中的“中止”只是建议：本脚本只写 abort_file / 返回退出码，不替 Lead 结束进程。
* 输出：JSONL（每个采样一行 type=sample，状态变化时 type=event，阈值首次命中时 type=exceedance）；
  结束时输出摘要 JSON（--summary 文件 + stdout，除非 --quiet）。

口径
----
* RSS：进程驻留集（Windows working set / Linux rss）。RSS 求和不等于独占物理内存：
  DLL/共享内存/GPU 共享缓冲会在多个进程中重复计入；仅作保守上界/趋势指标。
* Private Bytes：Windows memory_info().private（psutil 7.x 在 Windows 的 memory_info 已提供；
  旧版本可能只在 memory_full_info）。Linux 为 memory_full_info().private；不可得时 null。
* USS/PSS：尽力读取 memory_full_info()；Windows 7.2.2 有 uss、无 pss；其它平台不可得则 null。
* CPU%：进程 cpu_percent 由 cpu_times(user+system) 增量 / 本进程历次成功采样的墙钟间隔计算，
  100 = 占满 1 个逻辑核（多线程进程可超过 100）。owned_cpu_percent 是同一采样间隔内
  已覆盖进程增量的合计 / 墙钟 * 100；whole_machine 口径 = owned_cpu_percent / 逻辑核数。
  system_cpu_percent 来自 psutil.cpu_percent(None)，是整机 0–100% 的间隔平均。
* io_counters 的读写字节是操作系统计数器（Windows 包含文件/设备/网络等 I/O 的统计口径，
  不等于网络流量或实际物理磁盘读写；缓存命中仍可能计入读取）。

仅用于 Phase 4A3 的静态辅助观测；验收结论必须由 Lead 在真实运行后按文档证据等级判定。
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import sys
import threading
import time
import traceback
from collections import deque
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

try:
    import psutil
except Exception as _exc:  # pragma: no cover - 运行时环境缺 psutil 时给出可读失败
    psutil = None  # type: ignore[assignment]
    _PSUTIL_IMPORT_ERROR = _exc
else:
    _PSUTIL_IMPORT_ERROR = None

SCHEMA = "qio-a3-resource-monitor/v1"
GIB = 1024 ** 3
MIB = 1024 ** 2
KIB = 1024
DEFAULT_INTERVAL_S = 0.4
MIN_INTERVAL_S = 0.25
MAX_INTERVAL_S = 0.5
DEFAULT_MAX_OWNED_RSS_BYTES = 4 * GIB
DEFAULT_MAX_OWNED_RSS_SHARE = 0.25
DEFAULT_MIN_AVAILABLE_BYTES = 6 * GIB
DEFAULT_SYSTEM_CPU_ABORT_PERCENT = 80.0
DEFAULT_CPU_SUSTAINED_SAMPLES = 5
DEFAULT_SWAP_GROWTH_BYTES = 128 * MIB
DEFAULT_LAG_RATIO = 1.5
DEFAULT_LAG_SUSTAINED_SAMPLES = 3


def _r(value: Optional[float], digits: int = 6) -> Optional[float]:
    if value is None:
        return None
    try:
        return round(float(value), digits)
    except (TypeError, ValueError):
        return None


def _gib(value: Optional[float]) -> Optional[float]:
    return None if value is None else round(float(value) / GIB, 4)


def _mib(value: Optional[float]) -> Optional[float]:
    return None if value is None else round(float(value) / MIB, 3)


def _as_dict(obj: Any) -> Dict[str, Any]:
    if obj is None:
        return {}
    if hasattr(obj, "_asdict"):
        return dict(obj._asdict())
    if isinstance(obj, dict):
        return dict(obj)
    out: Dict[str, Any] = {}
    for key in ("user", "system", "children_user", "children_system", "total", "rss", "vms", "uss", "pss", "private",
                "pagefile", "peak_wset", "wset", "peak_private", "num_page_faults", "read_bytes", "write_bytes",
                "read_count", "write_count", "read_chars", "write_chars", "other_bytes", "used", "free", "percent",
                "sin", "sout", "total"):
        try:
            if hasattr(obj, key):
                val = getattr(obj, key)
                if not callable(val):
                    out[key] = val
        except Exception:
            pass
    return out


def _parse_pids(values: Optional[Iterable[Any]]) -> List[int]:
    out: List[int] = []
    for item in values or []:
        try:
            pid = int(item)
        except (TypeError, ValueError):
            continue
        if pid > 0 and pid not in out:
            out.append(pid)
    return out


def _ensure_parent(path: Optional[str]) -> None:
    if not path:
        return
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)


class MonitorThread(threading.Thread):
    """轻量只读采样线程。

    用法（内嵌到 Lead 的测量进程）::

        mon = MonitorThread(root_pids=[backend_pid, playwright_driver_pid],
                            exclude_pids=[], out_path=jsonl_path, interval_s=0.4,
                            summary_path=summary_path)
        mon.start()
        # ... 执行 S4 流程，同时记录阶段标签 ...
        mon.request_stop("s4_done")
        mon.join(timeout=10)
        summary = mon.summary

    measurement_pid 缺省为当前进程（内嵌时）；该进程及其子进程不会被当作软件计入 owned，
    它单独出现在摘要的 measurement_python（峰值/末值 RSS、Private、USS、CPU）。独立运行时
    main() 传入 embedded=False，只有显式 --measurement-pid 才记录测量 Python；监控进程自身
    始终单独列在 monitor_process，永不进入 owned。
    """

    def __init__(
        self,
        *,
        root_pids: Iterable[int] = (),
        pids: Iterable[int] = (),
        exclude_pids: Iterable[int] = (),
        measurement_pid: Optional[int] = None,
        embedded: bool = True,
        interval_s: float = DEFAULT_INTERVAL_S,
        out_path: Optional[str] = None,
        summary_path: Optional[str] = None,
        stop_file: Optional[str] = None,
        abort_file: Optional[str] = None,
        duration_s: Optional[float] = None,
        thresholds: Optional[Dict[str, Any]] = None,
        exit_on_exceedance: bool = False,
        on_exceedance: Optional[Callable[[Dict[str, Any]], None]] = None,
        on_sample: Optional[Callable[[Dict[str, Any]], None]] = None,
        prepare_on_construct: bool = True,
        thread_name: str = "qio-a3-resource-monitor",
        daemon: bool = True,
    ) -> None:
        super().__init__(name=thread_name, daemon=daemon)
        if psutil is None:
            raise RuntimeError("缺少 psutil：" + str(_PSUTIL_IMPORT_ERROR))
        if not (MIN_INTERVAL_S <= float(interval_s) <= MAX_INTERVAL_S):
            raise ValueError("interval_s 必须在 %.2f–%.2f 秒之间" % (MIN_INTERVAL_S, MAX_INTERVAL_S))
        if duration_s is not None and float(duration_s) <= 0:
            raise ValueError("duration_s 必须大于 0")

        self.root_pids = _parse_pids(root_pids)
        self.pids = _parse_pids(pids)
        if not self.root_pids and not self.pids:
            raise ValueError("至少需要一个 root_pid 或 pid")
        self.interval_s = float(interval_s)
        self.out_path = os.fspath(out_path) if out_path else None
        self.summary_path = os.fspath(summary_path) if summary_path else None
        self.stop_file = os.fspath(stop_file) if stop_file else None
        self.abort_file = os.fspath(abort_file) if abort_file else None
        self.duration_s = float(duration_s) if duration_s is not None else None
        self.exit_on_exceedance = bool(exit_on_exceedance)
        self.on_exceedance = on_exceedance
        self.on_sample = on_sample
        # A long round's automatic halt must be enforceable by the executor; it
        # must not stop sampling immediately on the first advisory. Explicit
        # exit_on_exceedance is advisory-only CLI behavior and not used here.

        if measurement_pid is None and embedded:
            measurement_pid = os.getpid()
        self.measurement_pid: Optional[int] = int(measurement_pid) if measurement_pid else None
        self.monitor_pid = os.getpid()

        excluded = set(_parse_pids(exclude_pids))
        excluded.add(self.monitor_pid)
        if self.measurement_pid:
            excluded.add(self.measurement_pid)
        self.exclude_pids = sorted(excluded)

        t = thresholds or {}
        self.thresholds: Dict[str, Any] = {
            "max_owned_rss_bytes": int(t.get("max_owned_rss_bytes", DEFAULT_MAX_OWNED_RSS_BYTES)),
            "max_owned_rss_share_of_physical": float(t.get("max_owned_rss_share_of_physical", DEFAULT_MAX_OWNED_RSS_SHARE)),
            "min_available_bytes": int(t.get("min_available_bytes", DEFAULT_MIN_AVAILABLE_BYTES)),
            "system_cpu_abort_percent": float(t.get("system_cpu_abort_percent", DEFAULT_SYSTEM_CPU_ABORT_PERCENT)),
            "cpu_sustained_samples": max(1, int(t.get("cpu_sustained_samples", DEFAULT_CPU_SUSTAINED_SAMPLES))),
            "max_swap_growth_bytes": int(t.get("max_swap_growth_bytes", DEFAULT_SWAP_GROWTH_BYTES)),
            "lag_ratio": float(t.get("lag_ratio", DEFAULT_LAG_RATIO)),
            "lag_sustained_samples": max(1, int(t.get("lag_sustained_samples", DEFAULT_LAG_SUSTAINED_SAMPLES))),
        }
        if self.thresholds["max_owned_rss_bytes"] <= 0 or self.thresholds["min_available_bytes"] <= 0:
            raise ValueError("阈值字节数必须为正")

        self._stop_event = threading.Event()
        self._stop_after_current = False
        self._stop_reason: Optional[str] = None
        self._summary: Optional[Dict[str, Any]] = None
        self._error: Optional[str] = None
        self._out_handle: Optional[Any] = None
        self._lock = threading.Lock()
        self._agg: Dict[str, Any] = {}
        self._prev_sample_mono: Optional[float] = None
        self._system_cpu_primed = False
        self._warmup_seconds: Optional[float] = None
        self._prepared = False
        self._warmup_lock = threading.Lock()
        # 默认在构造时同步预热 psutil（Windows 首调可达数秒）；这样 Thread.start() 后的计时基线不会
        # 把冷启动开销算入监测时长/迟到。需要自定义线程启动者（如延迟 start）可传 False 并自行先调用 prepare()。
        if prepare_on_construct:
            self.prepare()

    # ------------------------------------------------------------------ 公共 API
    def prepare(self) -> float:
        """同步预热 psutil 冷启动（WMI/注册表/进程枚举首调）。幂等，只做只读调用；不会启动采样。"""
        with self._warmup_lock:
            if self._prepared:
                return float(self._warmup_seconds or 0.0)
            t0 = time.monotonic()
            self._warm_up()
            self._warmup_seconds = time.monotonic() - t0
            self._prepared = True
            return self._warmup_seconds

    @property
    def summary(self) -> Optional[Dict[str, Any]]:
        """采样结束（线程 finally 完成）后返回摘要；运行中为 None。"""
        return self._summary

    def get_summary(self, timeout: Optional[float] = None) -> Optional[Dict[str, Any]]:
        """等待结束并返回摘要（内嵌调用方便）。"""
        if self.is_alive():
            self.join(timeout)
        return self._summary

    def request_stop(self, reason: str = "stop_requested") -> None:
        """请求停止；不会中断已经进行中的一次采样，不强制结束任何被测进程。"""
        if self._stop_reason is None:
            self._stop_reason = str(reason)
        self._stop_event.set()

    def request_stop_after_sample(self, reason: str = "abort_requested") -> None:
        """For a guard-aborted round: stop at the next sample boundary, not mid-write."""
        if self._stop_reason is None:
            self._stop_reason = str(reason)
        self._stop_after_current = True

    def interrupt_for_guard(self, guard: Any, timeout_s: float = 2.0) -> Dict[str, Any]:
        """Observe the next scheduled callback before ending; never invent a halt."""
        import time as _time
        deadline = _time.monotonic() + timeout_s
        while _time.monotonic() < deadline and not guard.aborted and self.is_alive():
            self._stop_event.wait(0.02)
        # A latched halt was delivered by the guard on an already-written sample.
        # An external stop request remains the explicit round teardown path.
        return guard.report()

    def force_stop_alias(self, reason: str = "stop_requested") -> None:
        self.request_stop(reason)

    # ------------------------------------------------------------------ 初始化
    def _init_state(self) -> None:
        self._started_mono = time.monotonic()
        self._started_wall = time.time()
        self._prev_sample_mono = None
        self._proc_states: Dict[int, Dict[str, Any]] = {}
        self._proc_objs: Dict[int, Tuple[float, Any]] = {}
        self._owned_identity: Dict[int, Tuple[float, int]] = {}
        self._proc_meta_ppid: Dict[int, Optional[int]] = {}
        self._root_identity: Dict[int, Optional[float]] = {}
        self._explicit_identity: Dict[int, Optional[float]] = {}
        self._process_summaries: List[Dict[str, Any]] = []
        self._process_summary_index: Dict[int, int] = {}
        self._exceedances: List[Dict[str, Any]] = []
        self._threshold_state: Dict[str, Any] = {
            "active": {},
            "cpu_streak": 0,
            "cpu_episode": False,
            "cpu_max_streak": 0,
            "lag_streak": 0,
            "lag_episode": False,
            "lag_max_streak": 0,
            "swap_episode": False,
            "swap_first_used": None,
            "swap_first_io": None,
            "swap_growth_peak": None,
        }
        self._agg = {
            "started_at": self._started_wall,
            "sample_count": 0,
            "events": [],
            "exceedances": self._exceedances,
            "flag_sample_counts": {},
            "exceedance_counts": {},
            "gap_min": None, "gap_max": None, "gap_sum": 0.0, "gap_count": 0,
            "late_max_s": None,
            "system_cpu_peak": None, "system_cpu_sum": 0.0, "system_cpu_valid": 0,
            "system_cpu_max_above_streak": 0, "system_cpu_samples_above_threshold": 0,
            "vm_total_bytes": None, "vm_total_first_bytes": None,
            "vm_available_first": None, "vm_available_last": None,
            "vm_available_min": None, "vm_available_min_seq": None, "vm_percent_peak": None,
            "swap_total_bytes": None, "swap_used_first": None, "swap_used_peak": None,
            "swap_percent_peak": None, "swap_growth_peak": None, "swap_io_peak": None,
            "swap_sin_first": None, "swap_sout_first": None,
            "swap_sin_last": None, "swap_sout_last": None,
            "owned_rss_peak": None, "owned_rss_peak_seq": None, "owned_rss_peak_breakdown": None,
            "owned_private_peak": None, "owned_private_peak_seq": None,
            "owned_uss_peak": None, "owned_uss_peak_seq": None,
            "owned_pagefile_peak": None,
            "owned_cpu_peak": None, "owned_cpu_sum": 0.0, "owned_cpu_valid": 0,
            "owned_cpu_whole_peak": None, "owned_cpu_whole_sum": 0.0,
            "owned_cpu_time_delta_total_s": 0.0, "owned_cpu_user_delta_total_s": 0.0, "owned_cpu_system_delta_total_s": 0.0,
            "owned_io_read_delta_total_bytes": 0, "owned_io_write_delta_total_bytes": 0,
            "owned_process_count_peak": 0,
            "unreadable_process_observations": 0, "query_errors_total": 0,
            "observers": {
                "monitor_process": self._new_observer("monitor_process", self.monitor_pid),
            },
            "measurement_python": None,
        }
        if self.measurement_pid is not None:
            if self.measurement_pid == self.monitor_pid:
                self._agg["measurement_python"] = self._agg["observers"]["monitor_process"]
            else:
                self._agg["observers"]["measurement_python"] = self._new_observer("measurement_python", self.measurement_pid)
                self._agg["measurement_python"] = self._agg["observers"]["measurement_python"]
        self._measurement_obj: Optional[Tuple[Optional[float], Any]] = None
        try:
            mp = psutil.Process(self.measurement_pid) if self.measurement_pid and self.measurement_pid != self.monitor_pid else None
            if mp is not None:
                self._measurement_obj = (mp.create_time(), mp)
        except Exception:
            self._measurement_obj = None

    @staticmethod
    def _new_observer(role: str, pid: int) -> Dict[str, Any]:
        return {
            "role": role, "pid": pid, "available": False, "samples": 0,
            "rss_bytes_start": None, "rss_bytes_last": None, "rss_bytes_peak": None, "rss_peak_at_seq": None,
            "private_bytes_peak": None, "uss_bytes_peak": None,
            "cpu_user_delta_s": 0.0, "cpu_system_delta_s": 0.0, "cpu_total_delta_s": 0.0,
            "cpu_percent_peak": None, "cpu_percent_sum": 0.0, "cpu_percent_valid": 0,
            "last_seq": None, "_prev_mono": None, "_prev_total": None, "_prev_user": None, "_prev_system": None,
        }

    # ------------------------------------------------------------------ 主循环
    def run(self) -> None:  # noqa: C901 - 单线程采样主循环，分步注释
        out = None
        try:
            # 预热：psutil 在 Windows 上首次 swap_memory / process_iter / cpu_percent 可能初始化 WMI/注册表而耗时数秒
            # （本机实测首调约 5s，稳态约 0.05s）。预热发生在计时基线之前，且不计入监测时长/迟到统计。
            warmup_s = self.prepare()
            self._warmup_seconds = warmup_s
            self._init_state()
            self._agg["warmup_s"] = _r(warmup_s, 3)
            if self.out_path:
                _ensure_parent(self.out_path)
                out = open(self.out_path, "w", encoding="utf-8", newline="\n")
                self._out_handle = out
            self._started_mono = time.monotonic()
            self._started_wall = time.time()
            self._agg["started_at"] = self._started_wall
            try:
                self._self_proc = psutil.Process(self.monitor_pid)
                self._self_identity = self._self_proc.create_time()
            except Exception:
                self._self_proc = None
                self._self_identity = None
            seq = 0
            while not self._stop_event.is_set():
                target = self._started_mono + (seq + 1) * self.interval_s
                if not self._wait_until(target):
                    break
                seq += 1
                now_mono = time.monotonic()
                late_by = max(0.0, now_mono - target)
                self._sample(seq, now_mono, target, late_by)
                if self._stop_after_current and self._stop_reason is None:
                    self._stop_reason = "guard_abort"
                    self._stop_event.set()
                    break
                if self._stop_reason is None and self.duration_s is not None and (time.monotonic() - self._started_mono) >= self.duration_s:
                    self._stop_reason = "duration"
                    self._stop_event.set()
        except BaseException as exc:  # 采样线程的异常必须留下摘要与原因，不能静默消失
            self._error = type(exc).__name__ + ": " + str(exc) + "\n" + traceback.format_exc(limit=6)
            if self._stop_reason is None:
                self._stop_reason = "error"
            self._stop_event.set()
        finally:
            if self._stop_reason is None:
                self._stop_reason = "stop_requested"
            try:
                self._summary = self._build_summary()
            except Exception as exc:
                self._error = (self._error or "") + "\nsummary_build_error: " + repr(exc)
                self._summary = {
                    "schema": SCHEMA, "type": "summary", "status": "error", "error": self._error,
                    "sample_count": self._agg.get("sample_count", 0) if isinstance(self._agg, dict) else 0,
                }
            summary = self._summary
            if summary is not None:
                summary["error"] = self._error
            if self.summary_path:
                try:
                    _ensure_parent(self.summary_path)
                    with open(self.summary_path, "w", encoding="utf-8", newline="\n") as fh:
                        json.dump(summary, fh, ensure_ascii=False, indent=2)
                        fh.write("\n")
                except Exception as exc:
                    self._error = (self._error or "") + "\nsummary_write_error: " + repr(exc)
                    if self._summary is not None:
                        self._summary["error"] = self._error
                        self._summary["summary_write_failed"] = True
            if out is not None:
                try:
                    if self._summary is not None:
                        out.write(json.dumps({"type": "summary", "schema": SCHEMA, **self._summary}, ensure_ascii=False, separators=(",", ":")) + "\n")
                    out.flush()
                except Exception:
                    pass
                try:
                    out.close()
                except Exception:
                    pass
            self._out_handle = None

    def _warm_up(self) -> None:
        """只在计时开始前调用：把 WMI/注册表/DC 冷启动开销从采样统计中移除。失败时静默，不影响主循环。"""
        try:
            psutil.cpu_percent(interval=None)
        except Exception:
            pass
        for fn in (psutil.virtual_memory, psutil.swap_memory):
            for _ in range(2):
                try:
                    fn()
                except Exception:
                    pass
        try:
            psutil.Process(self.monitor_pid).cpu_percent(interval=None)
        except Exception:
            pass
        for _ in range(2):
            try:
                for proc in psutil.process_iter(["pid", "ppid", "name", "create_time"], ad_value=None):
                    try:
                        _ = proc.info.get("pid")
                    except Exception:
                        pass
            except Exception:
                pass
        # 让 cpu_percent / cpu_times 有非零基线窗口，避免首帧之后的进程 CPU% 明显失真。
        time.sleep(0.06)
        try:
            psutil.cpu_percent(interval=None)
        except Exception:
            pass

    def _wait_until(self, target: float) -> bool:
        """等待到目标时刻；stop_file/stop_event 可在 0.1s 内打断。"""
        while True:
            if self._stop_event.is_set():
                return False
            if self.stop_file:
                try:
                    if os.path.exists(self.stop_file):
                        if self._stop_reason is None:
                            self._stop_reason = "stop_file"
                        self._stop_event.set()
                        return False
                except OSError:
                    pass
            remaining = target - time.monotonic()
            if remaining <= 0:
                return True
            self._stop_event.wait(min(remaining, 0.1))

    # ------------------------------------------------------------------ 单次采样
    def _sample(self, seq: int, now_mono: float, scheduled_mono: float, late_by: float) -> None:
        wall_now = time.time()
        elapsed = now_mono - self._started_mono
        dt = None if self._prev_sample_mono is None else (now_mono - self._prev_sample_mono)
        self._prev_sample_mono = now_mono

        sys_rec = self._read_system()
        table = self._snapshot_table()
        owned_ids, meta = self._discover_owned(table)

        # --- 进程树身份变化 -> start / exit 事件 ---
        new_identity: Dict[int, Tuple[float, int]] = {}
        for pid in sorted(owned_ids):
            row = meta.get(pid)
            if row is None:
                continue
            ct = row[2]
            prev = self._owned_identity.get(pid)
            if ct is None:
                ct = prev[0] if prev is not None else -1.0
            # 身份 = (create_time, ppid)：Windows 快速复用同一 PID 时 create_time 可能相同，ppid 仍可区分。
            new_identity[pid] = (float(ct), int(row[0]) if row[0] is not None else -1)
        for pid, row in meta.items():
            self._proc_meta_ppid[pid] = row[0]
        events_this_sample: List[Dict[str, Any]] = []
        initial = seq == 1 and not self._owned_identity
        for pid in sorted(new_identity):
            ct, _pp = new_identity[pid]
            prev_id = self._owned_identity.get(pid)
            if prev_id is None or abs(prev_id[0] - ct) > 0.01 or prev_id[1] != _pp:
                _ppid, name, _ = meta.get(pid, (None, None, None))  # type: ignore[misc]
                ev = self._event("start", seq, wall_now, elapsed, pid, _ppid, name, ct, initial=initial)
                events_this_sample.append(ev)
                self._start_process_summary(pid, _ppid, name, ct, seq, initial=initial)
        for pid in sorted(self._owned_identity):
            prev_id = self._owned_identity[pid]
            if pid not in new_identity or abs(new_identity[pid][0] - prev_id[0]) > 0.01 or new_identity[pid][1] != prev_id[1]:
                row = meta.get(pid)
                _ppid = row[0] if row else self._proc_meta_ppid.get(pid)
                name = row[1] if row else self._current_process_summary(pid).get("name") if self._current_process_summary(pid) else None
                state = self._proc_states.pop(pid, None) or {}
                ps = self._current_process_summary(pid)
                ev = self._event("exit", seq, wall_now, elapsed, pid, _ppid, name, prev_id[0], initial=False)
                if state:
                    ev["last_rss_bytes"] = state.get("last_rss_bytes")
                    ev["last_private_bytes"] = state.get("last_private_bytes")
                if ps is not None:
                    ps["exited"] = True
                    ps["exit_seq"] = seq
                    ps["last_rss_bytes"] = state.get("last_rss_bytes")
                    ps["last_private_bytes"] = state.get("last_private_bytes")
                    if state.get("last_threads") is not None:
                        ps["last_num_threads"] = state.get("last_threads")
                    if state.get("last_handles") is not None:
                        ps["last_num_handles"] = state.get("last_handles")
                events_this_sample.append(ev)
                self._proc_objs.pop(pid, None)
        self._owned_identity = new_identity

        # --- 逐进程读取 ---
        process_records: List[Dict[str, Any]] = []
        agg_cpu_deltas: List[float] = []
        unreadable: List[int] = []
        for pid in sorted(new_identity):
            ct = new_identity[pid][0]
            state = self._proc_states.get(pid)
            if state is None or abs(state["create_time"] - ct) > 0.01:
                state = self._new_proc_state(pid, ct, new_identity[pid])
                state["ppid"] = meta.get(pid, (None, None, None))[0]
                self._proc_states[pid] = state
            elif meta.get(pid) is not None:
                state["ppid"] = meta[pid][0]
            try:
                rec, agg_delta = self._read_owned_process(pid, meta.get(pid, (None, None, None)), state, seq, now_mono)
            except psutil.NoSuchProcess:
                unreadable.append(pid)
                self._agg["unreadable_process_observations"] += 1
                continue
            except Exception as exc:
                unreadable.append(pid)
                self._agg["unreadable_process_observations"] += 1
                self._agg["query_errors_total"] += 1
                if len(self._agg.setdefault("query_error_examples", [])) < 8:
                    self._agg["query_error_examples"].append({"seq": seq, "pid": pid, "error": type(exc).__name__ + ": " + str(exc)})
                continue
            if rec is None:
                unreadable.append(pid)
                self._agg["unreadable_process_observations"] += 1
                continue
            process_records.append(rec)
            self._update_process_summary(pid, rec, seq)
            if agg_delta is not None:
                agg_cpu_deltas.append(agg_delta)

        # --- 系统与聚合 ---
        logical_cpus = psutil.cpu_count() or 1
        rss_sum = sum(int(r.get("rss_bytes") or 0) for r in process_records)
        private_values = [int(r["private_bytes"]) for r in process_records if r.get("private_bytes") is not None]
        uss_values = [int(r["uss_bytes"]) for r in process_records if r.get("uss_bytes") is not None]
        pagefile_values = [int(r["pagefile_bytes"]) for r in process_records if r.get("pagefile_bytes") is not None]
        private_sum = sum(private_values) if private_values else None
        uss_sum = sum(uss_values) if uss_values else None
        pagefile_sum = sum(pagefile_values) if pagefile_values else None
        if dt is not None and dt > 0 and agg_cpu_deltas:
            owned_cpu = sum(agg_cpu_deltas) / dt * 100.0
        else:
            owned_cpu = None
        owned_cpu_whole = (owned_cpu / logical_cpus) if owned_cpu is not None else None
        vm_total = sys_rec.get("vm_total_bytes")
        rss_share = (rss_sum / vm_total) if vm_total else None

        # --- 观测进程自身（监控 Python / 测量 Python）---
        self_rec = self._sample_observer(self._self_proc, self._self_identity, self._agg["observers"]["monitor_process"], seq, now_mono)
        self_obs = {"pid": self.monitor_pid, "available": self_rec is not None, "rss_bytes": self_rec.get("rss_bytes") if self_rec else None}
        if self.measurement_pid is None:
            measurement_obs: Dict[str, Any] = {"pid": None, "available": False, "rss_bytes": None}
        elif self.measurement_pid == self.monitor_pid:
            measurement_obs = {"pid": self.measurement_pid, "available": self_rec is not None, "rss_bytes": self_rec.get("rss_bytes") if self_rec else None}
        else:
            obj = self._measurement_obj[1] if self._measurement_obj else None
            m_rec = self._sample_observer(obj, self._measurement_obj[0] if self._measurement_obj else None,
                                          self._agg["observers"]["measurement_python"], seq, now_mono)
            measurement_obs = {"pid": self.measurement_pid, "available": m_rec is not None, "rss_bytes": m_rec.get("rss_bytes") if m_rec else None}

        sample: Dict[str, Any] = {
            "type": "sample", "schema": SCHEMA, "seq": seq,
            "ts": _r(wall_now, 3), "monotonic": _r(now_mono, 3), "elapsed_s": _r(elapsed, 3),
            "interval_s": self.interval_s, "scheduled_monotonic": _r(scheduled_mono, 3),
            "late_by_ms": _r(late_by * 1000.0, 3),
            "gap_from_prev_s": _r(dt, 4) if dt is not None else None,
            "system": sys_rec,
            "owned": {
                "process_count": len(process_records),
                "unreadable_pids": unreadable,
                "rss_sum_bytes": rss_sum,
                "rss_sum_share_of_physical": _r(rss_share, 6),
                "private_sum_bytes": private_sum,
                "private_values_count": len(private_values),
                "uss_sum_bytes": uss_sum, "uss_values_count": len(uss_values),
                "pss_available": any(r.get("pss_bytes") is not None for r in process_records),
                "pagefile_sum_bytes": pagefile_sum,
                "cpu_percent": _r(owned_cpu, 3),
                "cpu_percent_whole_machine": _r(owned_cpu_whole, 3),
                "cpu_covered_processes": len(agg_cpu_deltas),
                "cpu_percent_basis": "sum(user+system delta)/wall*100; 100=one logical CPU",
            },
            "processes": process_records,
            "observers": {"monitor_process": self_obs, "measurement_python": measurement_obs},
            "flags": [],
        }

        self._update_aggregates(sample, sys_rec, process_records, rss_sum, private_sum, uss_sum, pagefile_sum,
                                owned_cpu, owned_cpu_whole, dt, logical_cpus, late_by)
        new_exceedances = self._evaluate_thresholds(sample, seq, elapsed, wall_now)
        self._agg["sample_count"] = seq

        # --- 输出：事件 -> 超额 -> 样本 ---
        for ev in events_this_sample:
            self._write_jsonl(ev)
        for ex in new_exceedances:
            self._write_jsonl(ex)
            try:
                if self.on_exceedance is not None:
                    self.on_exceedance(dict(ex))
            except Exception:
                pass
        self._write_jsonl(sample)
        if new_exceedances:
            self._write_abort_file(seq, elapsed, wall_now, new_exceedances)
        # Executors consume every raw sample via ResourceGuard.observe; a stale
        # heuristic advisory alone does not stop an active round. The callback
        # runs outside the sampler's output path and after the sample is flushed.
        if self.on_sample is not None:
            try:
                self.on_sample(sample)
            except Exception as exc:
                self._agg.setdefault("sample_callback_errors", []).append(type(exc).__name__ + ": " + str(exc))
        if new_exceedances or (self.exit_on_exceedance and sample.get("flags")):
            if self.exit_on_exceedance and not self._stop_event.is_set():
                if self._stop_reason is None:
                    self._stop_reason = "exceedance"
                self._stop_event.set()

    def _write_jsonl(self, record: Dict[str, Any]) -> None:
        if self._out_handle is None:
            return
        self._out_handle.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
        self._out_handle.flush()

    def _write_abort_file(self, seq: int, elapsed: float, wall_now: float, exceedances: List[Dict[str, Any]]) -> None:
        if not self.abort_file:
            return
        try:
            _ensure_parent(self.abort_file)
            payload = {
                "schema": SCHEMA + "/abort", "generated_at": wall_now, "seq": seq, "elapsed_s": _r(elapsed, 3),
                "recommend_halt": True, "exceedances": [dict(e) for e in exceedances],
                "note": "仅建议 Lead 中止并复核；采样器不会结束任何被测进程。",
            }
            with open(self.abort_file, "w", encoding="utf-8", newline="\n") as fh:
                json.dump(payload, fh, ensure_ascii=False, indent=2)
                fh.write("\n")
        except Exception as exc:
            if len(self._agg.setdefault("abort_file_errors", [])) < 4:
                self._agg["abort_file_errors"].append(type(exc).__name__ + ": " + str(exc))

    # ------------------------------------------------------------------ 系统 / 表 / 发现
    def _read_system(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        cpu_p = None
        try:
            cpu_p = _r(psutil.cpu_percent(interval=None), 3)
        except Exception:
            cpu_p = None
        out["cpu_percent"] = cpu_p
        out["logical_cpus"] = psutil.cpu_count() or 1
        try:
            vm = _as_dict(psutil.virtual_memory())
            out["vm_total_bytes"] = vm.get("total")
            out["vm_available_bytes"] = vm.get("available")
            out["vm_percent"] = _r(vm.get("percent"), 3)
            out["vm_free_bytes"] = vm.get("free")
            out["vm_used_bytes"] = vm.get("used")
        except Exception as exc:
            out["vm_error"] = type(exc).__name__ + ": " + str(exc)
        try:
            sw = _as_dict(psutil.swap_memory())
            out["swap_total_bytes"] = sw.get("total")
            out["swap_used_bytes"] = sw.get("used")
            out["swap_free_bytes"] = sw.get("free")
            out["swap_percent"] = _r(sw.get("percent"), 3)
            out["swap_sin_bytes"] = sw.get("sin")
            out["swap_sout_bytes"] = sw.get("sout")
            out["swap_semantics"] = "psutil.swap_memory(); Windows 上 total/used 实为页面文件提交容量，sin/sout 不反映硬缺页"
        except Exception as exc:
            out["swap_error"] = type(exc).__name__ + ": " + str(exc)
        out["sysmem"] = {"total_bytes": out.get("vm_total_bytes"), "available_bytes": out.get("vm_available_bytes"), "percent": out.get("vm_percent")}
        return out

    def _snapshot_table(self) -> Dict[int, Tuple[Optional[int], Optional[str], Optional[float]]]:
        """扫描系统进程表；每行 (ppid, name, create_time)。稳态应 <100ms（本机 380+ 进程约 50ms）。
        不逐个读取可执行路径/命令行/连接，避免无关高开销查询与隐私读取。"""
        table: Dict[int, Tuple[Optional[int], Optional[str], Optional[float]]] = {}
        try:
            it = psutil.process_iter(["pid", "ppid", "name", "create_time"], ad_value=None)
            for proc in it:
                try:
                    info = proc.info
                    pid = info.get("pid")
                    if pid is None:
                        continue
                    ppid = info.get("ppid")
                    if not isinstance(ppid, int):
                        ppid = None
                    ct = info.get("create_time")
                    try:
                        ct = float(ct) if ct is not None else None
                    except (TypeError, ValueError):
                        ct = None
                    table[int(pid)] = (ppid, info.get("name"), ct)
                except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                    continue
        except Exception as exc:
            self._agg["query_errors_total"] += 1
            if len(self._agg.setdefault("query_error_examples", [])) < 8:
                self._agg["query_error_examples"].append({"pid": None, "error": "process_iter: " + type(exc).__name__ + ": " + str(exc)})
        return table

    def _discover_owned(self, table: Dict[int, Tuple[Optional[int], Optional[str], Optional[float]]]) -> Tuple[set, Dict[int, Tuple[Optional[int], Optional[str], Optional[float]]]]:
        children: Dict[int, List[int]] = {}
        for pid, row in table.items():
            ppid = row[0]
            if isinstance(ppid, int):
                children.setdefault(ppid, []).append(pid)
        seeds: List[int] = []
        for root in self.root_pids:
            row = table.get(root)
            if row is not None:
                ct = row[2]
                known = self._root_identity.get(root)
                if known is not None and ct is not None and abs(ct - known) > 0.01:
                    continue  # PID 被系统复用：不把新进程及它的子树当旧根的后代
                if root not in self._root_identity or (self._root_identity.get(root) is None and ct is not None):
                    self._root_identity[root] = ct
                seeds.append(root)
            else:
                # 根已退出：仍按 ppid 指向根 pid 的孤儿节点继续收集树（退出阶段仍能看到未退净的子进程）
                seeds.extend(children.get(root, []))
        for pid in self.pids:
            row = table.get(pid)
            if row is None:
                continue
            ct = row[2]
            known = self._explicit_identity.get(pid)
            if known is not None and ct is not None and abs(ct - known) > 0.01:
                continue
            if pid not in self._explicit_identity or (known is None and ct is not None):
                self._explicit_identity[pid] = ct
            seeds.append(pid)

        visited = set()
        stack = list(seeds)
        while stack:
            pid = stack.pop()
            if pid in visited:
                continue
            row = table.get(pid)
            if row is None:
                continue
            visited.add(pid)
            stack.extend(children.get(pid, []))
        excluded = set(self.exclude_pids)
        visited -= excluded
        return visited, table

    def _event(self, kind: str, seq: int, wall_now: float, elapsed: float, pid: int, ppid: Optional[int], name: Optional[str], ct: float, *, initial: bool) -> Dict[str, Any]:
        ev = {
            "type": "event", "schema": SCHEMA, "event": kind, "seq": seq,
            "ts": _r(wall_now, 3), "elapsed_s": _r(elapsed, 3),
            "pid": pid, "ppid": ppid, "name": name, "create_time": ct, "initial": bool(initial),
            "role_in_ownership": "root" if pid in self.root_pids else ("explicit" if pid in self.pids else "descendant"),
        }
        self._agg["events"].append(ev)
        return ev

    # ------------------------------------------------------------------ 逐进程读数
    @staticmethod
    def _new_proc_state(pid: int, ct: float, ppid: Optional[float] = None) -> Dict[str, Any]:
        return {
            "pid": pid, "create_time": float(ct), "last_seq": None, "last_mono": None,
            "last_cpu_total": None, "last_cpu_user": None, "last_cpu_system": None,
            "last_io_read": None, "last_io_write": None, "last_io_read_count": None, "last_io_write_count": None,
            "last_rss_bytes": None, "last_private_bytes": None, "last_uss_bytes": None,
            "last_threads": None, "last_handles": None, "last_page_faults": None, "last_pagefile_bytes": None,
        }

    @staticmethod
    def _try_fields(obj: Any) -> Dict[str, Any]:
        try:
            return _as_dict(obj)
        except Exception:
            return {}

    def _get_proc_obj(self, pid: int, ct: float) -> Any:
        cached = self._proc_objs.get(pid)
        if cached is not None and abs(cached[0] - ct) <= 0.01:
            return cached[1]
        proc = psutil.Process(pid)
        self._proc_objs[pid] = (ct, proc)
        return proc

    def _read_owned_process(self, pid: int, meta: Tuple[Optional[int], Optional[str], Optional[float]], state: Dict[str, Any], seq: int, now_mono: float) -> Tuple[Optional[Dict[str, Any]], Optional[float]]:
        proc = self._get_proc_obj(pid, state["create_time"])
        try:
            ct_now = proc.create_time()
            if abs(ct_now - state["create_time"]) > 0.01:
                return None, None
        except psutil.NoSuchProcess:
            raise
        except Exception:
            pass

        mem: Optional[Dict[str, Any]] = None
        try:
            mem = _as_dict(proc.memory_full_info())
        except psutil.NoSuchProcess:
            raise
        except Exception:
            try:
                mem = _as_dict(proc.memory_info())
            except psutil.NoSuchProcess:
                raise
            except Exception:
                mem = None

        try:
            cpu_times = proc.cpu_times()
        except psutil.NoSuchProcess:
            raise
        cpu_user = float(getattr(cpu_times, "user", 0.0) or 0.0)
        cpu_system = float(getattr(cpu_times, "system", 0.0) or 0.0)
        cpu_total = getattr(cpu_times, "total", None)
        if cpu_total is None:
            cpu_total = cpu_user + cpu_system
        cpu_total = float(cpu_total)

        io_data: Optional[Dict[str, Any]] = None
        try:
            io_data = _as_dict(proc.io_counters())
        except psutil.NoSuchProcess:
            raise
        except Exception:
            io_data = None

        def _num_attr(name: str) -> Optional[int]:
            try:
                fn = getattr(proc, name, None)
                if fn is None:
                    return None
                val = fn()
                return int(val) if val is not None else None
            except psutil.NoSuchProcess:
                raise
            except Exception:
                return None

        num_threads = _num_attr("num_threads")
        num_handles = _num_attr("num_handles")
        try:
            status_name = proc.status()
        except Exception:
            status_name = None

        prev_seq = state["last_seq"]
        prev_mono = state["last_mono"]
        valid_prev = prev_seq is not None and prev_mono is not None
        wall_own = (now_mono - prev_mono) if valid_prev else None
        d_total = d_user = d_system = None
        if valid_prev and state["last_cpu_total"] is not None:
            raw_total = cpu_total - state["last_cpu_total"]
            raw_user = cpu_user - (state["last_cpu_user"] or 0.0)
            raw_system = cpu_system - (state["last_cpu_system"] or 0.0)
            if raw_total >= -1e-6 and raw_user >= -1e-6 and raw_system >= -1e-6 and wall_own and wall_own > 0:
                d_total = max(0.0, raw_total)
                d_user = max(0.0, raw_user)
                d_system = max(0.0, raw_system)
        cpu_percent = (d_total / wall_own * 100.0) if d_total is not None and wall_own and wall_own > 0 else None
        agg_delta = d_total if (d_total is not None and prev_seq == seq - 1) else None

        d_read = d_write = None
        d_read_count = d_write_count = None
        io_read_bytes = io_write_bytes = io_read_count = io_write_count = None
        if io_data is not None:
            io_read_bytes = io_data.get("read_bytes")
            io_write_bytes = io_data.get("write_bytes")
            io_read_count = io_data.get("read_count")
            io_write_count = io_data.get("write_count")
            if valid_prev and state["last_io_read"] is not None and state["last_io_write"] is not None:
                rr = (io_read_bytes if io_read_bytes is not None else 0) - state["last_io_read"]
                ww = (io_write_bytes if io_write_bytes is not None else 0) - state["last_io_write"]
                if rr >= 0 and ww >= 0:
                    d_read, d_write = int(rr), int(ww)
                if io_read_count is not None and io_write_count is not None and state["last_io_read_count"] is not None and state["last_io_write_count"] is not None:
                    rc = io_read_count - state["last_io_read_count"]
                    wc = io_write_count - state["last_io_write_count"]
                    if rc >= 0 and wc >= 0:
                        d_read_count, d_write_count = int(rc), int(wc)

        rss = mem.get("rss") if mem else None
        private_bytes = mem.get("private") if mem else None
        uss = mem.get("uss") if mem else None
        pss = mem.get("pss") if mem else None
        pagefile = mem.get("pagefile") if mem else None
        num_page_faults = mem.get("num_page_faults") if mem else None

        rec: Dict[str, Any] = {
            "pid": pid, "ppid": meta[0], "name": meta[1], "create_time": state["create_time"],
            "status": status_name,
            "rss_bytes": int(rss) if rss is not None else None,
            "vms_bytes": int(mem.get("vms")) if mem and mem.get("vms") is not None else None,
            "private_bytes": int(private_bytes) if private_bytes is not None else None,
            "uss_bytes": int(uss) if uss is not None else None,
            "pss_bytes": int(pss) if pss is not None else None,
            "pagefile_bytes": int(pagefile) if pagefile is not None else None,
            "num_page_faults": int(num_page_faults) if num_page_faults is not None else None,
            "cpu_user_s": _r(cpu_user, 6), "cpu_system_s": _r(cpu_system, 6), "cpu_total_s": _r(cpu_total, 6),
            "cpu_user_delta_s": _r(d_user, 6), "cpu_system_delta_s": _r(d_system, 6), "cpu_total_delta_s": _r(d_total, 6),
            "cpu_percent": _r(cpu_percent, 3),
            "cpu_percent_basis": "delta(user+system)/own-elapsed-wall*100; 100=one logical CPU",
            "io_read_bytes": int(io_read_bytes) if io_read_bytes is not None else None,
            "io_write_bytes": int(io_write_bytes) if io_write_bytes is not None else None,
            "io_read_delta_bytes": d_read, "io_write_delta_bytes": d_write,
            "io_read_count": int(io_read_count) if io_read_count is not None else None,
            "io_write_count": int(io_write_count) if io_write_count is not None else None,
            "io_read_count_delta": d_read_count, "io_write_count_delta": d_write_count,
            "num_threads": num_threads, "num_handles": num_handles,
        }

        state.update({
            "last_seq": seq, "last_mono": now_mono,
            "last_cpu_total": cpu_total, "last_cpu_user": cpu_user, "last_cpu_system": cpu_system,
            "last_io_read": io_read_bytes if io_read_bytes is not None else state["last_io_read"],
            "last_io_write": io_write_bytes if io_write_bytes is not None else state["last_io_write"],
            "last_io_read_count": io_read_count if io_read_count is not None else state["last_io_read_count"],
            "last_io_write_count": io_write_count if io_write_count is not None else state["last_io_write_count"],
            "last_rss_bytes": rec["rss_bytes"], "last_private_bytes": rec["private_bytes"],
            "last_uss_bytes": rec["uss_bytes"], "last_threads": num_threads, "last_handles": num_handles,
            "last_page_faults": rec["num_page_faults"], "last_pagefile_bytes": rec["pagefile_bytes"],
        })
        return rec, agg_delta

    # ------------------------------------------------------------------ 逐进程摘要更新
    def _start_process_summary(self, pid: int, ppid: Optional[int], name: Optional[str], ct: float, seq: int, *, initial: bool) -> None:
        ps: Dict[str, Any] = {
            "pid": pid, "ppid": ppid, "name": name, "create_time": ct,
            "role_in_ownership": "root" if pid in self.root_pids else ("explicit" if pid in self.pids else "descendant"),
            "first_seq": seq, "last_seq": seq, "samples": 0, "initial_observed": bool(initial),
            "exited": False, "exit_seq": None,
            "rss_bytes_first": None, "rss_bytes_last": None, "rss_bytes_peak": None, "rss_peak_seq": None,
            "private_bytes_first": None, "private_bytes_last": None, "private_bytes_peak": None,
            "uss_bytes_peak": None, "pagefile_bytes_peak": None,
            "cpu_total_delta_s": 0.0, "cpu_user_delta_s": 0.0, "cpu_system_delta_s": 0.0,
            "cpu_percent_peak": None, "cpu_percent_sum": 0.0, "cpu_percent_valid": 0,
            "cpu_total_s_first": None, "cpu_total_s_last": None,
            "io_read_delta_bytes": 0, "io_write_delta_bytes": 0,
            "io_read_bytes_first": None, "io_read_bytes_last": None,
            "io_write_bytes_first": None, "io_write_bytes_last": None,
            "num_threads_peak": None, "num_handles_peak": None,
            "num_page_faults_first": None, "num_page_faults_last": None,
        }
        self._process_summaries.append(ps)
        self._process_summary_index[pid] = len(self._process_summaries) - 1

    def _current_process_summary(self, pid: int) -> Optional[Dict[str, Any]]:
        idx = self._process_summary_index.get(pid)
        if idx is None:
            return None
        return self._process_summaries[idx]

    @staticmethod
    def _peak_update(ps: Dict[str, Any], key: str, value: Optional[float], extra_key: Optional[str] = None, seq: Optional[int] = None) -> None:
        if value is None:
            return
        cur = ps.get(key)
        if cur is None or value > cur:
            ps[key] = value
            if extra_key and seq is not None:
                ps[extra_key] = seq

    def _update_process_summary(self, pid: int, rec: Dict[str, Any], seq: int) -> None:
        ps = self._current_process_summary(pid)
        if ps is None:
            self._start_process_summary(pid, rec.get("ppid"), rec.get("name"), rec["create_time"], seq, initial=(seq == 1))
            ps = self._current_process_summary(pid)
        assert ps is not None
        ps["last_seq"] = seq
        ps["samples"] += 1
        if rec.get("ppid") is not None:
            ps["ppid"] = rec.get("ppid")
        if rec.get("name"):
            ps["name"] = rec.get("name")
        for first_key, val in (("rss_bytes_first", rec.get("rss_bytes")), ("private_bytes_first", rec.get("private_bytes")),
                               ("io_read_bytes_first", rec.get("io_read_bytes")), ("io_write_bytes_first", rec.get("io_write_bytes")),
                               ("cpu_total_s_first", rec.get("cpu_total_s")), ("num_page_faults_first", rec.get("num_page_faults"))):
            if ps.get(first_key) is None and val is not None:
                ps[first_key] = val
        ps["rss_bytes_last"] = rec.get("rss_bytes")
        ps["private_bytes_last"] = rec.get("private_bytes")
        ps["io_read_bytes_last"] = rec.get("io_read_bytes")
        ps["io_write_bytes_last"] = rec.get("io_write_bytes")
        ps["cpu_total_s_last"] = rec.get("cpu_total_s")
        ps["num_page_faults_last"] = rec.get("num_page_faults")
        self._peak_update(ps, "rss_bytes_peak", rec.get("rss_bytes"), "rss_peak_seq", seq)
        self._peak_update(ps, "private_bytes_peak", rec.get("private_bytes"))
        self._peak_update(ps, "uss_bytes_peak", rec.get("uss_bytes"))
        self._peak_update(ps, "pagefile_bytes_peak", rec.get("pagefile_bytes"))
        self._peak_update(ps, "num_threads_peak", rec.get("num_threads"))
        self._peak_update(ps, "num_handles_peak", rec.get("num_handles"))
        self._peak_update(ps, "cpu_percent_peak", rec.get("cpu_percent"))
        if rec.get("cpu_total_delta_s") is not None:
            ps["cpu_total_delta_s"] += rec["cpu_total_delta_s"]
            ps["cpu_user_delta_s"] += rec.get("cpu_user_delta_s") or 0.0
            ps["cpu_system_delta_s"] += rec.get("cpu_system_delta_s") or 0.0
        if rec.get("cpu_percent") is not None:
            ps["cpu_percent_sum"] += rec["cpu_percent"]
            ps["cpu_percent_valid"] += 1
        if rec.get("io_read_delta_bytes") is not None:
            ps["io_read_delta_bytes"] += rec["io_read_delta_bytes"]
        if rec.get("io_write_delta_bytes") is not None:
            ps["io_write_delta_bytes"] += rec["io_write_delta_bytes"]

    # ------------------------------------------------------------------ 观测 Python 自身
    def _sample_observer(self, proc: Any, create_time: Optional[float], obs: Dict[str, Any], seq: int, now_mono: float) -> Optional[Dict[str, Any]]:
        if proc is None:
            obs["available"] = False
            return None
        mem: Optional[Dict[str, Any]] = None
        try:
            mem = _as_dict(proc.memory_full_info())
        except Exception:
            try:
                mem = _as_dict(proc.memory_info())
            except Exception:
                mem = None
        if mem is None:
            return None
        try:
            ct = proc.cpu_times()
            total = float(getattr(ct, "total", None) if getattr(ct, "total", None) is not None else (float(ct.user) + float(ct.system)))
            user = float(getattr(ct, "user", 0.0) or 0.0)
            system = float(getattr(ct, "system", 0.0) or 0.0)
        except Exception:
            return None
        rss = int(mem["rss"]) if mem.get("rss") is not None else None
        priv = int(mem["private"]) if mem.get("private") is not None else None
        uss = int(mem["uss"]) if mem.get("uss") is not None else None
        d_total = d_user = d_system = None
        dt = None
        if obs.get("_prev_total") is not None and obs.get("_prev_mono") is not None:
            dt = now_mono - obs["_prev_mono"]
            raw = total - obs["_prev_total"]
            if raw >= -1e-6 and dt > 0:
                d_total = max(0.0, raw)
                d_user = max(0.0, user - (obs.get("_prev_user") or 0.0))
                d_system = max(0.0, system - (obs.get("_prev_system") or 0.0))
        cpu_percent = (d_total / dt * 100.0) if d_total is not None and dt and dt > 0 else None
        obs["available"] = True
        obs["samples"] += 1
        obs["last_seq"] = seq
        if obs["rss_bytes_start"] is None:
            obs["rss_bytes_start"] = rss
        obs["rss_bytes_last"] = rss
        if rss is not None and (obs["rss_bytes_peak"] is None or rss > obs["rss_bytes_peak"]):
            obs["rss_bytes_peak"] = rss
            obs["rss_peak_at_seq"] = seq
        if priv is not None and (obs["private_bytes_peak"] is None or priv > obs["private_bytes_peak"]):
            obs["private_bytes_peak"] = priv
        if uss is not None and (obs["uss_bytes_peak"] is None or uss > obs["uss_bytes_peak"]):
            obs["uss_bytes_peak"] = uss
        if d_total is not None:
            obs["cpu_total_delta_s"] += d_total
            obs["cpu_user_delta_s"] += d_user or 0.0
            obs["cpu_system_delta_s"] += d_system or 0.0
        if cpu_percent is not None:
            obs["cpu_percent_sum"] += cpu_percent
            obs["cpu_percent_valid"] += 1
            if obs["cpu_percent_peak"] is None or cpu_percent > obs["cpu_percent_peak"]:
                obs["cpu_percent_peak"] = cpu_percent
        obs["_prev_mono"] = now_mono
        obs["_prev_total"] = total
        obs["_prev_user"] = user
        obs["_prev_system"] = system
        return {"rss_bytes": rss, "private_bytes": priv, "uss_bytes": uss, "cpu_total_delta_s": _r(d_total, 6), "cpu_percent": _r(cpu_percent, 3)}

    # ------------------------------------------------------------------ 聚合
    def _update_aggregates(self, sample: Dict[str, Any], sys_rec: Dict[str, Any], process_records: List[Dict[str, Any]],
                           rss_sum: int, private_sum: Optional[int], uss_sum: Optional[int], pagefile_sum: Optional[int],
                           owned_cpu: Optional[float], owned_cpu_whole: Optional[float], dt: Optional[float],
                           logical_cpus: int, late_by: float) -> None:
        a = self._agg
        seq = sample["seq"]
        gap = dt
        if gap is not None:
            a["gap_min"] = gap if a["gap_min"] is None else min(a["gap_min"], gap)
            a["gap_max"] = gap if a["gap_max"] is None else max(a["gap_max"], gap)
            a["gap_sum"] += gap
            a["gap_count"] += 1
        a["late_max_s"] = late_by if a["late_max_s"] is None else max(a["late_max_s"], late_by)

        cpu_p = sys_rec.get("cpu_percent")
        if cpu_p is not None:
            a["system_cpu_peak"] = cpu_p if a["system_cpu_peak"] is None else max(a["system_cpu_peak"], cpu_p)
            a["system_cpu_sum"] += cpu_p
            a["system_cpu_valid"] += 1
            if cpu_p > self.thresholds["system_cpu_abort_percent"]:
                a["system_cpu_samples_above_threshold"] += 1

        vm_total = sys_rec.get("vm_total_bytes")
        if vm_total is not None:
            if a["vm_total_first_bytes"] is None:
                a["vm_total_first_bytes"] = vm_total
            a["vm_total_bytes"] = vm_total
        avail = sys_rec.get("vm_available_bytes")
        if avail is not None:
            if a["vm_available_first"] is None:
                a["vm_available_first"] = avail
            a["vm_available_last"] = avail
            if a["vm_available_min"] is None or avail < a["vm_available_min"]:
                a["vm_available_min"] = avail
                a["vm_available_min_seq"] = seq
        vmp = sys_rec.get("vm_percent")
        if vmp is not None:
            a["vm_percent_peak"] = vmp if a["vm_percent_peak"] is None else max(a["vm_percent_peak"], vmp)

        sw_total = sys_rec.get("swap_total_bytes")
        if sw_total is not None:
            a["swap_total_bytes"] = sw_total
        sw_used = sys_rec.get("swap_used_bytes")
        if sw_used is not None:
            if a["swap_used_first"] is None:
                a["swap_used_first"] = sw_used
            a["swap_used_peak"] = sw_used if a["swap_used_peak"] is None else max(a["swap_used_peak"], sw_used)
            growth = sw_used - (a["swap_used_first"] or 0)
            a["swap_growth_peak"] = growth if a["swap_growth_peak"] is None else max(a["swap_growth_peak"], growth)
        sw_p = sys_rec.get("swap_percent")
        if sw_p is not None:
            a["swap_percent_peak"] = sw_p if a["swap_percent_peak"] is None else max(a["swap_percent_peak"], sw_p)
        sin_v, sout_v = sys_rec.get("swap_sin_bytes"), sys_rec.get("swap_sout_bytes")
        if sin_v is not None and sout_v is not None:
            if a["swap_sin_first"] is None:
                a["swap_sin_first"], a["swap_sout_first"] = sin_v, sout_v
            a["swap_sin_last"], a["swap_sout_last"] = sin_v, sout_v
            io_growth = (sin_v + sout_v) - ((a["swap_sin_first"] or 0) + (a["swap_sout_first"] or 0))
            a["swap_io_peak"] = io_growth if a["swap_io_peak"] is None else max(a["swap_io_peak"], io_growth)

        if a["owned_rss_peak"] is None or rss_sum > a["owned_rss_peak"]:
            a["owned_rss_peak"] = rss_sum
            a["owned_rss_peak_seq"] = seq
            a["owned_rss_peak_breakdown"] = {str(r["pid"]): r.get("rss_bytes") for r in process_records}
        if private_sum is not None and (a["owned_private_peak"] is None or private_sum > a["owned_private_peak"]):
            a["owned_private_peak"] = private_sum
            a["owned_private_peak_seq"] = seq
        if uss_sum is not None and (a["owned_uss_peak"] is None or uss_sum > a["owned_uss_peak"]):
            a["owned_uss_peak"] = uss_sum
            a["owned_uss_peak_seq"] = seq
        if pagefile_sum is not None and (a["owned_pagefile_peak"] is None or pagefile_sum > a["owned_pagefile_peak"]):
            a["owned_pagefile_peak"] = pagefile_sum
        if owned_cpu is not None:
            a["owned_cpu_sum"] += owned_cpu
            a["owned_cpu_valid"] += 1
            a["owned_cpu_peak"] = owned_cpu if a["owned_cpu_peak"] is None else max(a["owned_cpu_peak"], owned_cpu)
        if owned_cpu_whole is not None:
            a["owned_cpu_whole_sum"] += owned_cpu_whole
            a["owned_cpu_whole_peak"] = owned_cpu_whole if a["owned_cpu_whole_peak"] is None else max(a["owned_cpu_whole_peak"], owned_cpu_whole)
        a["owned_process_count_peak"] = max(a["owned_process_count_peak"], len(process_records))
        for r in process_records:
            for k_src, k_dst in (("cpu_total_delta_s", "owned_cpu_time_delta_total_s"), ("cpu_user_delta_s", "owned_cpu_user_delta_total_s"), ("cpu_system_delta_s", "owned_cpu_system_delta_total_s"), ("io_read_delta_bytes", "owned_io_read_delta_total_bytes"), ("io_write_delta_bytes", "owned_io_write_delta_total_bytes")):
                val = r.get(k_src)
                if val is not None:
                    a[k_dst] += val

    # ------------------------------------------------------------------ 阈值 / 中止建议
    def _add_exceedance(self, sample: Dict[str, Any], code: str, severity: str, value: Any, threshold: Any, unit: str, message: str) -> Dict[str, Any]:
        ex = {
            "type": "exceedance", "schema": SCHEMA, "code": code, "severity": severity,
            "seq": sample["seq"], "elapsed_s": sample["elapsed_s"], "ts": sample["ts"],
            "value": value, "threshold": threshold, "unit": unit, "message": message,
            "recommend_halt": True,
        }
        self._exceedances.append(ex)
        self._agg["exceedance_counts"][code] = self._agg["exceedance_counts"].get(code, 0) + 1
        return ex

    def _evaluate_thresholds(self, sample: Dict[str, Any], seq: int, elapsed: float, wall_now: float) -> List[Dict[str, Any]]:
        a = self._agg
        st = self._threshold_state
        active = st["active"]
        flags: List[str] = []
        new_ex: List[Dict[str, Any]] = []
        th = self.thresholds
        owned = sample["owned"]
        sys_rec = sample["system"]
        rss_sum = owned["rss_sum_bytes"]
        vm_total = sys_rec.get("vm_total_bytes")

        # 1) 软件 owned RSS 合计 > 4 GiB（硬阈值）
        cond = rss_sum > th["max_owned_rss_bytes"]
        if cond:
            flags.append("owned_rss_over_budget")
            if not active.get("budget"):
                new_ex.append(self._add_exceedance(sample, "owned_rss_over_budget", "hard", rss_sum, th["max_owned_rss_bytes"], "bytes",
                                                   "owned RSS 合计超过预算字节阈值（RSS 求和含共享页重复计数，需结合 Private/USS 复核）"))
        active["budget"] = cond

        # 2) 软件 owned RSS 合计 > 物理内存的 25%（硬阈值）
        share = owned.get("rss_sum_share_of_physical")
        cond2 = share is not None and vm_total and share > th["max_owned_rss_share_of_physical"]
        if cond2:
            flags.append("owned_rss_over_physical_share")
            if not active.get("share"):
                new_ex.append(self._add_exceedance(sample, "owned_rss_over_physical_share", "hard", _r(share, 6), th["max_owned_rss_share_of_physical"], "fraction_of_physical_ram",
                                                   "owned RSS 合计超过物理内存阈值占比（保守上界口径）"))
        active["share"] = cond2

        # 3) 系统可用内存 < 下限（默认 6 GiB）；尽量作为中止条件
        avail = sys_rec.get("vm_available_bytes")
        cond3 = avail is not None and avail < th["min_available_bytes"]
        if cond3:
            flags.append("available_memory_below_minimum")
            if not active.get("avail"):
                new_ex.append(self._add_exceedance(sample, "available_memory_below_minimum", "hard", avail, th["min_available_bytes"], "bytes",
                                                   "系统可用内存低于下限；需先确认是否是环境基线已低，再决定中止"))
        active["avail"] = cond3

        # 4) 整机 CPU 连续多个采样 > 80%（默认 5 个 × 400ms ≈ 2s）
        cpu_p = sys_rec.get("cpu_percent")
        cpu_over = cpu_p is not None and cpu_p > th["system_cpu_abort_percent"]
        if cpu_over:
            flags.append("system_cpu_over_threshold")
            st["cpu_streak"] += 1
            st["cpu_max_streak"] = max(st["cpu_max_streak"], st["cpu_streak"])
            a["system_cpu_max_above_streak"] = max(a["system_cpu_max_above_streak"], st["cpu_streak"])
            if st["cpu_streak"] >= th["cpu_sustained_samples"] and not st["cpu_episode"]:
                st["cpu_episode"] = True
                new_ex.append(self._add_exceedance(sample, "system_cpu_sustained_over_threshold", "hard", _r(cpu_p, 3), th["system_cpu_abort_percent"], "percent_whole_machine",
                                                   "整机 CPU 连续 " + str(st["cpu_streak"]) + " 个采样高于阈值（默认 >80%）；监控自身影响需结合 baseline 评估"))
        else:
            st["cpu_streak"] = 0
            st["cpu_episode"] = False

        # 5) 换页 / 页面文件增长（启发式，非硬中止证据）
        swap_used = sys_rec.get("swap_used_bytes")
        swap_total = sys_rec.get("swap_total_bytes") or 0
        growth = None
        if swap_used is not None and st["swap_first_used"] is None:
            st["swap_first_used"] = swap_used
        if swap_used is not None and st["swap_first_used"] is not None:
            growth = int(swap_used - st["swap_first_used"])
            st["swap_growth_peak"] = growth if st["swap_growth_peak"] is None else max(st["swap_growth_peak"], growth)
        io_growth = None
        sin_v, sout_v = sys_rec.get("swap_sin_bytes"), sys_rec.get("swap_sout_bytes")
        if sin_v is not None and sout_v is not None:
            if st["swap_first_io"] is None:
                st["swap_first_io"] = sin_v + sout_v
            io_growth = int((sin_v + sout_v) - st["swap_first_io"])
        page_growth = None
        if growth is not None and swap_total > 0:
            page_growth = growth
        observed_growth = max(v for v in (page_growth, io_growth) if v is not None) if (page_growth is not None or io_growth is not None) else None
        cond5 = observed_growth is not None and observed_growth > th["max_swap_growth_bytes"]
        if cond5:
            flags.append("paging_or_pagefile_growth")
            if not st["swap_episode"]:
                st["swap_episode"] = True
                new_ex.append(self._add_exceedance(sample, "paging_or_pagefile_growth", "heuristic", observed_growth, th["max_swap_growth_bytes"], "bytes",
                                                   "页面文件/交换增长超过阈值；Windows sin/sout 不反映硬缺页，此为换页压力线索，需结合硬缺页/系统响应复核"))
        elif observed_growth is None or observed_growth <= max(0, th["max_swap_growth_bytes"] // 4):
            st["swap_episode"] = False

        # 6) 采样被严重推迟（资源争用/监控被饿死的启发式线索）
        late_threshold = self.interval_s * th["lag_ratio"]
        late = sample.get("late_by_ms") or 0.0
        late_s = late / 1000.0
        lag_over = late_s > late_threshold
        if lag_over:
            flags.append("sample_late_beyond_tolerance")
            st["lag_streak"] += 1
            st["lag_max_streak"] = max(st["lag_max_streak"], st["lag_streak"])
            if st["lag_streak"] >= th["lag_sustained_samples"] and not st["lag_episode"]:
                st["lag_episode"] = True
                new_ex.append(self._add_exceedance(sample, "monitor_sampling_late_or_contention", "heuristic", _r(late_s, 4), _r(late_threshold, 4), "seconds",
                                                   "采样线程连续 " + str(st["lag_streak"]) + " 次晚于计划；可能是资源争用，也可能是监控进程自身被调度饥饿/主机睡眠"))
        else:
            st["lag_streak"] = 0
            st["lag_episode"] = False

        sample["flags"] = flags
        for flag in flags:
            a["flag_sample_counts"][flag] = a["flag_sample_counts"].get(flag, 0) + 1
        return new_ex

    # ------------------------------------------------------------------ 摘要
    @staticmethod
    def _clean_observer(obs: Dict[str, Any]) -> Dict[str, Any]:
        keys = ("role", "pid", "available", "samples", "rss_bytes_start", "rss_bytes_last", "rss_bytes_peak", "rss_peak_at_seq",
                "private_bytes_peak", "uss_bytes_peak", "cpu_user_delta_s", "cpu_system_delta_s", "cpu_total_delta_s",
                "cpu_percent_peak", "cpu_percent_sum", "cpu_percent_valid", "last_seq")
        out = {k: obs.get(k) for k in keys}
        out["rss_bytes_peak_gib"] = _gib(obs.get("rss_bytes_peak"))
        out["rss_bytes_last_gib"] = _gib(obs.get("rss_bytes_last"))
        out["cpu_percent_avg"] = _r(obs.get("cpu_percent_sum", 0.0) / obs["cpu_percent_valid"], 3) if obs.get("cpu_percent_valid") else None
        out["cpu_percent_peak"] = _r(obs.get("cpu_percent_peak"), 3)
        out["note"] = "观察者自身进程，不计入 owned 软件内存预算；其开销影响需与基线对照"
        return out

    def _build_summary(self) -> Dict[str, Any]:
        a = self._agg
        st = self._threshold_state
        now_mono = time.monotonic()
        now_wall = time.time()
        ended_reason = self._stop_reason or "stop_requested"
        n = a.get("sample_count", 0)
        # 结束时刻仍在线的进程摘要：标记 exited=False，last_seq 停在最后一次成功采样。
        for ps in self._process_summaries:
            if not ps.get("exited"):
                ps["last_seq"] = ps.get("last_seq", ps.get("first_seq"))
        sys_cpu_avg = _r(a["system_cpu_sum"] / a["system_cpu_valid"], 3) if a.get("system_cpu_valid") else None
        owned_cpu_avg = _r(a["owned_cpu_sum"] / a["owned_cpu_valid"], 3) if a.get("owned_cpu_valid") else None
        owned_whole_avg = _r(a["owned_cpu_whole_sum"] / a["owned_cpu_valid"], 3) if a.get("owned_cpu_valid") else None
        gap_avg = _r(a["gap_sum"] / a["gap_count"], 4) if a.get("gap_count") else None
        rss_peak = a.get("owned_rss_peak")
        vm_total = a.get("vm_total_bytes") or a.get("vm_total_first_bytes")
        exceedances = [dict(e) for e in a.get("exceedances", [])]
        hard_count = sum(1 for e in exceedances if e.get("severity") == "hard")
        heuristic_count = sum(1 for e in exceedances if e.get("severity") == "heuristic")
        observers = a.get("observers", {})
        summary: Dict[str, Any] = {
            "schema": SCHEMA, "type": "summary", "tool": "docs/performance/phase4a3/scripts/resource_monitor.py",
            "status": ended_reason,
            "started_at": _r(a.get("started_at"), 3), "ended_at": _r(now_wall, 3),
            "duration_s": _r((now_mono - self._started_mono) if hasattr(self, "_started_mono") else None, 3),
            "warmup_s": _r(a.get("warmup_s"), 3),
            "interval_s": self.interval_s,
            "sample_count": n,
            "event_count": len(a.get("events", [])),
            "events": [dict(e) for e in a.get("events", [])],
            "observed_gap_s": {"min": _r(a.get("gap_min"), 4), "max": _r(a.get("gap_max"), 4), "mean": gap_avg},
            "late_by_max_s": _r(a.get("late_max_s"), 4),
            "inputs": {
                "root_pids": list(self.root_pids), "pids": list(self.pids), "exclude_pids": list(self.exclude_pids),
                "measurement_pid": self.measurement_pid, "monitor_pid": self.monitor_pid,
                "ownership": "owned = 所有 root_pids 的递归后代（含孤儿仍挂旧 ppid 的后代）∪ 显式 pids；剔除 exclude_pids、监控自身、measurement_pid",
            },
            "thresholds": dict(self.thresholds),
            "threshold_semantics": {
                "hard": "直接可复核的阈值命中；建议 Lead 中止并复核后再决定是否采信该轮",
                "heuristic": "换页/争用线索（Windows swap sin/sout 不反映硬缺页；采样迟到也可能来自监控自身饥饿或主机睡眠）；需人工复核，不单独作为泄漏结论",
                "note": "本脚本不会结束任何进程；abort_file / exit code 3 只是建议中止信号",
            },
            "logical_cpu_count": psutil.cpu_count() or 1,
            "system": {
                "cpu_percent_peak": _r(a.get("system_cpu_peak"), 3),
                "cpu_percent_avg": sys_cpu_avg,
                "cpu_percent_valid_samples": a.get("system_cpu_valid", 0),
                "cpu_percent_samples_above_threshold": a.get("system_cpu_samples_above_threshold", 0),
                "cpu_percent_max_consecutive_above_threshold": a.get("system_cpu_max_above_streak", 0),
                "vm_total_bytes": a.get("vm_total_first_bytes") or a.get("vm_total_bytes"),
                "vm_total_bytes_last": a.get("vm_total_bytes"),
                "vm_total_gib": _gib(a.get("vm_total_first_bytes") or a.get("vm_total_bytes")),
                "vm_available_first_bytes": a.get("vm_available_first"),
                "vm_available_last_bytes": a.get("vm_available_last"),
                "vm_available_min_bytes": a.get("vm_available_min"),
                "vm_available_min_gib": _gib(a.get("vm_available_min")),
                "vm_available_min_at_seq": a.get("vm_available_min_seq"),
                "vm_percent_peak": a.get("vm_percent_peak"),
                "swap_total_bytes": a.get("swap_total_bytes"),
                "swap_total_gib": _gib(a.get("swap_total_bytes")),
                "swap_used_first_bytes": a.get("swap_used_first"),
                "swap_used_peak_bytes": a.get("swap_used_peak"),
                "swap_growth_peak_bytes": a.get("swap_growth_peak"),
                "swap_percent_peak": a.get("swap_percent_peak"),
                "swap_sin_first_bytes": a.get("swap_sin_first"), "swap_sout_first_bytes": a.get("swap_sout_first"),
                "swap_sin_last_bytes": a.get("swap_sin_last"), "swap_sout_last_bytes": a.get("swap_sout_last"),
                "swap_io_growth_peak_bytes": a.get("swap_io_peak"),
                "swap_semantics": "Windows: psutil.swap_memory 为页面文件使用量；sin/sout 在本机实测为 0，不代表没有硬缺页。Linux: 交换区/IO。",
            },
            "owned": {
                "peak_rss_sum_bytes": rss_peak,
                "peak_rss_sum_gib": _gib(rss_peak),
                "peak_rss_sum_at_seq": a.get("owned_rss_peak_seq"),
                "peak_rss_sum_breakdown_pid_to_rss_bytes": a.get("owned_rss_peak_breakdown"),
                "peak_rss_sum_share_of_physical": _r((rss_peak / vm_total) if rss_peak is not None and vm_total else None, 6),
                "peak_private_sum_bytes": a.get("owned_private_peak"),
                "peak_private_sum_gib": _gib(a.get("owned_private_peak")),
                "peak_private_sum_at_seq": a.get("owned_private_peak_seq"),
                "peak_uss_sum_bytes": a.get("owned_uss_peak"),
                "peak_uss_sum_gib": _gib(a.get("owned_uss_peak")),
                "peak_uss_sum_at_seq": a.get("owned_uss_peak_seq"),
                "peak_pagefile_sum_bytes": a.get("owned_pagefile_peak"),
                "peak_process_count": a.get("owned_process_count_peak", 0),
                "cpu_percent_avg": owned_cpu_avg,
                "cpu_percent_peak": _r(a.get("owned_cpu_peak"), 3),
                "cpu_percent_valid_samples": a.get("owned_cpu_valid", 0),
                "cpu_percent_avg_whole_machine": owned_whole_avg,
                "cpu_percent_peak_whole_machine": _r(a.get("owned_cpu_whole_peak"), 3),
                "cpu_percent_basis": "100 = 一个逻辑核占满（多线程进程可超过 100）；whole_machine 口径为除以逻辑核数；第一帧无 CPU 增量",
                "cpu_time_total_delta_s": _r(a.get("owned_cpu_time_delta_total_s"), 6),
                "cpu_time_user_delta_s": _r(a.get("owned_cpu_user_delta_total_s"), 6),
                "cpu_time_system_delta_s": _r(a.get("owned_cpu_system_delta_total_s"), 6),
                "io_read_delta_bytes": a.get("owned_io_read_delta_total_bytes", 0),
                "io_write_delta_bytes": a.get("owned_io_write_delta_total_bytes", 0),
                "io_delta_note": "为 owned 进程各采样增量的合计；进程启动/重启后的第一次采样无增量；不等于网络或唯一物理磁盘流量",
                "unreadable_process_observations": a.get("unreadable_process_observations", 0),
                "query_errors_total": a.get("query_errors_total", 0),
                "query_error_examples": a.get("query_error_examples", []),
                "processes": self._process_summaries,
            },
            "measurement_python": self._clean_observer(a["observers"]["monitor_process"]) if self.measurement_pid == self.monitor_pid else (
                self._clean_observer(a["observers"]["measurement_python"]) if self.measurement_pid is not None and "measurement_python" in a["observers"] else None),
            "monitor_process": self._clean_observer(a["observers"]["monitor_process"]),
            "exceedances": exceedances,
            "exceedance_counts": dict(a.get("exceedance_counts", {})),
            "hard_exceedance_count": hard_count,
            "heuristic_exceedance_count": heuristic_count,
            "abort_triggered": bool(exceedances),
            "sample_callback_errors": list(a.get("sample_callback_errors", []))[:8],
            "halt_recommended": bool(exceedances),
            "flag_sample_counts": dict(a.get("flag_sample_counts", {})),
            "system_cpu_max_above_streak": a.get("system_cpu_max_above_streak", 0),
            "monitor_sampling_max_late_streak": st.get("lag_max_streak", 0),
            "notes": [
                "owned RSS 合计是各进程 RSS（Working Set/rss）的直接求和，不等于独占物理内存：共享 DLL/匿名片/GPU 共享内存可能重复计入。",
                "Windows Private Bytes 是提交的私有内存，更接近独占提交；USS 为独占驻留估算（memory_full_info）。",
                "msedge/chromium 的 GPU/VRAM、浏览器内部 GC、Code Cache、磁盘缓存不可由本脚本可靠读取，均为 UNVERIFIED。",
                "本脚本不调用 gc.collect、不强制浏览器 GC、不 trim 工作集、不结束进程。",
            ],
        }
        if self.abort_file:
            summary["abort_file"] = self.abort_file
        if a.get("abort_file_errors"):
            summary["abort_file_errors"] = a["abort_file_errors"]
        return summary


# ---------------------------------------------------------------------------
# 命令行入口
# ---------------------------------------------------------------------------

def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="QIO Phase 4A3 只读资源采样器（标准库 + psutil）；输出 JSONL 与摘要 JSON，不启动/结束应用。",
        epilog="PID 归属需由 Lead 显式提供；本脚本不硬编码任何用户目录或应用路径。",
    )
    p.add_argument("--pid", type=int, action="append", default=[], metavar="PID", help="显式拥有的进程 PID，可重复（只含该进程自身，递归请用 --root-pid）")
    p.add_argument("--root-pid", type=int, action="append", default=[], metavar="PID", help="拥有的根进程 PID，可重复；递归收集其后代（前人退出后仍收集未退净的孤儿后代）")
    p.add_argument("--exclude-pid", type=int, action="append", default=[], metavar="PID", help="不视为软件自有的进程 PID，可重复；监控自身与 measurement-pid 始终自动剔除")
    p.add_argument("--measurement-pid", type=int, default=None, metavar="PID", help="Lead 测量自身 Python 的 PID（不计入软件 owned，但单独列 RSS）；独立监控自身自动列入 monitor_process")
    p.add_argument("--duration", type=float, default=None, metavar="SECONDS", help="采样持续时间；省略则一直采到 --stop-file 或 Ctrl+C")
    p.add_argument("--interval", type=float, default=DEFAULT_INTERVAL_S, metavar="SECONDS", help="采样间隔，默认 0.4；允许 %.2f–%.2f" % (MIN_INTERVAL_S, MAX_INTERVAL_S))
    p.add_argument("--out", required=True, metavar="PATH", help="JSONL 输出路径（覆盖写；每行 type=sample/event/exceedance/summary）")
    p.add_argument("--summary", default=None, metavar="PATH", help="结束摘要 JSON 写入路径（同时打印到 stdout，除非 --quiet）")
    p.add_argument("--stop-file", default=None, metavar="PATH", help="每 0.1s 检查；文件出现即结束采样（文件本身不会被脚本创建/删除）")
    p.add_argument("--abort-file", default=None, metavar="PATH", help="阈值首次命中时写入中止建议 JSON（不结束任何进程）")
    p.add_argument("--exit-on-exceedance", action="store_true", help="阈值首次命中并写完该样本后停止采样，退出码 3")
    p.add_argument("--max-owned-rss-bytes", type=int, default=DEFAULT_MAX_OWNED_RSS_BYTES, help="owned RSS 合计硬阈值（字节），默认 4 GiB")
    p.add_argument("--max-owned-rss-share", type=float, default=DEFAULT_MAX_OWNED_RSS_SHARE, help="owned RSS 合计 / 物理总内存硬阈值，默认 0.25")
    p.add_argument("--min-available-bytes", type=int, default=DEFAULT_MIN_AVAILABLE_BYTES, help="系统可用内存下限（字节），默认 6 GiB；低于即记录")
    p.add_argument("--system-cpu-abort-percent", type=float, default=DEFAULT_SYSTEM_CPU_ABORT_PERCENT, help="整机 CPU 持续阈值（psutil 0–100 口径），默认 80")
    p.add_argument("--cpu-sustained-samples", type=int, default=DEFAULT_CPU_SUSTAINED_SAMPLES, help="整机 CPU 连续高于阈值多少个采样才记录超额，默认 5")
    p.add_argument("--max-swap-growth-bytes", type=int, default=DEFAULT_SWAP_GROWTH_BYTES, help="页面文件/交换使用量或 sin+sout 增长启发式阈值，默认 128 MiB")
    p.add_argument("--lag-ratio", type=float, default=DEFAULT_LAG_RATIO, help="采样迟到启发式阈值 = interval × ratio，默认 1.5")
    p.add_argument("--lag-sustained-samples", type=int, default=DEFAULT_LAG_SUSTAINED_SAMPLES, help="采样连续迟到多少个采样才记录超额，默认 3")
    p.add_argument("--quiet", action="store_true", help="不在 stdout 打印摘要（仍写 --summary 文件，若指定）")
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    if psutil is None:
        print("resource_monitor: 缺少 psutil: " + str(_PSUTIL_IMPORT_ERROR), file=sys.stderr)
        return 2
    if not args.pid and not args.root_pid:
        parser.error("至少提供 --pid 或 --root-pid（测量自身/空闲进程的自测也必须显式给出 PID）")
    if not (MIN_INTERVAL_S <= args.interval <= MAX_INTERVAL_S):
        parser.error("--interval 必须在 %.2f–%.2f 秒之间（默认 %.2f）" % (MIN_INTERVAL_S, MAX_INTERVAL_S, DEFAULT_INTERVAL_S))
    if args.duration is not None and args.duration <= 0:
        parser.error("--duration 必须大于 0")
    if args.max_owned_rss_bytes <= 0 or args.min_available_bytes <= 0 or args.cpu_sustained_samples < 1 or args.lag_sustained_samples < 1:
        parser.error("字节阈值必须为正，持续采样数必须 >= 1")
    thresholds = {
        "max_owned_rss_bytes": args.max_owned_rss_bytes,
        "max_owned_rss_share_of_physical": args.max_owned_rss_share,
        "min_available_bytes": args.min_available_bytes,
        "system_cpu_abort_percent": args.system_cpu_abort_percent,
        "cpu_sustained_samples": args.cpu_sustained_samples,
        "max_swap_growth_bytes": args.max_swap_growth_bytes,
        "lag_ratio": args.lag_ratio,
        "lag_sustained_samples": args.lag_sustained_samples,
    }
    try:
        mon = MonitorThread(
            root_pids=args.root_pid, pids=args.pid, exclude_pids=args.exclude_pid,
            measurement_pid=args.measurement_pid, embedded=False,
            interval_s=args.interval, out_path=args.out, summary_path=args.summary,
            stop_file=args.stop_file, abort_file=args.abort_file, duration_s=args.duration,
            thresholds=thresholds, exit_on_exceedance=args.exit_on_exceedance,
        )
    except Exception as exc:
        print("resource_monitor: " + type(exc).__name__ + ": " + str(exc), file=sys.stderr)
        return 2

    previous_handlers: Dict[int, Any] = {}

    def _on_signal(signum: int, _frame: Any) -> None:
        try:
            mon.request_stop("signal_" + signal.Signals(signum).name.lower())
        except Exception:
            pass

    for sig_name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, sig_name, None)
        if sig is None:
            continue
        try:
            previous_handlers[int(sig)] = signal.getsignal(sig)
            signal.signal(sig, _on_signal)
        except (ValueError, OSError):
            pass
    try:
        mon.start()
        while mon.is_alive():
            mon.join(timeout=0.2)
    except KeyboardInterrupt:
        mon.request_stop("keyboard_interrupt")
        mon.join(timeout=5)
    finally:
        for sig_num, handler in previous_handlers.items():
            try:
                signal.signal(sig_num, handler)
            except Exception:
                pass
    summary = mon.summary
    if summary is None:
        print("resource_monitor: 没有产生摘要（内部异常）", file=sys.stderr)
        return 1
    if not args.quiet:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    if summary.get("summary_write_failed"):
        return 1
    if summary.get("status") == "error":
        return 1
    if args.exit_on_exceedance and summary.get("abort_triggered"):
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
