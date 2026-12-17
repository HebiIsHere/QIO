# -*- coding: utf-8 -*-
"""Pure unit tests for R6 contract/measurement verification (Agent D). No product imports."""
import math, unittest
import phase3b_f_contract as K
import phase3b_f_measure as M

class TestClientCoordinates(unittest.TestCase):
    def test_lite_canvas_card_formula_center_and_css_vs_device_px(self):
        card = {"id": "c1", "x": 100.0, "y": 50.0, "w": 200.0, "h": 80.0}
        view = {"x": -40.0, "y": 30.0, "scale": 0.5}
        vp = {"left": 120.0, "top": 60.0, "width": 900.0, "height": 600.0}
        p = K.lite_card_client_point(card, view, vp, dpr=2)
        # clientX = left + view.x + (card.x + card.w*0.5)*scale = 120 - 40 + 200*0.5 = 180
        # clientY = top + view.y + (card.y + card.h*0.5)*scale = 60 + 30 + 90*0.5 = 135
        self.assertTrue(p["valid"], p)
        self.assertAlmostEqual(p["clientX"], 180.0)
        self.assertAlmostEqual(p["clientY"], 135.0)
        self.assertEqual(p["devicePixelRatio"], 2)
        self.assertAlmostEqual(p["cssPx"]["x"], 180.0)
        self.assertAlmostEqual(p["cssPx"]["y"], 135.0)
        self.assertAlmostEqual(p["devicePx"]["x"], 360.0)
        self.assertAlmostEqual(p["devicePx"]["y"], 270.0)
        # The DPR must NOT scale the Playwright mouse coordinates.
        self.assertNotEqual(p["cssPx"]["x"], p["devicePx"]["x"])
        self.assertEqual(p["formula"], "viewportRect.left + view.x + (card.x + card.w*0.5) * view.scale")
        self.assertEqual(p["chosenPoint"], "center")

    def test_edge_touching_toolbar_and_excluded_regions(self):
        vp = {"left": 0.0, "top": 0.0, "width": 800.0, "height": 600.0}
        # card touching right viewport edge at center x=800 -> center not inside
        p = K.lite_card_client_point({"id": "edge", "x": 700, "y": 100, "w": 200, "h": 100}, {"x": 0, "y": 0, "scale": 1}, vp)
        self.assertFalse(p["valid"]); self.assertIn("outside-viewport", p["reasons"])
        # inside safe area fails when center near edge (x=3)
        p = K.lite_card_client_point({"id": "near", "x": 0, "y": 100, "w": 6, "h": 100}, {"x": 0, "y": 0, "scale": 1}, vp)
        self.assertFalse(p["valid"]); self.assertIn("outside-safe-area", p["reasons"])
        # toolbar rect overlaps center -> blocked
        # card center at world (200,300); scale 1 view 0 -> client (200,300)
        tb = {"label": "board-toolbar", "left": 150, "top": 280, "width": 100, "height": 40}
        p = K.lite_card_client_point({"id": "tb", "x": 100, "y": 200, "w": 200, "h": 200}, {"x": 0, "y": 0, "scale": 1}, vp, toolbar_rects=[("board-toolbar", tb)])
        self.assertFalse(p["valid"]); self.assertTrue(any(b["label"] == "board-toolbar" for b in p["blockers"]))
        self.assertIn("blocked:board-toolbar", p["reasons"])
        # exclude rect for group title / connection point / expanded message / overlap card
        ex = {"kind": "group-title", "label": "g1-title", "left": 150, "top": 280, "width": 100, "height": 40}
        p = K.lite_card_client_point({"id": "ex", "x": 100, "y": 200, "w": 200, "h": 200}, {"x": 0, "y": 0, "scale": 1}, vp, exclude_rects=[ex])
        self.assertFalse(p["valid"]); self.assertIn("blocked:g1-title", p["reasons"])
        # alternate candidate fraction avoids overlap
        p = K.lite_card_client_point({"id": "alt", "x": 100, "y": 200, "w": 200, "h": 200}, {"x": 0, "y": 0, "scale": 1}, vp, exclude_rects=[ex], fraction=(0.25, 0.25))
        self.assertTrue(p["valid"], p); self.assertEqual(p["chosenPoint"], "fraction(0.25,0.25)"); self.assertAlmostEqual(p["clientX"], 150.0); self.assertAlmostEqual(p["clientY"], 250.0)

    def test_negative_and_fractional_scale_and_invalid_rects(self):
        p = K.lite_card_client_point({"id": "n", "x": -200, "y": -100, "w": 400, "h": 200}, {"x": 300, "y": 200, "scale": 2}, {"left": 10, "top": 20, "width": 1000, "height": 800})
        # left + 300 + (-200+200)*2 = 310 ; top + 200 + (-100+100)*2 = 220
        self.assertTrue(p["valid"], p); self.assertAlmostEqual(p["clientX"], 310.0); self.assertAlmostEqual(p["clientY"], 220.0); self.assertAlmostEqual(p["cardRectClient"]["width"], 800.0)
        for bad in [{"id": "z", "x": 0, "y": 0, "w": 0, "h": 10}, {"id": "nan", "x": float("nan"), "y": 0, "w": 10, "h": 10}]:
            p = K.lite_card_client_point(bad, {"x": 0, "y": 0, "scale": 1}, {"left": 0, "top": 0, "width": 500, "height": 500})
            self.assertFalse(p["valid"])
        p = K.lite_card_client_point({"id": "a", "x": 0, "y": 0, "w": 10, "h": 10}, {"x": 0, "y": 0, "scale": 0}, {"left": 0, "top": 0, "width": 500, "height": 500})
        self.assertFalse(p["valid"])

    def test_parse_transform_and_resolved_view_from_dom(self):
        self.assertEqual(K.parse_surface_transform("matrix(1, 0, 0, 1, 0, 0)"), {"scale": 1.0, "x": 0.0, "y": 0.0})
        self.assertEqual(K.parse_surface_transform("matrix(0.5, 0, 0, 0.5, -40, 30)"), {"scale": 0.5, "x": -40.0, "y": 30.0})
        with self.assertRaises(ValueError): K.parse_surface_transform("none")
        snap = {"viewport": {"x": 5, "y": 6, "w": 900, "h": 600}, "transform": "matrix(0.5, 0, 0, 0.5, -40, 30)"}
        vr, view, src = K.resolved_view_from_dom(snap, {"x": 999, "y": 999, "scale": 1})
        self.assertEqual(src, "dom-surface-transform"); self.assertEqual(view, {"x": -40.0, "y": 30.0, "scale": 0.5}); self.assertEqual(vr, {"left": 5.0, "top": 6.0, "width": 900.0, "height": 600.0})
        snap2 = {"viewport": {"x": 5, "y": 6, "w": 900, "h": 600}, "transform": "none"}
        vr, view, src = K.resolved_view_from_dom(snap2, {"x": 7, "y": 8, "scale": 1.5})
        self.assertEqual(src, "fallback-view"); self.assertEqual(view, {"x": 7.0, "y": 8.0, "scale": 1.5})

    def test_dom_card_point_only_exists_for_mounted_card(self):
        snap = {"fullCards": [{"id": "a", "x": 10, "y": 20, "w": 100, "h": 60}]}
        p = K.dom_card_client_point(snap, "a"); self.assertTrue(p["valid"]); self.assertEqual((p["clientX"], p["clientY"]), (60.0, 50.0))
        self.assertFalse(K.dom_card_client_point(snap, "missing")["valid"])

