# -*- coding: utf-8 -*-
"""Focused unit tests for short-check pure logic (deadline, success counting, verdict)."""
import unittest
import phase3b_f_lightweight_logic as L


class ShortCheckLogicTests(unittest.TestCase):
    def test_deadline_is_monotonic_not_operation_quota(self):
        clock = [100.0]
        win = L.ShortCheckWindow(180, lambda: clock[0], started_at=100.0)
        def step(i):
            clock[0] += 40.0
            return i
        def sleep(ms):
            clock[0] += ms / 1000.0
        out = L.run_timed_loop(win, step_fn=step, sleep_fn=sleep, gap_s=0.4, max_steps=100000)
        self.assertTrue(out["deadlineReached"])
        self.assertEqual(out["exitReason"], "deadline")
        self.assertGreaterEqual(out["elapsedSec"], 180.0)
        self.assertLess(out["stepsCompleted"], 10)  # steps take time; there is no count goal
        self.assertTrue(L.ShortCheckWindow(180, lambda: 100.0, started_at=100.0).should_start(0.0))
        self.assertFalse(L.ShortCheckWindow(180, lambda: 280.0, started_at=100.0).should_start(0.0))

    def test_op_success_only_counts_verified_non_invalid_operations(self):
        self.assertTrue(L.op_success({"kind": "pan", "success": True}))
        self.assertFalse(L.op_success({"kind": "pan", "success": False}))
        self.assertFalse(L.op_success({"kind": "pan", "success": True, "invalid": True}))
        self.assertFalse(L.op_success({"kind": "pan"}))
        self.assertFalse(L.op_success(None))

    def test_failed_invalid_and_page_errors_do_not_pass_short_check(self):
        ops = [{"kind": "pan", "success": True},
               {"kind": "pan", "success": True, "invalid": True, "failureReason": "marked invalid"}]
        s = L.summarize_short_check(duration_requested_s=180, elapsed_s=181.0, exit_reason="deadline",
                                    operations=ops, page_errors=["boom"], resource_samples=[],
                                    deadline_reached=True)
        self.assertEqual(s["successfulOps"], 1)
        self.assertEqual(s["failedOps"], 1)
        self.assertIn("failed-operations:1", s["failureReasons"])
        self.assertIn("page-errors:1", s["failureReasons"])
        self.assertEqual(s["conclusion"]["shortTermCheck"]["result"], "FAIL")
        self.assertFalse(s["conclusion"]["longTermDurability"]["verified"])

    def test_all_required_categories_pass_with_h0_mid_e_samples(self):
        ops = [{"kind": k, "success": True} for k in L.SHORT_REQUIRED_CATEGORIES]
        rs = [{"label": "H0", "ok": True, "view": {"scale": 1.0}, "boardVisible": True, "heapUsedBytes": 10},
              {"label": "M1", "ok": True, "view": {"scale": 0.4}, "boardVisible": True, "heapUsedBytes": 20},
              {"label": "M2", "ok": True, "view": {"scale": 0.98}, "boardVisible": True, "heapUsedBytes": 30},
              {"label": "E", "ok": True, "view": {"scale": 1.0}, "boardVisible": True, "heapUsedBytes": 12}]
        s = L.summarize_short_check(duration_requested_s=180, elapsed_s=181.0, exit_reason="deadline",
                                    operations=ops, page_errors=[], resource_samples=rs,
                                    deadline_reached=True)
        self.assertEqual(s["successfulOps"], len(ops))
        self.assertEqual(s["failedOps"], 0)
        self.assertTrue(s["allRequiredCategoriesSucceeded"])
        self.assertTrue(s["conclusion"]["shortTermCheck"]["passed"])
        self.assertEqual(s["resourceDeltaH0ToE"]["heapUsedBytes"], 2)
        self.assertEqual(s["conclusion"]["longTermDurability"]["result"], "NOT VERIFIED")

    def test_zoom_step_target_is_bounded_and_positive(self):
        self.assertGreaterEqual(L.zoom_steps_for_target(1.0, 0.38, 120.0), 1)
        self.assertGreaterEqual(L.zoom_steps_for_target(0.095, 1.0, -120.0), 1)
        self.assertIsNone(L.zoom_steps_for_target(0, 1.0, -120.0))


if __name__ == "__main__":
    unittest.main(verbosity=2)
