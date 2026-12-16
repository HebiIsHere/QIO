# -*- coding: utf-8 -*-
"""Independent pure tests for Agent F Phase 3B measurement math. No product imports."""
import unittest
from phase3b_f_core import (
    parse_transform, world_view, positive_area_intersects, expected_visible_ids,
    evaluate_render_accounting, summarize_values, compare_medians, verify_artifact,
    delta_accounting, percentile,
)

class TestWorldMath(unittest.TestCase):
    def test_translate_scale_matrix(self):
        self.assertEqual(parse_transform("matrix(0.25, 0, 0, 0.25, -120, 48)"), {"scale": .25, "tx": -120.0, "ty": 48.0})
        self.assertEqual(parse_transform("matrix(1.5, 0, 0, 1.5, 12.5, -4)"), {"scale": 1.5, "tx": 12.5, "ty": -4.0})
        with self.assertRaises(ValueError): parse_transform("none")
        with self.assertRaises(ValueError): parse_transform("matrix(0, 0, 0, 0, 1, 2)")

    def test_world_view_uses_transform_not_dom_for_expected(self):
        v = world_view(1200, 700, {"scale": .5, "tx": 100, "ty": 50})
        self.assertEqual(v, {"left": -200.0, "top": -100.0, "width": 2400.0, "height": 1400.0, "scale": .5, "vpWidth": 1200.0, "vpHeight": 700.0})

    def test_positive_area_and_edges(self):
        a = {"id": "a", "x": -50, "y": -20, "w": 240, "h": 150}
        view = {"left": 0, "top": 0, "width": 100, "height": 100}
        self.assertTrue(positive_area_intersects(a, view))
        self.assertFalse(positive_area_intersects({"id": "b", "x": 100, "y": 0, "w": 10, "h": 100}, view))  # boundary only
        self.assertFalse(positive_area_intersects({"id": "c", "x": 0, "y": 0, "w": 0, "h": 100}, view))
        self.assertFalse(positive_area_intersects({"id": "d", "x": float("nan"), "y": 0, "w": 1, "h": 1}, view))

    def test_expected_visible_is_raw_dataset_intersection(self):
        cards = [{"id": str(i), "x": i * 100, "y": -10, "w": 60, "h": 200} for i in range(10)]
        view = {"left": 0, "top": 0, "width": 390, "height": 100}
        self.assertEqual(expected_visible_ids(cards, view), ["0", "1", "2", "3"])  # 300..360, 400 starts outside width 390

    def test_expected_visible_does_not_mute_missing_or_use_limit(self):
        cards = [{"id": "c%04d" % i, "x": 0, "y": 0, "w": 1, "h": 1} for i in range(50)]
        view = {"left": 0, "top": 0, "width": 100, "height": 100}
        self.assertEqual(len(expected_visible_ids(cards, view)), 50)