class TestVerification(unittest.TestCase):
    def _state(self, x=10, y=20, extra=False):
        cards = [{"id": "a", "x": x, "y": y, "w": 100, "h": 60}, {"id": "b", "x": 500, "y": 20, "w": 100, "h": 60}]
        if extra: cards.append({"id": "unexpected", "x": 0, "y": 0, "w": 10, "h": 10})
        return {"cards": cards, "groups": [{"id": "g", "cardIds": ["a"]}], "links": []}
    def test_drag_result_requires_formal_move_pan_unchanged_no_new_cards_groups_errors(self):
        before = self._state(); after = self._state(x=30, y=40)
        bv = {"x": 0, "y": 0, "scale": 1}; av = {"x": 0, "y": 0, "scale": 1}
        ok = M.verify_drag_result(target_id="a", before_state=before, after_state=after, before_view=bv, after_view=av, expected_delta=(20, 20), page_errors_before=[], page_errors_after=[])
        self.assertTrue(ok["ok"], ok); self.assertEqual(ok["delta"], {"dx": 20.0, "dy": 20.0}); self.assertTrue(ok["formalStateVerified"])
        # pan unexpectedly changed -> false
        badv = {"x": 5, "y": 0, "scale": 1}
        self.assertFalse(M.verify_drag_result(target_id="a", before_state=before, after_state=after, before_view=bv, after_view=badv, expected_delta=(20, 20))["ok"])
        # wrong target delta -> false
        self.assertFalse(M.verify_drag_result(target_id="a", before_state=before, after_state=after, before_view=bv, after_view=av, expected_delta=(5, 20))["ok"])
        # unexpected new card -> false
        badstate = self._state(x=30, y=40, extra=True)
        r = M.verify_drag_result(target_id="a", before_state=before, after_state=badstate, before_view=bv, after_view=av, expected_delta=(20, 20))
        self.assertFalse(r["ok"]); self.assertEqual(r["newCards"], ["unexpected"])
        # unexpected group change -> false
        bg = dict(self._state(x=30, y=40)); bg["groups"] = [{"id": "g", "cardIds": ["a", "b"]}]
        self.assertFalse(M.verify_drag_result(target_id="a", before_state=before, after_state=bg, before_view=bv, after_view=av, expected_delta=(20, 20))["ok"])
        # new page error -> false
        self.assertFalse(M.verify_drag_result(target_id="a", before_state=before, after_state=after, before_view=bv, after_view=av, expected_delta=(20, 20), page_errors_before=[], page_errors_after=["boom"])["ok"])
        # no move at all -> false
        self.assertFalse(M.verify_drag_result(target_id="a", before_state=before, after_state=self._state(), before_view=bv, after_view=av)["ok"])
        # no formal state -> never ok even if DOM delta moved
        r = M.verify_drag_result(target_id="a", dom_before={"x": 0, "y": 0}, dom_after={"x": 20, "y": 20}, before_view=bv, after_view=av)
        self.assertFalse(r["ok"]); self.assertFalse(r["formalStateVerified"])

    def test_view_actions_verify_actual_scale_pan_viewall_objects(self):
        bv = {"x": 0, "y": 0, "scale": 1}
        self.assertTrue(M.verify_view_action("pan", bv, {"x": 20, "y": 10, "scale": 1})["ok"])
        self.assertFalse(M.verify_view_action("pan", bv, bv)["ok"])  # dispatched but no pan -> false
        self.assertFalse(M.verify_view_action("pan", bv, {"x": 20, "y": 10, "scale": 1.5})["ok"])
        self.assertTrue(M.verify_view_action("zoom", bv, {"x": 0, "y": 0, "scale": 1.2})["ok"])
        self.assertFalse(M.verify_view_action("zoom", bv, bv)["ok"])  # dispatched but scale unchanged -> false
        raw = [{"id": "a", "x": 100, "y": 100, "w": 50, "h": 50}, {"id": "far", "x": 99999, "y": 99999, "w": 10, "h": 10}]
        vp = {"width": 1000, "height": 700}
        av = {"x": 0, "y": 0, "scale": 0.5}  # world view [0,2000]x[0,1400] includes a
        r = M.verify_view_action("viewAll", bv, av, raw_cards=raw, viewport=vp)
        self.assertTrue(r["ok"], r); self.assertEqual(r["visibleIdsAfterViewAll"], ["a"])
        # viewAll changed but no legal object in view -> false
        r2 = M.verify_view_action("viewAll", bv, {"x": 0, "y": 0, "scale": 0.001}, raw_cards=[{"id": "far", "x": 1e9, "y": 1e9, "w": 10, "h": 10}], viewport=vp)
        self.assertFalse(r2["ok"]); self.assertIn("no-legal-object-in-view", r2["reasons"])
        # viewAll state adds card -> false
        st1 = {"cards": [{"id": "a"}]}; st2 = {"cards": [{"id": "a"}, {"id": "new"}]}
        self.assertFalse(M.verify_view_action("zoom", bv, {"x": 0, "y": 0, "scale": 1.2}, before_state=st1, after_state=st2)["ok"])

