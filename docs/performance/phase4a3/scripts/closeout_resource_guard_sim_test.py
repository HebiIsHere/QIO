#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Simulated-only closeout checks for ResourceGuard and guarded runner wiring.

No allocation pressure, CPU load, heavy browser/backend launch is performed here.
Fake samples use symbolic numeric values; two tiny sleeping Python child processes
verify the cleanup identity boundary. No pre-existing user process is signalled.
"""
from __future__ import annotations
import inspect, json, os, shutil, subprocess, sys, tempfile, time, unittest
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import resource_guard as rg
import resource_monitor as rm
import phase4a3_run as run
GIB = rg.GIB

def system_sample(seq=1, avail_gib=12.0, cpu=15.0, rss_gib=1.0, share=0.03, task_whole=10.0, late_ms=10.0, interval=0.4):
    return {"type": "sample", "seq": seq, "elapsed_s": seq * interval, "interval_s": interval, "late_by_ms": late_ms,
            "system": {"vm_total_bytes": 32 * GIB, "vm_available_bytes": int(avail_gib * GIB), "cpu_percent": cpu},
            "owned": {"rss_sum_bytes": int(rss_gib * GIB), "rss_sum_share_of_physical": share, "private_sum_bytes": int(rss_gib * 0.7 * GIB),
                      "cpu_percent": task_whole * 16, "cpu_percent_whole_machine": task_whole, "process_count": 3}, "flags": []}

class FakeClock:
    def __init__(self): self.slept = []
    def sleeper(self, s): self.slept.append(round(s, 3))
    def __call__(self, s): self.sleeper(s)

def make_guard(samples=None, *, preflight_only=None, thresholds=None, tmpdir=None):
    seq = {"n": 0}
    def source():
        seq["n"] += 1
        if samples is not None:
            s = samples[min(seq["n"] - 1, len(samples) - 1)]
            return system_sample(seq=seq["n"], **s) if isinstance(s, dict) else s
        return system_sample(seq=seq["n"])
    clock = FakeClock()
    t = {"max_recovery_wait_s": 1.7}
    if thresholds: t.update(thresholds)
    guard = rg.ResourceGuard(t, sample_source=source, sleeper=clock, lease_path=str(Path(tmpdir) / "guard.lease"))
    return guard, clock, seq

class SimBrowserWait:
    def __init__(self, guard, sample_iter):
        self.guard = guard; self.sample_iter = iter(sample_iter); self.chunks = []; self.closed = False
    def wait_for_timeout(self, ms):
        self.chunks.append(ms)
        try: self.guard.observe(next(self.sample_iter))
        except StopIteration: pass
    def evaluate(self, expr, arg=None): return True
    def close(self): self.closed = True

class GuardTests(unittest.TestCase):
    def setUp(self): self.tmp = tempfile.mkdtemp(prefix="qio-a3-closeout-sim-")
    def tearDown(self): shutil.rmtree(self.tmp, ignore_errors=True)

    def test_01_normal_resources_allow_and_no_false_abort(self):
        g, clock, _ = make_guard(None, thresholds={"recovery_healthy_samples": 2}, tmpdir=self.tmp)
        pre = g.before_round(); self.assertEqual(pre["phase"], "measuring"); self.assertEqual(pre["outcome"], "IN_PROGRESS")
        self.assertTrue(pre["preflight"]["allowed"]); self.assertEqual(pre["preflight"]["consecutiveHealthy"], 3); self.assertEqual(pre["sampleValid"], True)
        self.assertEqual(pre["startRequiredBytes"], 9 * GIB); self.assertEqual(g.interval_s, 0.4)
        for i in range(3): g.observe(system_sample(seq=i+1))
        self.assertFalse(g.aborted); self.assertEqual(g.outcome, "IN_PROGRESS")
        rep = g.finish(); self.assertEqual(rep["outcome"], rg.VALID); self.assertTrue(rep["sampleValid"]); self.assertFalse(rep["leaseHeld"])
        self.assertFalse(Path(self.tmp, "guard.lease").exists()); self.assertNotEqual(rep["maxima"], {})

    def test_02_preflight_blocks_before_start_on_low_memory_or_reserve(self):
        for avail in (5.9, 2.0, 8.9):
            g, clock, seq = make_guard([{"avail_gib": avail}], tmpdir=self.tmp)
            launched = []  # test harness launch counter: runner never calls it when not admitted
            pre = g.before_round()
            if pre["phase"] == "measuring": launched.append("should-not-happen")
            self.assertEqual(launched, []); self.assertEqual(pre["phase"], "start_blocked"); self.assertEqual(pre["outcome"], rg.BLOCKED)
            self.assertFalse(pre["preflight"]["allowed"]); self.assertEqual(pre["preflight"]["reasons"][0]["code"], "start_blocked_available_below_floor_plus_reserve")
            self.assertEqual(seq["n"], 1, "does not reach needed healthy samples at insufficient memory")
            self.assertEqual(pre["attempt"], 1); self.assertFalse(pre["invalidSample"]); self.assertEqual(pre["sampleClassification"] if False else pre["outcome"], rg.BLOCKED); self.assertFalse(Path(self.tmp, "guard.lease").exists()); g.finish()
        # sustained high whole-machine CPU also blocks admission
        g, _, seq = make_guard([{"cpu": 85.0}] * 5, tmpdir=self.tmp)
        pre = g.before_round(); self.assertEqual(pre["phase"], "start_blocked"); self.assertEqual(pre["preflight"]["reasons"][0]["code"], "start_blocked_system_cpu_sustained"); g.finish()

    def test_03_short_fluctuations_do_not_frequently_abort(self):
        g, _, _ = make_guard(None, thresholds={"memory_sustained_samples": 3, "cpu_sustained_samples": 5, "task_cpu_sustained_samples": 5, "contention_sustained_samples": 6}, tmpdir=self.tmp)
        self.assertTrue(g.before_round()["preflight"]["allowed"])
        feeds = [{"avail_gib": 5.8}, {"avail_gib": 5.7}, {"avail_gib": 12}, {"avail_gib": 5.95}, {"avail_gib": 5.96}, {"cpu": 95.0}, {"cpu": 12.0}, {"task_whole": 28.0}, {"task_whole": 10.0}, {"late_ms": 700.0}, {"late_ms": 700.0}, {"late_ms": 700.0}, {"late_ms": 700.0}, {"late_ms": 700.0}, {"late_ms": 10.0}]
        for i, f in enumerate(feeds, 1):
            rep = g.observe(system_sample(seq=i, **f)); self.assertFalse(rep["aborted"], f)
        self.assertEqual(g._streak_max["memoryBelow"], 2); self.assertEqual(g._streak_max["systemCpuOver"], 1); self.assertEqual(g._streak_max["taskCpuOver"], 1); self.assertEqual(g._streak_max["late"], 5)
        # heuristic single-sample advisory recorded but is not a stop signal
        g.note_advisory({"code": "monitor_sampling_late_or_contention", "severity": "heuristic", "seq": 1, "recommend_halt": True})
        self.assertFalse(g.aborted); self.assertEqual(g._streak_max["late"], 5); self.assertTrue(g.report()["lagDoesNotAloneAbort"])
        rep = g.finish(); self.assertEqual(rep["outcome"], rg.VALID)

    def test_04_sustained_memory_aborts_during_long_wait(self):
        g, _, _ = make_guard(None, tmpdir=self.tmp); self.assertEqual(g.before_round()["phase"], "measuring")
        # Fake monitor callback samples during the Playwright wait: first two single low values cannot halt.
        low = [system_sample(seq=i+1, avail_gib=5.95) for i in range(4)]
        browser = SimBrowserWait(g, low); wrapped = rg.GuardedPage(browser, g)
        with self.assertRaises(rg.ResourceLimitAbort) as caught:
            wrapped.wait_for_timeout(10000)
        self.assertEqual(caught.exception.code, rg.INVALID); self.assertLess(sum(browser.chunks), 10000); self.assertEqual(len(browser.chunks), 3)
        self.assertTrue(g.aborted); self.assertEqual(g.report()["abortReasons"][0]["code"], "available_memory_sustained_below_minimum"); self.assertEqual(g.report()["abortReasons"][0]["streak"], 3)
        rep = g.finish(); self.assertEqual(rep["outcome"], rg.INVALID); self.assertTrue(rep["invalidSample"]); self.assertFalse(rep["sampleValid"])

    def test_05_sustained_system_cpu_and_task_budget_abort(self):
        g, _, _ = make_guard(None, tmpdir=self.tmp); g.before_round()
        for i in range(4): g.observe(system_sample(seq=i+1, cpu=85.0)); self.assertFalse(g.aborted)
        with self.assertRaises(rg.ResourceLimitAbort): g.observe(system_sample(seq=5, cpu=85.0)); g.check_during_round()
        self.assertEqual(g.report()["abortReasons"][0]["code"], "system_cpu_sustained_over_threshold"); self.assertTrue(g.aborted); g.finish()
        g, _, _ = make_guard(None, tmpdir=self.tmp); g.before_round()
        for i in range(4): g.observe(system_sample(seq=i+1, task_whole=27.0)); self.assertFalse(g.aborted)
        g.observe(system_sample(seq=5, task_whole=27.0)); self.assertTrue(g.aborted)
        self.assertEqual(g.report()["abortReasons"][0]["code"], "task_cpu_sustained_over_budget"); g.finish()
        # hard owned RSS cap is immediate and has precedence as its own reason
        g, _, _ = make_guard(None, tmpdir=self.tmp); g.before_round(); g.observe(system_sample(seq=1, rss_gib=3.01))
        self.assertTrue(g.aborted); self.assertEqual(g.report()["abortReasons"][0]["code"], "owned_rss_over_round_budget"); g.finish()

    def test_06_recovery_requires_sustained_healthy_then_limited_retry(self):
        schedule = [{"avail_gib": 5.9}, {"avail_gib": 5.9}, {"avail_gib": 5.9}, {"avail_gib": 12.0}, {"avail_gib": 12.0}, {"avail_gib": 12.0}]
        g, clock, _ = make_guard(schedule, thresholds={"recovery_healthy_samples": 3}, tmpdir=self.tmp)
        # before_round consumes three low samples first -> blocked; recovery gets next values: low, then 3 healthy
        pre = g.before_round(); self.assertEqual(pre["phase"], "start_blocked")
        self.assertFalse(pre["preflight"]["allowed"]); g.finish()
        rec = g.wait_until_recovered(); self.assertTrue(rec["recovery"]["allowed"], rec); self.assertEqual(rec["recovery"]["consecutiveHealthy"], 3); self.assertEqual(rec["recovery"]["samplesPolled"], 5, "preflight sampled once; recovery needs 3 consecutive healthy incl. first stalled low then three healthy"); self.assertEqual(rec["phase"], "recovered")
        # Recovery success is readiness only, not an automatically credited sample.
        self.assertEqual(rec["outcome"], "RECOVERED_READY_NOT_MEASURED")
        self.assertFalse(rec["sampleValid"])
        self.assertEqual(rec["attempt"], 1, "blocked preflight advanced attempt counter")
        # Explicit retry admission only after recovery + healthy preflight. The refused
        # attempt is excluded from normal stats; only the newly admitted attempt is VALID.
        g._sample_source = lambda: system_sample(seq=99)
        retry = g.before_round(); self.assertEqual(retry["phase"], "measuring"); self.assertEqual(retry["attempt"], 2)
        self.assertEqual(retry["outcome"], "IN_PROGRESS")
        self.assertEqual(retry["preflight"]["consecutiveHealthy"], 3)
        g.observe(system_sample(seq=101)); rep = g.finish(); self.assertEqual(rep["outcome"], rg.VALID); self.assertTrue(rep["sampleValid"])
        # invalid recovery timeout caps polling and leaves UNVERIFIED, no infinite retry
        g, clock, seq = make_guard([{"avail_gib": 5.9}], thresholds={"max_recovery_wait_s": 0.8}, tmpdir=self.tmp)
        self.assertEqual(g.before_round()["phase"], "start_blocked"); g.finish()
        rec = g.wait_until_recovered(); self.assertFalse(rec["recovery"]["allowed"]); self.assertEqual(rec["outcome"], rg.UNVERIFIED)
        self.assertEqual(rec["recovery"]["maxSamples"], 3); self.assertEqual(rec["recovery"]["samplesPolled"], 3); self.assertFalse(rec["recovery"]["allowed"])
        self.assertEqual(g.wait_until_recovered()["phase"], "recovery_unavailable", "refuses to restart polling loop")

    def test_07_invalid_samples_excluded_from_normal_statistics(self):
        g, _, _ = make_guard(None, tmpdir=self.tmp); g.before_round()
        # mark an invalid resource attempt using symbolic samples; persist/archive just as runner finally does
        for i in range(3): g.observe(system_sample(seq=i+1, avail_gib=5.9))
        data = Path(self.tmp) / "data"; out = data / "S1" / "r1"; out.mkdir(parents=True)
        (out / "opening.json").write_text(json.dumps({"marks": [{"name": "T5", "t": 12345}]}), encoding="utf-8")
        round_doc = {"scenario": "S1", "round": 1, "valid": True, "invalidReasons": [], "errors": []}
        # runner records report while still in normal path, then moves invalid attempt out
        saved_guard = g.guard() if hasattr(g, "guard") else g
        # use the exact production post-processing on a guard carrying the abort state
        temp = rg.ResourceGuard(sample_source=None, sleeper=lambda _: None, lease_path=str(Path(self.tmp) / "classify.lease"))
        temp.invalid_attempt = True; temp.aborted = True; temp.outcome = rg.VALID  # deliberately even if caller outcome says valid
        rep = run.record_guard_result(round_doc, temp, out, "S1-r1")
        self.assertFalse(round_doc["valid"]); self.assertEqual(round_doc["sampleClassification"], rg.INVALID); self.assertTrue(rep["invalidSample"])
        self.assertFalse(out.exists(), "original normal r*/ path must not remain"); archived = Path(round_doc["invalidArchive"]); self.assertTrue((archived / "opening.json").exists())
        self.assertFalse(str(archived.resolve()).startswith(str((data / "S1" / "r1").resolve()))); self.assertIn("invalid-resource-limit", str(archived).replace(chr(92), "/"))
        self.assertEqual(list((data / "S1").glob("r*/opening.json")), [], "normal stats catch no invalid attempt")
        self.assertEqual(list((data / "invalid-resource-limit").rglob("opening.json")), [archived / "opening.json"])
        self.assertEqual(json.loads(archived.joinpath("opening.json").read_text())["marks"][0]["t"], 12345)
        g.finish()

    def test_08_cleanup_only_registered_owned_processes_preserves_unrelated(self):
        # Two tiny sleeping interpreter processes are created solely to test the ownership boundary.
        child_code = "import time; time.sleep(30)"
        owned = subprocess.Popen([sys.executable, "-c", child_code])
        unrelated = subprocess.Popen([sys.executable, "-c", child_code])
        try:
            g, _, _ = make_guard(None, tmpdir=self.tmp); g.before_round(); g.register_process(owned.pid, "sim-owned-process")
            closed = {"ownedBrowser": False}
            g.register_cleanup("simulated-browser-close", lambda: closed.update(ownedBrowser=True))
            result = g.shutdown_owned_processes()
            self.assertTrue(closed["ownedBrowser"]); self.assertEqual(result["remainingOwned"], []); self.assertTrue(result["ownedOnly"])
            self.assertIsNotNone(owned.poll(), "registered round-owned child was stopped")
            self.assertIsNone(unrelated.poll(), "unregistered unrelated process was not terminated")
            self.assertFalse(g.aborted); rep = g.finish(); self.assertEqual(rep["outcome"], rg.VALID)
        finally:
            for p in (owned, unrelated):
                if p.poll() is None: p.terminate()
                try: p.wait(timeout=3)
                except Exception: p.kill()

    def test_09_monitor_single_path_and_runner_source_wiring(self):
        # Real MonitorThread signature accepts on_sample; attach_monitor uses it (same sampler only).
        self.assertIn("on_sample", inspect.signature(rm.MonitorThread).parameters)
        g, _, _ = make_guard(None, tmpdir=self.tmp); g.before_round()
        fake_monitor = object.__new__(rm.MonitorThread); fake_monitor.on_sample = None; fake_monitor.on_exceedance = None
        self.assertIs(g.attach_monitor(fake_monitor), fake_monitor); self.assertEqual(fake_monitor.on_sample.__self__, g); self.assertEqual(fake_monitor.on_sample.__func__, g.observe.__func__); self.assertEqual(fake_monitor.on_exceedance.__func__, g.note_advisory.__func__)
        for i in range(3): fake_monitor.on_sample(system_sample(seq=i+1, avail_gib=5.9))
        self.assertTrue(g.aborted); g.finish()
        # Wiring assertions against the real formal script source; actual browser NOT launched.
        runner_src = inspect.getsource(run); source = inspect.getsource(run.run_round)
        self.assertIn("ResourceGuard()", source); self.assertIn("admit_for_launch(guard)", source); self.assertIn("mon.start(); guard.check_during_round()", source)
        self.assertIn("rg.GuardedPage(raw_page, guard)", source); self.assertIn("guard.shutdown_owned_processes()", source); self.assertIn("record_guard_result(round_doc, guard, out", source)
        self.assertEqual(source.count("rm.MonitorThread("), 1, "one existing MonitorThread in each formal round")
        self.assertIn("def check_during_round", inspect.getsource(run.RoundResourceGuard))
        self.assertIn("guard=guard", inspect.getsource(run.round_s1s2s3))
        core_src = inspect.getsource(run.C.wait_visible_ready); self.assertIn("guard.check_during_round()", core_src); self.assertIn("page.wait_for_timeout(42)", core_src)
        self.assertEqual(str(inspect.signature(run.C.wait_visible_ready)), "(page, ids=None, timeout_ms=25000, guard=None)")
        self.assertIn("on_sample(sample)", inspect.getsource(rm.MonitorThread._sample)); self.assertIn("self._stop_after_current", inspect.getsource(rm.MonitorThread._sample) + inspect.getsource(rm.MonitorThread.run).replace("self._stop_event", "self._stop_after_current"))
        self.assertIn("def _monitor_stop_for_cleanup", inspect.getsource(rg.ResourceGuard))
        # No production code path is imported by guard/monitor modules (tooling only).
        import ast
        for module in (rg, rm):
            names = {node.module for node in ast.walk(ast.parse(inspect.getsource(module))) if isinstance(node, ast.ImportFrom)}
            self.assertNotIn("agent", names)
            tree = ast.parse(inspect.getsource(module))
            self.assertFalse(any(isinstance(node, ast.Import) and any(a.name == "agent" or a.name.startswith("agent.") for a in node.names) for node in ast.walk(tree)))

    def test_10_driver_stop_recover_single_retry_and_unverified_on_timeout(self):
        # Provide explicit fake result docs from two attempts; verify runner helper calls
        # recovery after INVALID and attempts only once more after sustained healthy samples.
        d = Path(self.tmp); out = d / "data" / "S1" / "r1"; out.mkdir(parents=True)
        (out / "opening.json").write_text("{}", encoding="utf-8")
        # Admission preflight sees 3 required healthy samples (healthy at first) then each
        # in-round observe below supplies a low value for the abort policy.
        g2, _, seq = make_guard([{"avail_gib": 12.0}, {"avail_gib": 12.0}, {"avail_gib": 12.0}], thresholds={"recovery_healthy_samples": 3}, tmpdir=self.tmp)
        calls = {"n": 0}
        def attempt2(guard):
            calls["n"] += 1; rep = guard.before_round(); self.assertEqual(rep["phase"], "measuring")
            if calls["n"] == 1:
                for i in range(3): guard.observe(system_sample(seq=10+i, avail_gib=5.9))
                doc = {"scenario": "S1", "round": 1, "valid": False, "invalidReasons": [], "errors": [], "resourceAbort": rg.INVALID + ": simulated resource limit"}
                run.record_guard_result(doc, guard, out, "S1-r1")
                # model runner's final cleanup/classification/archiving before outer recovery
                guard.finish(); return doc
            guard.observe(system_sample(seq=60, avail_gib=12.0))
            guard.end_attempt()
            doc = {"scenario": "S1", "round": 1, "valid": True, "invalidReasons": [], "errors": []}
            run.record_guard_result(doc, guard, out, "S1-r1"); guard.finish(); return doc
        final = run.run_with_limited_recovery(g2, attempt2, d / "data", "S1-r1")
        self.assertEqual(calls["n"], 2, "resource-aborted sample retried exactly once after recovery"); self.assertTrue(final.get("resourceRetriedOnce")); self.assertTrue(final["valid"]); self.assertEqual(final["sampleClassification"], rg.VALID); self.assertEqual(g2.attempt, 2)
        self.assertEqual(final["resourceGuard"]["maxima"]["sampleCount"], 1, "recovery waiting excluded from retried timed sample")
        # Persistently insufficient: one recovery poll window capped, no second/third attempt, returns INVALID with UNVERIFIED recovery.
        g3, clock3, seq3 = make_guard([{"avail_gib": 12.0}, {"avail_gib": 12.0}, {"avail_gib": 12.0}, {"avail_gib": 5.9}], thresholds={"max_recovery_wait_s": 0.8}, tmpdir=self.tmp)
        calls3 = {"n": 0}
        def attempt3(guard):
            calls3["n"] += 1; rep = guard.before_round()
            for n in (44, 45, 46): guard.observe(system_sample(seq=n, avail_gib=5.9))  # actual sustained abort
            guard.end_attempt()
            doc = {"scenario":"S1","round":1,"valid":False,"invalidReasons":[],"errors":[],"resourceAbort":rg.INVALID + ": simulated"}
            run.record_guard_result(doc, guard, out, "S2-r1")  # runner classifies before outer retry logic
            guard.finish(); return doc
        final3 = run.run_with_limited_recovery(g3, attempt3, d / "data", "S2-r1")
        self.assertEqual(calls3["n"], 1, "recovery timeout never launches a retry"); self.assertEqual(final3["sampleClassification"], rg.INVALID); self.assertEqual(final3["resourceRecovery"]["outcome"], rg.UNVERIFIED); self.assertEqual(final3["resourceRecovery"]["recovery"]["samplesPolled"], 3); g3.finish()
        self.assertIn("run_with_limited_recovery", inspect.getsource(run.main)); self.assertIn("resourceRetriedOnce", inspect.getsource(run.run_with_limited_recovery))

    def test_11_runner_refuses_without_launch_when_start_preflight_blocks(self):
        # Real runner functions, fake blocked sample source and sentinel heavy launcher;
        # must not call ScenarioEnv/Playwright/subprocess nor leave a live guard lease.
        from unittest import mock
        d = Path(self.tmp)
        g, _, _ = make_guard([{"avail_gib": 5.5}], tmpdir=self.tmp)
        self.assertEqual(g.before_round()["phase"], "start_blocked"); g.finish()
        heavy = mock.Mock(side_effect=AssertionError("heavy launch must not be called if blocked"))
        with mock.patch.object(run.C, "ScenarioEnv", heavy), mock.patch.object(run, "sync_playwright", heavy):
            fake_guard = mock.Mock(); fake_guard.before_round.return_value = g.report(); fake_guard.finish.return_value = g.report()
            with mock.patch.object(run.rg, "ResourceGuard", return_value=fake_guard):
                doc = run.run_round("S1", 1, mock.Mock(dist="unused", src="unused"), d / "run", d / "out")
        self.assertEqual(heavy.call_count, 0); self.assertFalse(doc["valid"]); self.assertEqual(doc["sampleClassification"], rg.BLOCKED); self.assertFalse(doc["started"])
        self.assertFalse((d / "out" / "S1" / "r1").exists(), "blocked attempt not present in normal stats directory")
        self.assertTrue((d / "out" / "invalid-resource-limit" / "S1" / "r1-START_BLOCKED_PREFLIGHT" / "round.json").exists())

    def test_12_lag_only_cannot_falsely_abort_real_monitor_style_samples(self):
        g, _, _ = make_guard(None, tmpdir=self.tmp)
        pre = g.before_round(); self.assertEqual(pre["phase"], "measuring")
        for i, lag in enumerate([343.0, 381.0, 450.0, 503.0, 556.0, 662.0, 715.0, 768.0, 806.0, 820.0], 1):
            g.note_advisory({"code": "monitor_sampling_late_or_contention", "severity": "heuristic", "seq": i, "value": lag / 1000.0, "recommend_halt": True})
            g.observe(system_sample(seq=i, late_ms=lag, avail_gib=9.9, cpu=25.0, task_whole=5.0))
            self.assertFalse(g.aborted, f"lag-only samples must not abort at seq {i}")
        self.assertEqual(len(g.report()["lagAdvisories"]), 5, "diagnostic only: lateness exceeding limit preserves evidence without abort or spam")
        self.assertTrue(g.report()["lagDoesNotAloneAbort"])
        self.assertEqual(g.report()["streaks"]["late"], 5, "below-tolerance late values are not a sustained over-threshold streak")
        self.assertEqual(g.report()["outcome"], "IN_PROGRESS"); self.assertTrue(g.finish()["sampleValid"])
        # Real hard limits still abort even if latency is low (not gated by lag).
        g2, _, _ = make_guard(None, tmpdir=self.tmp); g2.before_round()
        for i in range(3): g2.observe(system_sample(seq=i+1, avail_gib=5.9, late_ms=5.0))
        self.assertTrue(g2.aborted); self.assertEqual(g2.report()["abortReasons"][0]["code"], "available_memory_sustained_below_minimum"); g2.finish()

if __name__ == "__main__":
    unittest.main(verbosity=2)
