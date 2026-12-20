#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Phase 4A3 closeout: serial, fail-closed resource enforcement for test execution only.

This is measurement tooling. It never starts a backend/browser and never changes
production code. The executor owns a single lease, checks admission before launch,
subscribes to the existing MonitorThread raw samples during a round, and raises
ResourceLimitAbort at Python/Playwright wait checkpoints when a sustained/hard
resource rule is actually met. One low-memory or one high-CPU sample is not a halt.

The owned RSS sum is a conservative group working-set upper bound (includes shared
pages); it is not exclusive new physical memory. Defaults enforce the local round
budgets: 3 GiB owned working-set cap, 25% whole-machine owned CPU, 6 GiB available
memory floor, 3 GiB startup/recovery reserve, and sustained whole-machine CPU >80%.
"""
from __future__ import annotations
import copy, json, math, os, tempfile, threading, time, traceback, uuid
from collections import deque
from pathlib import Path
from typing import Any, Callable, Dict, Optional

GIB = 1024 ** 3
VALID = "VALID_RESOURCE_GUARD_OK"
INVALID = "INVALID_RESOURCE_LIMIT"
BLOCKED = "START_BLOCKED_PREFLIGHT"
UNVERIFIED = "UNVERIFIED_RECOVERY_TIMEOUT"

DEFAULTS = {
    "interval_s": 0.4,
    "max_owned_rss_bytes": 3 * GIB,
    "max_owned_rss_share_of_physical": 0.25,
    "min_available_bytes": 6 * GIB,
    "startup_reserve_bytes": 3 * GIB,
    "system_cpu_abort_percent": 80.0,
    "cpu_sustained_samples": 5,
    # "lower than 6 GiB for several consecutive samples", not one transient dip.
    "memory_sustained_samples": 3,
    # Task CPU budget is whole-machine share; owned cpu_percent is single-core units.
    "task_cpu_budget_whole_machine_percent": 25.0,
    "task_cpu_sustained_samples": 5,
    "contention_lag_ratio": 1.5,
    "contention_sustained_samples": 6,
    "preflight_healthy_samples": 3,
    "preflight_max_samples": 12,
    "recovery_healthy_samples": 3,
    "max_recovery_wait_s": 30.0,
}


class ResourceLimitAbort(RuntimeError):
    """Raised at the nearest wait checkpoint of the owned round; sample is INVALID."""
    code = INVALID
    def __init__(self, report: Dict[str, Any]):
        self.report = copy.deepcopy(report)
        self.code = INVALID
        reasons = ", ".join(str(r.get("code")) for r in self.report.get("abortReasons", []))
        super().__init__(INVALID + ": " + reasons)


class ResourceGuard:
    """Single-owner resource admission/stop/recovery state machine.

    A new ResourceGuard acquires a cross-process lease in before_round(). It is
    released by finish(). During a round, pass on_sample=guard.observe to the
    already existing MonitorThread (no second monitor thread). observe() only
    latches the decision; checkpoint()/check_during_round() raise in the executor,
    including inside GuardedPage waits. No signal is sent to unrelated processes.
    """
    def __init__(self, thresholds: Optional[Dict[str, Any]] = None, *, interval_s: Optional[float] = None,
                 sample_source: Optional[Callable[[], Dict[str, Any]]] = None,
                 sleeper: Optional[Callable[[float], None]] = None, lease_path: Optional[str] = None,
                 scope: str = "phase4a3") -> None:
        t = dict(DEFAULTS)
        if thresholds:
            t.update(thresholds)
        if interval_s is not None:
            t["interval_s"] = float(interval_s)
        self.thresholds = t
        self.interval_s = float(t["interval_s"])
        if not (0.4 <= self.interval_s <= 0.5):
            raise ValueError("resource guard sampling interval must be 0.4-0.5 s")
        for key in ("max_owned_rss_bytes", "min_available_bytes", "startup_reserve_bytes"):
            if not isinstance(t[key], (int, float)) or t[key] <= 0:
                raise ValueError("positive bytes required: " + key)
        for key in ("cpu_sustained_samples", "memory_sustained_samples", "task_cpu_sustained_samples",
                    "contention_sustained_samples", "preflight_healthy_samples", "preflight_max_samples", "recovery_healthy_samples"):
            if not isinstance(t[key], int) or t[key] < 1:
                raise ValueError("positive integer sample count required: " + key)
        # A start needs the floor AND enough room for the round startup reserve to remain above it.
        self.start_required_bytes = int(t["min_available_bytes"]) + int(t["startup_reserve_bytes"])
        self._sample_source = sample_source
        self._sleeper = sleeper or time.sleep
        self._lease_path = Path(lease_path) if lease_path else Path(tempfile.gettempdir()) / ("qio-" + scope + "-resource-guard.lease")
        self._lease_nonce: Optional[str] = None
        self._lock = threading.RLock()
        self._should_stop = threading.Event()
        self.phase = "idle"
        self.outcome = "NOT_STARTED"
        self.aborted = False
        self.attempt = 0
        self.samples_seen = 0
        self.abort_reasons: list[Dict[str, Any]] = []
        self.history: list[Dict[str, Any]] = []
        self.latest_sample: Optional[Dict[str, Any]] = None
        self.maxima: Dict[str, Any] = {}
        self.streaks = {"memoryBelow": 0, "systemCpuOver": 0, "taskCpuOver": 0, "late": 0}
        self._streak_max = dict(self.streaks)
        self.preflight: Optional[Dict[str, Any]] = None
        self.recovery: Optional[Dict[str, Any]] = None
        self.advisories: deque = deque(maxlen=64)
        self.lag_advisories: list[Dict[str, Any]] = []
        self._owned: Dict[int, Dict[str, Any]] = {}
        self._closers: list[tuple[str, Callable[[], Any]]] = []
        self._primed = False
        self.finished_reason: Optional[str] = None
        self._preflight_pending: list[Dict[str, Any]] = []
        self._admitted = False
        self._recovering = False  # used by callers that want an atomic admission/recovery check
        self._lease_reentry = False
        self.invalid_attempt = False

    # ------------------------------------------------------------------ ownership / lease
    def _acquire_lease(self) -> Dict[str, Any]:
        if self._lease_nonce is not None:
            # The same guard may re-enter its own lease. Report it as a reentrant
            # lease, not as a separate concurrent owner; concurrency is excluded
            # by the lease-nonce check plus the per-guard reentry flag.
            return {"allowed": True, "reentrantSameOwner": True, "path": str(self._lease_path)}
        self._lease_path.parent.mkdir(parents=True, exist_ok=True)
        import psutil
        # Keep this method callable for this guard's own recovery reacquisition.
        me = psutil.Process(os.getpid())
        record = {"schema": "qio-phase4a3-resource-guard-lease/v1", "pid": me.pid, "createTime": me.create_time(),
                  "nonce": uuid.uuid4().hex, "acquiredAt": time.time(), "scope": "one guarded high-resource round"}
        for _ in range(2):
            try:
                fd = os.open(str(self._lease_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                    json.dump(record, fh); fh.write("\n")
                self._lease_nonce = record["nonce"]
                return {"allowed": True, "reentrantSameOwner": False, "path": str(self._lease_path), "nonce": record["nonce"]}
            except FileExistsError:
                try:
                    old = json.loads(self._lease_path.read_text(encoding="utf-8"))
                    pid = int(old.get("pid", 0)); ctime = float(old.get("createTime", 0.0))
                    alive = False
                    try:
                        p = psutil.Process(pid); alive = p.is_running() and abs(p.create_time() - ctime) < 0.01
                    except (psutil.Error, OSError):
                        alive = False
                    if alive:
                        return {"allowed": False, "reason": "another_guarded_round_active", "ownerPid": pid, "path": str(self._lease_path)}
                    # Only a dead/mismatched-identity lease file can be reclaimed. Never remove a live lease.
                    self._lease_path.unlink(missing_ok=True)
                except Exception as ex:
                    return {"allowed": False, "reason": "resource_guard_lease_unreadable", "error": type(ex).__name__, "path": str(self._lease_path)}
        return {"allowed": False, "reason": "resource_guard_lease_not_acquired", "path": str(self._lease_path)}

    def _release_lease(self) -> None:
        if self._lease_nonce is None: return
        try:
            old = json.loads(self._lease_path.read_text(encoding="utf-8"))
            if old.get("nonce") == self._lease_nonce:
                self._lease_path.unlink(missing_ok=True)
        except (OSError, ValueError):
            pass
        self._lease_nonce = None

    def register_process(self, pid: int, label: str = "round-owned") -> None:
        """Record identity of a process this executor launched; unrelated PIDs must not be passed."""
        import psutil
        p = psutil.Process(int(pid))
        with self._lock:
            self._owned[int(pid)] = {"pid": int(pid), "createTime": p.create_time(), "label": label}

    def register_owned_descendants(self, label: str = "round-owned") -> None:
        """Record only children of this measurement process. Never adopts unrelated apps."""
        import psutil
        for p in psutil.Process(os.getpid()).children(recursive=True):
            try:
                with self._lock:
                    if p.pid not in self._owned:
                        self._owned[p.pid] = {"pid": p.pid, "createTime": p.create_time(), "label": label}
            except psutil.Error:
                continue

    def heartbeat(self) -> None:
        """Explicit cooperative checkpoint for loops that do not have a page wait."""
        self.check_during_round()

    def attach_monitor(self, monitor: Any) -> Any:
        """Attach this guard to the already-created MonitorThread; no second sampler."""
        monitor.on_sample = self.observe
        monitor.on_exceedance = self.note_advisory
        return monitor

    def register_cleanup(self, label: str, closer: Callable[[], Any]) -> None:
        with self._lock:
            self._closers.append((label, closer))

    def observe_launched(self, resource_source: Callable[[], Any]) -> Any:
        """Pass the already-running MonitorThread guarded samples; only observe a round that was admitted."""
        self._resource_source = resource_source
        if self._admitted:
            self.register_owned_descendants("round-browser-or-backend-child")
        # Closing the sole MonitorThread ensures no resource waiter outlives the round.
        self.register_cleanup("existing-resource-monitor-thread", self._monitor_stop_for_cleanup)
        return resource_source

    def _monitor_stop_for_cleanup(self) -> None:
        mon = getattr(self, "_resource_source", None)
        if mon is not None:
            try:
                mon.request_stop("resource_guard_cleanup")
                if mon.is_alive(): mon.join(timeout=8)
            except Exception:
                pass

    def _live_owned_locked(self) -> list[Dict[str, Any]]:
        import psutil
        live = []
        for pid, meta in self._owned.items():
            try:
                p = psutil.Process(pid)
                if p.is_running() and abs(p.create_time() - meta["createTime"]) < 0.01:
                    live.append(dict(meta))
            except (psutil.Error, OSError):
                continue
        return live

    def shutdown_owned_processes(self) -> Dict[str, Any]:
        """Close and, only if still alive with recorded identity, terminate owned descendants."""
        import psutil
        with self._lock:
            if self.phase == "measuring": self.phase = "closing"
            closers, self._closers = self._closers, []
        results = []
        for label, closer in reversed(closers):
            try:
                closer(); results.append({"label": label, "closer": "ok"})
            except Exception as ex:
                results.append({"label": label, "closer": "error:" + type(ex).__name__})
        # Allow graceful closes a brief moment; no forced allocation or priority changes.
        time.sleep(0.2)
        with self._lock:
            remaining = self._live_owned_locked()
        for meta in reversed(remaining):
            try:
                p = psutil.Process(meta["pid"])
                if not (p.is_running() and abs(p.create_time() - meta["createTime"]) < 0.01): continue
                p.terminate()
            except (psutil.Error, OSError):
                pass
        if remaining:
            try: psutil.wait_procs([psutil.Process(m["pid"]) for m in remaining], timeout=3.0)
            except Exception: pass
        # Only terminate still-live processes whose recorded identity matches; never name-based.
        for meta in remaining:
            try:
                p = psutil.Process(meta["pid"])
                if p.is_running() and abs(p.create_time() - meta["createTime"]) < 0.01:
                    p.kill(); results.append({"label": meta["label"], "pid": meta["pid"], "forced": True})
            except (psutil.Error, OSError): pass
        if remaining:
            try: psutil.wait_procs([psutil.Process(m["pid"]) for m in remaining], timeout=3.0)
            except Exception: pass
        with self._lock:
            live = self._live_owned_locked()
            # Forget only verified-dead owned identities; never touch another process by name.
            live_pids = {m["pid"] for m in live}
            self._owned = {pid: meta for pid, meta in self._owned.items() if pid in live_pids}
        return {"schema": "qio-phase4a3-owned-shutdown/v1", "results": results, "remainingOwned": live, "ownedOnly": True}

    # ------------------------------------------------------------------ samples / policy
    def monitor_thresholds(self) -> Dict[str, Any]:
        """Same thresholds feed the existing MonitorThread advisories; no separate sampler thread."""
        t = self.thresholds
        return {"max_owned_rss_bytes": int(t["max_owned_rss_bytes"]),
                "max_owned_rss_share_of_physical": float(t["max_owned_rss_share_of_physical"]),
                "min_available_bytes": int(t["min_available_bytes"]),
                "system_cpu_abort_percent": float(t["system_cpu_abort_percent"]),
                "cpu_sustained_samples": int(t["cpu_sustained_samples"]),
                "lag_ratio": float(t["contention_lag_ratio"])}

    @staticmethod
    def _num(v: Any) -> Optional[float]:
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None

    def _metrics(self, sample: Dict[str, Any]) -> Dict[str, Any]:
        sysrec = sample.get("system") or {}; owned = sample.get("owned") or {}
        avail = self._num(sysrec.get("vm_available_bytes")); total = self._num(sysrec.get("vm_total_bytes"))
        rss = self._num(owned.get("rss_sum_bytes")); share = self._num(owned.get("rss_sum_share_of_physical"))
        if share is None and rss is not None and total: share = rss / total
        return {"type": sample.get("type", "sample"), "seq": sample.get("seq"), "elapsedS": self._num(sample.get("elapsed_s")),
                "intervalS": self._num(sample.get("interval_s")) or self.interval_s, "lateByMs": self._num(sample.get("late_by_ms")),
                "availableBytes": avail, "vmTotalBytes": total, "systemCpuPercent": self._num(sysrec.get("cpu_percent")),
                "ownedRssSumBytes": rss, "ownedRssShareOfPhysical": share, "ownedPrivateSumBytes": self._num(owned.get("private_sum_bytes")),
                "ownedCpuPercent": self._num(owned.get("cpu_percent")), "ownedCpuWholeMachinePercent": self._num(owned.get("cpu_percent_whole_machine")),
                "ownedProcessCount": owned.get("process_count"), "flags": list(sample.get("flags") or [])}

    def _update_maxima(self, m: Dict[str, Any], count: int) -> None:
        mx = self.maxima
        for dst, src, fn in (("availableMinimumBytes", "availableBytes", min), ("systemCpuPeakPercent", "systemCpuPercent", max),
                             ("ownedRssPeakBytes", "ownedRssSumBytes", max), ("ownedPrivatePeakBytes", "ownedPrivateSumBytes", max),
                             ("ownedCpuPeakSingleCorePercent", "ownedCpuPercent", max), ("ownedCpuPeakWholeMachinePercent", "ownedCpuWholeMachinePercent", max), ("lateByPeakMs", "lateByMs", max)):
            v = m.get(src)
            if v is not None: mx[dst] = v if dst not in mx or mx[dst] is None else fn(mx[dst], v)
        mx["sampleCount"] = count

    def _reason(self, code: str, m: Dict[str, Any], observed: Any, threshold: Any, unit: str, text: str, **extra: Any) -> Dict[str, Any]:
        return {"code": code, "severity": "round-abort", "recommend_halt": True, "seq": m.get("seq"), "elapsedS": m.get("elapsedS"),
                "observed": observed, "threshold": threshold, "unit": unit, "message": text, **extra}

    def observe(self, sample: Dict[str, Any]) -> Dict[str, Any]:
        """Fast MonitorThread on_sample callback: copies numbers, latches only actual policy hits."""
        with self._lock:
            if self.phase not in ("measuring", "aborted", "closing"):
                return self._report_locked()
            try:
                m = self._metrics(sample)
                if self.phase in ("aborted", "closing"):
                    self.latest_sample = m
                    return self._report_locked()
                self.samples_seen += 1
                self.latest_sample = m
                self._update_maxima(m, self.samples_seen)
                t = self.thresholds; reasons = []
                avail = m["availableBytes"]
                below = avail is not None and avail < t["min_available_bytes"]
                self.streaks["memoryBelow"] = self.streaks["memoryBelow"] + 1 if below else 0
                self._streak_max["memoryBelow"] = max(self._streak_max["memoryBelow"], self.streaks["memoryBelow"])
                if below and self.streaks["memoryBelow"] >= t["memory_sustained_samples"]:
                    reasons.append(self._reason("available_memory_sustained_below_minimum", m, avail, int(t["min_available_bytes"]), "bytes", "system available memory below the 6 GiB floor for consecutive samples", streak=self.streaks["memoryBelow"], requiredSamples=t["memory_sustained_samples"]))
                cpu = m["systemCpuPercent"]
                over = cpu is not None and cpu > t["system_cpu_abort_percent"]
                self.streaks["systemCpuOver"] = self.streaks["systemCpuOver"] + 1 if over else 0
                self._streak_max["systemCpuOver"] = max(self._streak_max["systemCpuOver"], self.streaks["systemCpuOver"])
                if over and self.streaks["systemCpuOver"] >= t["cpu_sustained_samples"]:
                    reasons.append(self._reason("system_cpu_sustained_over_threshold", m, cpu, float(t["system_cpu_abort_percent"]), "percent_whole_machine", "whole-machine CPU above 80% for consecutive monitor samples", streak=self.streaks["systemCpuOver"], requiredSamples=t["cpu_sustained_samples"]))
                taskcpu = m["ownedCpuWholeMachinePercent"]
                over_task = taskcpu is not None and taskcpu > t["task_cpu_budget_whole_machine_percent"]
                self.streaks["taskCpuOver"] = self.streaks["taskCpuOver"] + 1 if over_task else 0
                self._streak_max["taskCpuOver"] = max(self._streak_max["taskCpuOver"], self.streaks["taskCpuOver"])
                if over_task and self.streaks["taskCpuOver"] >= t["task_cpu_sustained_samples"]:
                    reasons.append(self._reason("task_cpu_sustained_over_budget", m, taskcpu, float(t["task_cpu_budget_whole_machine_percent"]), "percent_whole_machine_owned", "owned CPU above the round whole-machine budget for consecutive samples", streak=self.streaks["taskCpuOver"], requiredSamples=t["task_cpu_sustained_samples"]))
                rss = m["ownedRssSumBytes"]; share = m["ownedRssShareOfPhysical"]
                if rss is not None and rss > t["max_owned_rss_bytes"]:
                    reasons.append(self._reason("owned_rss_over_round_budget", m, rss, int(t["max_owned_rss_bytes"]), "bytes_owned_working_set_sum", "round-owned process working-set sum above hard cap"))
                if share is not None and share > t["max_owned_rss_share_of_physical"]:
                    reasons.append(self._reason("owned_rss_over_physical_share", m, share, float(t["max_owned_rss_share_of_physical"]), "fraction_of_physical", "round-owned working-set sum above physical share hard cap"))
                # Sampling lateness is diagnostic only. It can be produced by observer /
                # automation scheduling and must not alone masquerade as resource pressure.
                # Severe pressure is represented by hard numeric memory/CPU/owned caps
                # already evaluated above; genuine concurrent allocation peaks are caught
                # by sustained RAM/CPU/owned limits. Never emit a synthetic abort from lag alone.
                late = m["lateByMs"]; lag_limit_ms = 1000.0 * float(t["contention_lag_ratio"]) * self.interval_s
                late_over = late is not None and late > lag_limit_ms
                self.streaks["late"] = self.streaks["late"] + 1 if late_over else 0
                self._streak_max["late"] = max(self._streak_max["late"], self.streaks["late"])
                if late_over and len(self.lag_advisories) < 64:
                    # Diagnostic-only; unlike MonitorThread's per-episode threshold,
                    # preserving the diagnostic after consecutive lateness has no stop effect.
                    self.lag_advisories.append({"seq": m.get("seq"), "elapsedS": m.get("elapsedS"), "lateByMs": late, "limitMs": round(lag_limit_ms, 3), "streak": self.streaks["late"], "action": "diagnostic-only-no-abort"})
                if reasons and not self.aborted:
                    self.aborted = True; self.outcome = INVALID; self.phase = "aborted"
                    self.invalid_attempt = True
                    self.abort_reasons = reasons
                    self._should_stop.clear()
            except Exception as ex:
                # A broken guard is fail-closed for the active round, not silently ignored.
                if not self.aborted:
                    self.aborted = True; self.outcome = INVALID; self.phase = "aborted"
                    self.invalid_attempt = True
                    self.abort_reasons = [{"code": "resource_guard_internal_error", "severity": "round-abort", "message": type(ex).__name__ + ": " + str(ex)}]
            return self._report_locked()

    def note_advisory(self, exceedance: Dict[str, Any]) -> None:
        """Record MonitorThread advisories; a one-sample or heuristic advisory is not itself a halt."""
        with self._lock:
            keep = ("code", "severity", "seq", "elapsed_s", "value", "threshold", "unit", "message", "recommend_halt")
            self.advisories.append({k: exceedance.get(k) for k in keep})

    def check_during_round(self) -> Dict[str, Any]:
        with self._lock:
            if self.aborted:
                report = self._report_locked()
            else:
                return self._report_locked()
        raise ResourceLimitAbort(report)

    checkpoint = check_during_round

    def _report_locked(self) -> Dict[str, Any]:
        invalid = self.invalid_attempt or self.outcome == INVALID
        return {"schema": "qio-phase4a3-resource-guard/v1", "phase": self.phase, "outcome": self.outcome,
                "sampleValid": not invalid and self.outcome in (VALID, "IN_PROGRESS"), "invalidSample": invalid,
                "invalidReason": INVALID if invalid else None, "aborted": self.aborted, "abortReasons": copy.deepcopy(self.abort_reasons),
                "thresholds": copy.deepcopy(self.thresholds), "startRequiredBytes": self.start_required_bytes, "startRequiredGiB": round(self.start_required_bytes / GIB, 4),
                "attempt": self.attempt, "samplesSeen": self.samples_seen, "latestSample": copy.deepcopy(self.latest_sample),
                "maxima": copy.deepcopy(self.maxima), "streaks": copy.deepcopy(self.streaks), "streakMaxima": copy.deepcopy(self._streak_max),
                "monitorAdvisories": list(self.advisories), "lagAdvisories": copy.deepcopy(self.lag_advisories),
                "lagDoesNotAloneAbort": True, "contentionPolicy": "Sampling lateness is recorded diagnostically; abort requires actual sustained/hard RAM, CPU or owned-process limits, never lag alone.",
                "preflight": copy.deepcopy(self.preflight), "recovery": copy.deepcopy(self.recovery),
                "ownedRegistered": [dict(v) for v in self._owned.values()], "leaseHeld": self._lease_nonce is not None,
                "finishedReason": self.finished_reason, "history": copy.deepcopy(self.history)}

    def report(self) -> Dict[str, Any]:
        with self._lock: return self._report_locked()

    # ------------------------------------------------------------------ admission / recovery
    def _get_system_sample(self) -> Dict[str, Any]:
        if self._sample_source is not None:
            return dict(self._sample_source())
        import psutil
        vm = psutil.virtual_memory()
        cpu = psutil.cpu_percent(None)
        self._preflight_seq = getattr(self, "_preflight_seq", 0) + 1
        return {"type": "system-condition-probe", "seq": self._preflight_seq, "interval_s": self.interval_s,
                "system": {"vm_total_bytes": vm.total, "vm_available_bytes": vm.available, "cpu_percent": cpu}, "owned": {}, "late_by_ms": 0.0, "flags": []}

    def _prime_default_cpu(self) -> None:
        if self._sample_source is not None or self._primed: return
        import psutil
        psutil.cpu_percent(None); psutil.virtual_memory(); self._primed = True

    def before_round(self) -> Dict[str, Any]:
        """Fail-closed admission: memory floor+startup reserve, CPU health, serial lease, cleanup."""
        with self._lock:
            if self.phase in ("measuring", "aborted", "closing", "recovering"):
                return self._report_locked()
            if self.phase not in ("idle", "recovered"):
                return self._report_locked()
            self._lease_reentry = True
        try:
            lease = self._acquire_lease()
        finally:
            with self._lock: self._lease_reentry = False
        if not lease.get("allowed"):
            with self._lock:
                self.phase = "start_blocked"; self.outcome = BLOCKED
                self.preflight = {"allowed": False, "reasons": [lease], "lease": lease}
                return self._report_locked()
        with self._lock:
            live = self._live_owned_locked()
            if live:
                self.phase = "start_blocked"; self.outcome = BLOCKED
                self.preflight = {"allowed": False, "reasons": [{"code": "owned_processes_not_cleaned_up"}], "liveOwned": live}
                self._release_lease()
                return self._report_locked()
        # A retry only starts after explicit recovery; never loop here.
        if self.attempt > 0 and self.phase == "recovered":
            self.history.append({"attempt": self.attempt, "outcome": self.outcome, "invalidSample": self.invalid_attempt, "abortReasons": copy.deepcopy(self.abort_reasons), "maxima": copy.deepcopy(self.maxima), "recovery": copy.deepcopy(self.recovery)})
        self._prime_default_cpu()
        samples = []; healthy = 0; cpu_streak = 0; reasons = []
        for i in range(int(self.thresholds["preflight_max_samples"])):
            self._sleeper(self.interval_s)
            try:
                raw = self._get_system_sample(); m = self._metrics(raw)
            except Exception as ex:
                reasons.append({"code": "preflight_sample_error", "message": type(ex).__name__ + ": " + str(ex)}); break
            samples.append(m)
            avail = m["availableBytes"]; cpu = m["systemCpuPercent"]
            if avail is None or cpu is None:
                reasons.append({"code": "preflight_metric_unavailable", "seq": m["seq"]}); healthy = 0; break
            if avail < self.start_required_bytes:
                healthy = 0
                reasons.append({"code": "start_blocked_available_below_floor_plus_reserve", "observed": avail, "threshold": self.start_required_bytes, "floorBytes": int(self.thresholds["min_available_bytes"]), "reserveBytes": int(self.thresholds["startup_reserve_bytes"]), "seq": m["seq"]});
                break
            over = cpu > self.thresholds["system_cpu_abort_percent"]
            cpu_streak = cpu_streak + 1 if over else 0
            if cpu_streak >= self.thresholds["cpu_sustained_samples"]:
                healthy = 0; reasons.append({"code": "start_blocked_system_cpu_sustained", "observed": cpu, "threshold": self.thresholds["system_cpu_abort_percent"], "streak": cpu_streak, "seq": m["seq"]}); break
            if over: healthy = 0
            else: healthy += 1
            if healthy >= self.thresholds["preflight_healthy_samples"]: break
        allowed = not reasons and healthy >= self.thresholds["preflight_healthy_samples"]
        with self._lock:
            self.preflight = {"allowed": allowed, "requiredHealthySamples": self.thresholds["preflight_healthy_samples"], "consecutiveHealthy": healthy, "requiredAvailableBytes": self.start_required_bytes, "memoryFloorBytes": int(self.thresholds["min_available_bytes"]), "startupReserveBytes": int(self.thresholds["startup_reserve_bytes"]), "reasons": reasons, "lease": lease, "samples": samples}
            if not allowed:
                self.attempt += 1  # refused admission counts as an attempt for cap/audit, but is NOT an invalid measured sample
                self.phase = "start_blocked"; self.outcome = BLOCKED; self._release_lease(); return self._report_locked()
            self.attempt += 1; self._admitted = True; self.samples_seen = 0; self.latest_sample = None; self.maxima = {}
            self.aborted = False; self.invalid_attempt = False; self.abort_reasons = []; self.outcome = "IN_PROGRESS"; self.phase = "measuring"
            self.streaks = {k: 0 for k in self.streaks}; self._streak_max = dict(self.streaks)
            self.recovery = None; self.advisories.clear(); self.lag_advisories = []; self.finished_reason = None
            return self._report_locked()

    def wait_until_recovered(self) -> Dict[str, Any]:
        """Stop-and-wait recovery: 3 consecutive healthy samples, capped at 30 s / 76 samples.

        Call only after shutdown_owned_processes(). A previously released lease is
        reacquired before polling so an unrelated active round cannot overlap.
        """
        with self._lock:
            if self.phase not in ("complete", "start_blocked", "recovery_unavailable"):
                return self._report_locked()
            if self.outcome not in (INVALID, BLOCKED, UNVERIFIED, "RECOVERED_READY_NOT_MEASURED"):
                return self._report_locked()
            self._lease_reentry = True
        try:
            lease = self._acquire_lease()
        finally:
            with self._lock: self._lease_reentry = False
        if not lease.get("allowed"):
            with self._lock:
                self.phase = "recovery_unavailable"; self.outcome = UNVERIFIED
                self.recovery = {"allowed": False, "reason": "another_guarded_round_active", "lease": lease}
                return self._report_locked()
        with self._lock:
            live = self._live_owned_locked()
            if live:
                self.phase = "recovery_blocked_owned_processes"; self.outcome = UNVERIFIED
                self.recovery = {"allowed": False, "reason": "owned_processes_not_cleaned_up", "liveOwned": live}
                return self._report_locked()
            self.phase = "recovering"
        self._prime_default_cpu()
        max_s = float(self.thresholds["max_recovery_wait_s"])
        max_samples = max(1, int(math.ceil(max_s / self.interval_s)) + 1)
        required = int(self.thresholds["recovery_healthy_samples"])
        healthy = 0; samples = []
        for i in range(max_samples):
            self._sleeper(self.interval_s)
            try:
                raw = self._get_system_sample(); m = self._metrics(raw)
            except Exception as ex:
                m = {"error": type(ex).__name__ + ": " + str(ex)}
                # Fail closed if monitoring itself breaks during the observation window.
            samples.append(m); avail = m.get("availableBytes"); cpu = m.get("systemCpuPercent")
            ok = avail is not None and cpu is not None and avail >= self.start_required_bytes and cpu <= self.thresholds["system_cpu_abort_percent"]
            healthy = healthy + 1 if ok else 0
            if healthy >= required: break
        allowed = healthy >= required
        with self._lock:
            self.recovery = {"allowed": allowed, "reason": None if allowed else "recovery_timeout_or_not_sustained", "requiredHealthySamples": required, "consecutiveHealthy": healthy, "samplesPolled": len(samples), "maxWaitS": max_s, "maxSamples": max_samples, "requiredAvailableBytes": self.start_required_bytes, "latest": samples[-1] if samples else None, "retryLimitHint": "one retry only for the affected necessary scenario; no infinite retry"}
            if allowed:
                self.phase = "recovered"; self.outcome = "RECOVERED_READY_NOT_MEASURED"
            else:
                self.phase = "recovery_unavailable"; self.outcome = UNVERIFIED
            self.latest_recovery_samples = samples[-8:]
            return self._report_locked()

    def end_attempt(self, error: Optional[str] = None) -> Dict[str, Any]:
        """Finish one round attempt; an invalid resource sample never becomes normal."""
        with self._lock:
            if self.aborted or self.invalid_attempt or self.outcome == INVALID:
                self.aborted = True; self.invalid_attempt = True; self.outcome = INVALID; self.phase = "aborted"
            elif self.outcome in ("IN_PROGRESS", "NOT_STARTED"):
                if error: self.outcome = "INVALID_OTHER_ERROR"; self.phase = "failed"
                else: self.outcome = VALID; self.phase = "measured"
            elif self.outcome == VALID:
                self.phase = "measured"
            self.finished_reason = "error" if error else (INVALID if self.outcome == INVALID else "round_complete")
            return self._report_locked()

    def finish(self, error: Optional[str] = None) -> Dict[str, Any]:
        """Finalize attempt and always release this guard lease. Invalid outcome stays INVALID."""
        self.end_attempt(error=error)
        with self._lock:
            if self.outcome in (VALID, INVALID, "INVALID_OTHER_ERROR") and self.phase in ("measuring", "aborted", "closing", "recovered", "recovery_unavailable"):
                self.phase = "complete"
            elif self.outcome == BLOCKED:
                self.phase = "start_blocked"
            self._admitted = False
            self._release_lease()
            return self._report_locked()

    def attach_monitor(self, monitor: Any) -> Any:
        """Attach this guard to the already-created MonitorThread; no second sampler."""
        monitor.on_sample = self.observe
        monitor.on_exceedance = self.note_advisory
        return monitor


class GuardedPage:
    """Thin sync Playwright proxy that checks the resource guard on wait slices.

    No state machine or product function is replaced. Mouse/keyboard stay real
    Playwright/CDP inputs. Python-level evaluate calls are bracketed by checkpoints.
    For guarded waits use polling slices rather than one long blocking Promise.
    """
    def __init__(self, page: Any, guard: ResourceGuard, slice_ms: int = 100) -> None:
        self._page = page; self._guard = guard; self._slice_ms = int(slice_ms)
    def __getattr__(self, name: str) -> Any: return getattr(self._page, name)
    def wait_for_timeout(self, ms: float) -> None:
        self._guard.check_during_round()
        deadline = time.monotonic() + max(0.0, float(ms)) / 1000.0
        if float(ms) <= self._slice_ms:
            self._page.wait_for_timeout(max(0, float(ms)))
            self._guard.check_during_round()
            return
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0: return
            self._guard.check_during_round()
            # Interrupt sleep at the next resource checkpoint rather than
            # waiting for a long round-level timeout/file review.
            try:
                self._page.wait_for_timeout(max(1, min(self._slice_ms, int(math.ceil(remaining * 1000)))))
            except Exception:
                self._guard.check_during_round()
                raise
            self._guard.check_during_round()
    def evaluate(self, expression: str, arg: Any = None) -> Any:
        self._guard.check_during_round()
        try:
            result = self._page.evaluate(expression, arg) if arg is not None else self._page.evaluate(expression)
        except Exception:
            self._guard.check_during_round()
            raise
        self._guard.check_during_round()
        return result
    def wait_for_function(self, expression: str, arg: Any = None, timeout: Optional[float] = None, polling: Any = None) -> Any:
        deadline = time.monotonic() + (float(timeout) if timeout is not None else 30000.0) / 1000.0
        while True:
            self._guard.check_during_round()
            try:
                val = self._page.evaluate(expression, arg) if arg is not None else self._page.evaluate(expression)
            except Exception:
                self._guard.check_during_round()
                raise
            if val: return val
            if time.monotonic() >= deadline: raise TimeoutError("guarded wait_for_function timed out")
            self._page.wait_for_timeout(min(50, self._slice_ms))
            self._guard.check_during_round()


def archive_invalid_attempt(out_dir: Any, label: str) -> Optional[str]:
    """Keep an aborted formal attempt separate so its performance data cannot enter normal stats."""
    import shutil
    src = Path(out_dir).resolve()
    # A separate invalid directory prevents r*/ globs of normal statistics from seeing it.
    invalid_root = src.parents[1] / "invalid-resource-limit" / src.parent.name / (src.name + "-" + label)
    if invalid_root.exists():
        invalid_root = invalid_root.with_name(invalid_root.name + "-" + uuid.uuid4().hex[:6])
    if not src.exists():
        return None
    invalid_root.parent.mkdir(parents=True, exist_ok=True)
    # Move, not copy: aborted attempts must not remain discoverable in normal r*/ paths.
    shutil.move(str(src), str(invalid_root))
    return str(invalid_root)