class TestTiming(unittest.TestCase):
    def test_split_and_frame_stats(self):
        tl = [105, 122, 140, 156, 190, 240, 257]
        s = K.split_timestamps(100, 250, 122, 140, 257, tl, 150)
        self.assertEqual(s["firstInputToFirstFrameChangeMs"], 22.0)
        self.assertEqual(s["firstInputToTargetCardMoveMs"], 40.0)
        self.assertEqual(s["inputEndToStableMs"], 7.0)
        self.assertEqual(s["maxFrameGapMs"], 50.0)
        self.assertEqual(s["framesOver33"], 2)  # 34,50 >33; 50 > 50 is false
        self.assertEqual(s["framesOver50"], 0)
        f = K.frame_stats([0, 50, 130, 160])
        self.assertEqual(f["framesOver33"], 2); self.assertEqual(f["framesOver50"], 1); self.assertEqual(f["framesOver100"], 0); self.assertEqual(f["maxFrameGapMs"], 80.0)
        self.assertEqual(f["frames"], 4); self.assertAlmostEqual(f["frameIntervalP50Ms"], 50.0); self.assertAlmostEqual(f["frameIntervalP95Ms"], 77.0)
        self.assertEqual(K.frame_stats([])["frames"], 0)

    def test_mount_breakdown_boundaries_and_no_excluded_costs(self):
        m = K.mount_metric_breakdown(clickAtMs=1000, enterVisibleAtMs=1120, dataReadyAtMs=1150, firstPaintAtMs=1210, stableAtMs=1350, appNavigationStartMs=0, bootAtMs=800, firstContentfulPaintAtMs=650, imageReadyAtMs=1400)
        self.assertEqual(m["appStartupMs"], 800.0)
        self.assertEqual(m["boardEnterMs"], 120.0)
        self.assertEqual(m["boardFirstPaintMs"], 210.0)
        self.assertEqual(m["boardStableMs"], 350.0)
        self.assertEqual(m["boardDataReadyToPaintMs"], 60.0)
        self.assertEqual(m["imageReadyMs"], 400.0)
        self.assertIsNone(K.mount_metric_breakdown(clickAtMs=1000, enterVisibleAtMs=1100, dataReadyAtMs=1100, firstPaintAtMs=1200, stableAtMs=1300)["imageReadyMs"])
        self.assertIsNone(K.mount_metric_breakdown(clickAtMs=None, enterVisibleAtMs=1100, dataReadyAtMs=1100, firstPaintAtMs=1200, stableAtMs=1300)["boardEnterMs"])

    def test_probe_split_accepts_zero_and_rejects_empty(self):
        probe = {"timeline": [105, 122, 140, 156], "changeFrames": [122], "targetMoveFrames": [140], "pointerDownAt": 100, "pointerUpAt": 150, "longTasks": [{"start": 110, "duration": 25}]}
        s = M._split_from_probe(probe, input_trajectory_ms=50)
        self.assertEqual(s["firstInputToFirstFrameChangeMs"], 22.0)
        self.assertEqual(s["firstInputToTargetCardMoveMs"], 40.0)
        self.assertEqual(s["pointerEventMs"], 50.0)
        self.assertEqual(s["longTaskTotalMs"], 25.0); self.assertEqual(s["longTasks"][0]["durationMs"], 25.0)
        self.assertEqual(s["inputTrajectoryMs"], 50.0)
        e = M._split_from_probe({"timeline": [], "pointerDownAt": None, "pointerUpAt": None})
        self.assertIsNone(e["firstInputToFirstFrameChangeMs"]); self.assertEqual(e["framesTotal"], 0)