class TestAccounting(unittest.TestCase):
    def cards(self, n=30):
        return [{"id": "c%02d" % i, "x": 50 + i * 10, "y": 0, "w": 240, "h": 150} for i in range(n)]

    def test_b_all_full_no_longer_requires_mounted_total(self):
        cards = self.cards(30)
        view = {"left": 0, "top": 0, "width": 300, "height": 200}
        r = evaluate_render_accounting(cards, view, [c["id"] for c in cards], [], [])
        self.assertEqual(r["total"], 30)
        self.assertEqual(r["expectedVisible"], len(r["expectedVisibleIds"]))
        self.assertLess(r["expectedVisible"], 30)
        self.assertEqual(r["fullMounted"], 30)
        self.assertEqual(r["lightweightPainted"], 0)
        self.assertEqual(r["actualVisible"], r["expectedVisible"])
        self.assertEqual(r["missing"], [])
        self.assertEqual(r["buffered"], 30 - r["expectedVisible"])
        self.assertEqual(r["duplicateCount"], 0)
        self.assertTrue(r["coverageComplete"])

    def test_t_union_full_and_lightweight(self):
        cards = self.cards(30)
        view = {"left": 0, "top": 0, "width": 300, "height": 200}
        ev = expected_visible_ids(cards, view)
        full = ev[:3] + [cards[25]["id"]]   # some full visible + buffered offscreen
        lite = ev[3:] + [cards[26]["id"]]
        r = evaluate_render_accounting(cards, view, full, lite, [cards[27]["id"]])
        self.assertEqual(r["fullMounted"], 4)
        self.assertEqual(r["lightweightPainted"], len(ev) - 3 + 1)
        self.assertEqual(r["actualVisible"], r["expectedVisible"])
        self.assertEqual(r["missing"], [])
        self.assertEqual(r["duplicateCount"], 0)
        self.assertEqual(r["buffered"], 2)  # cards25+26 are below viewport, but accepted as buffered; cards27 is a recorded-below signal
        self.assertEqual(r["unexpectedRendered"], [])  # c27 only below indicator, not in full/lite union
        self.assertNotIn(cards[27]["id"], r["actualVisibleIds"])
        self.assertEqual(r["belowSignalRendered"], [])
        self.assertEqual(r["coverageComplete"], True)

    def test_missing_duplicate_overlap_and_unknown_are_explicit(self):
        cards = self.cards(8)
        view = {"left": 0, "top": 0, "width": 100, "height": 180}
        ev = expected_visible_ids(cards, view)
        full = [ev[0], ev[0], ev[1], "ghost"]
        lite = [ev[1], ev[0], ev[2], ev[2]]
        r = evaluate_render_accounting(cards, view, full, lite, [])
        self.assertEqual(r["missing"], ev[3:])
        self.assertEqual(r["fullDuplicateCount"], 1)
        self.assertEqual(r["lightweightDuplicateCount"], 1)
        self.assertEqual(r["fullLiteOverlap"], [ev[0], ev[1]])
        self.assertEqual(r["unknownIds"], ["ghost"])
        self.assertEqual(r["actualVisible"], len([x for x in ev if x in set(full) | set(lite)]))
        self.assertEqual(r["actualVisible"], len(set(r["actualVisibleIds"])))
        self.assertFalse(r["coverageComplete"])
        self.assertFalse(r["disjoint"])

    def test_zero_and_delta_roundtrip(self):
        cards = self.cards(4)
        r = evaluate_render_accounting(cards, {"left": 0, "top": 0, "width": 10000, "height": 2000}, [c["id"] for c in cards], [], [])
        self.assertEqual(r["missing"], [])
        self.assertEqual(r["buffered"], 0)

class TestStats(unittest.TestCase):
    def test_summary_cv_stdev(self):
        s = summarize_values([10, 11, 9, 10.5])
        self.assertEqual(s["n"], 4)
        self.assertEqual(s["median"], 10.25)
        self.assertEqual(s["min"], 9)
        self.assertEqual(s["max"], 11)
        self.assertAlmostEqual(s["mean"], 10.125)
        self.assertGreater(s["stdev"], 0)
        self.assertEqual(percentile([1,2,3,4], .5), 2.5)
        self.assertEqual(summarize_values([])["n"], 0)

    def test_suspect_regression_requires_more_samples_and_not_noise(self):
        b = [100, 101, 99, 100, 102, 98, 100, 101, 99, 100]
        t = [105, 104, 106, 105, 107, 103, 105, 104, 106, 105]
        c = compare_medians(b, t, label="x")
        self.assertEqual(c["verdict"], "within_noise")
        self.assertFalse(c["extendTo20"])
        t2 = [121, 120, 122, 120, 123, 119, 121, 120, 122, 121]
        c2 = compare_medians(b, t2, label="x")
        self.assertEqual(c2["verdict"], "suspect_regression")
        self.assertTrue(c2["extendTo20"])
        self.assertGreater(c2["ratioTtoB"], 1.10)

    def test_no_claim_when_too_few_valid(self):
        c = compare_medians([100, 100], [120, 120], label="x")
        self.assertEqual(c["verdict"], "insufficient_valid")
        self.assertGreaterEqual(c["requiredPerSample"], 10)

    def test_artifact_mismatch_fails_closed(self):
        import tempfile, hashlib, pathlib
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d) / "x.bin"; p.write_bytes(b"baseline")
            h = hashlib.sha256(b"baseline").hexdigest()
            self.assertEqual(verify_artifact(p, h)["ok"], True)
            self.assertEqual(verify_artifact(p, "0" * 64)["ok"], False)

if __name__ == "__main__":
    unittest.main(verbosity=2)