class TestSummarize(unittest.TestCase):
    def test_legacy_raw_compatibility_and_new_fields(self):
        import phase3b_f_summarize as S
        raw = {"meta": {"version": "T", "startedAt": "t0"}, "samples": [{"scenario": "fv100", "round": 0, "valid": True, "pre": {"accounting": {"total": 100, "expectedVisible": 20, "missing": []}}, "post": {}, "openMs": 100.0, "timings": {"dragCard": {"valid": True, "eventMs": 50.0, "driverWallMs": 60.0, "frames": {"frames": 10, "maxGap": 20.0, "over33": 0, "over50": 0}}}}], "errors": []}
        o = S.summarize_raw_v2(raw, label="legacy", generatedAt="now")
        sc = o["scenarios"]["fv100"]; self.assertEqual(sc["valid"], 1); self.assertEqual(sc["timings"]["dragCard"]["eventMs"]["median"], 50.0)
        self.assertEqual(sc["timings"]["dragCard"]["firstInputToFirstFrameChangeMs"]["n"], 0)  # never fabricated
        self.assertEqual(o["buildIdentity"], {})
        raw2 = {"meta": {"buildIdentity": {"sourceCommit": "Tcommit", "distTreeSha256": "d"*64}}, "samples": [{"scenario": "fv100", "round": 0, "valid": True, "mountMetrics": {"appStartupMs": 800, "boardEnterMs": 120, "boardFirstPaintMs": 210, "boardStableMs": 350, "boardDataReadyToPaintMs": 60, "imageReadyMs": None, "excludedFromTiming": ["screenshots"]}, "pre": {"accounting": {"total": 10, "expectedVisible": 4, "coverageComplete": True, "missing": [], "duplicateCount": 0}}, "post": {}, "timings": {"dragCard": {"valid": True, "ok": True, "inputTrajectoryMs": 150.0, "driverWallMs": 165.0, "eventMs": 150.0, "split": {"firstInputToFirstFrameChangeMs": 22.0, "firstInputToTargetCardMoveMs": 40.0, "inputEndToStableMs": 7.0, "maxFrameGapMs": 50.0, "frameIntervalP50Ms": 16.7, "frameIntervalP95Ms": 45.0, "framesOver33": 2, "framesOver50": 0, "framesOver100": 0, "longTaskTotalMs": 12.0, "framesTotal": 20}, "perf": {"styleRecalcMs": 1.2, "layoutMs": 2.5, "paintMs": None}, "verification": {"ok": True, "formalStateVerified": True, "reasons": []}}}}], "errors": []}
        o2 = S.summarize_raw_v2(raw2, label="r6", generatedAt="now")
        self.assertEqual(o2["buildIdentity"]["sourceCommit"], "Tcommit")
        m = o2["scenarios"]["fv100"]["mount"]; self.assertEqual(m["boardFirstPaintMs"]["median"], 210.0); self.assertEqual(m["boardEnterMs"]["median"], 120.0)
        t = o2["scenarios"]["fv100"]["timings"]["dragCard"]
        self.assertEqual(t["firstInputToFirstFrameChangeMs"]["median"], 22.0); self.assertEqual(t["styleRecalcMs"]["median"], 1.2); self.assertEqual(t["layoutMs"]["median"], 2.5)
        self.assertIsNone(t["paintMs"]["median"]); self.assertEqual(t["verificationPassCount"], 1); self.assertEqual(t["formalStateVerifiedCount"], 1)
        self.assertEqual(t["frameIntervalP95Ms"]["median"], 45.0)
if __name__ == "__main__":
    unittest.main(verbosity=2)