# -*- coding: utf-8 -*-
"""QIO Phase 4A3 Lead formal runner: S0/S1/S2/S3/S4-scoped experiment rounds (test tooling only)."""
from __future__ import annotations
import argparse, json, os, shutil, statistics, sys, time, traceback
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import phase4a3_harness as h
import phase4a3_layouts as L
import phase4a3_actions as A
import phase4a3_runner_core as C
import resource_monitor as rm
import resource_guard as rg
from playwright.sync_api import sync_playwright

log = C.log
SCENARIO_ROUNDS = {"S0": 2, "S1": 3, "S2": 3, "S3": 2}
class RoundResourceGuard(rg.ResourceGuard):
    """Formal-runner adapter to existing MonitorThread; no duplicate resource sampler."""
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._monitor = None

    def check_during_round(self):
        if self.aborted and self._monitor is not None:
            try: self._monitor.request_stop_after_sample("resource_guard_abort")
            except Exception: pass
        return super().check_during_round()

    heartbeat = check_during_round


def registered_pids(guard):
    """PIDs this executor launched and registered; never arbitrary user Chrome/python instances."""
    return sorted({int(m["pid"]) for m in guard.report().get("ownedRegistered", [])})


def guard_closer(label, fn):
    def close():
        try: fn()
        except Exception: pass
    return (label, close)


def start_guarded_monitor(guard, env, out, frame=None, browser=None, ctx=None, page=None):
    """One existing MonitorThread feeds this round's guard; close order is monitor, browser/backend."""
    guard.register_process(env.be.proc.pid, "isolated-backend")
    guard.register_owned_descendants("round-browser-or-driver")
    mon = rm.MonitorThread(root_pids=[env.be.proc.pid], pids=registered_pids(guard) or [env.be.proc.pid], exclude_pids=[os.getpid()], measurement_pid=os.getpid(), embedded=True, interval_s=guard.interval_s, thresholds=guard.monitor_thresholds(), out_path=str(out / "monitor.jsonl"), summary_path=str(out / "monitor-summary.json"), abort_file=str(out / "monitor-abort.json"))
    guard.attach_monitor(mon)
    guard._monitor = mon
    guard.observe_launched(mon)
    if frame is not None and browser is not None and ctx is not None and page is not None:
        raw_page = page._page if isinstance(page, rg.GuardedPage) else page
        guard.register_cleanup(*guard_closer("owned-playwright-frame-if-any", frame.close))
        guard.register_cleanup(*guard_closer("owned-playwright-page", raw_page.close))
        guard.register_cleanup(*guard_closer("owned-playwright-context", ctx.close))
        guard.register_cleanup(*guard_closer("owned-playwright-browser", browser.close))
        guard.register_cleanup(*guard_closer("owned-isolated-backend-static-fake", env.stop))
    return mon


def record_guard_result(round_doc, guard, out, archive_label=None):
    """Classify solely from guard state; invalid attempts are kept outside normal r* paths."""
    report = guard.report()
    h.write_json(out / "resource-guard.json", report)
    round_doc["resourceGuard"] = report
    outcome = report.get("outcome")
    if report.get("invalidSample") or outcome == rg.INVALID:
        round_doc["valid"] = False
        round_doc["sampleClassification"] = rg.INVALID
        reason = rg.INVALID + ":" + ",".join(str(r.get("code")) for r in report.get("abortReasons", []))
        if reason not in round_doc["invalidReasons"]: round_doc["invalidReasons"].append(reason)
        if archive_label:
            archive = rg.archive_invalid_attempt(out, archive_label)
            if archive: round_doc["invalidArchive"] = archive
    elif outcome == rg.VALID:
        round_doc["sampleClassification"] = rg.VALID
    elif outcome == rg.BLOCKED:
        round_doc["sampleClassification"] = rg.BLOCKED
    elif outcome == rg.UNVERIFIED:
        round_doc["sampleClassification"] = rg.UNVERIFIED
    return report



def snap_nodes(page, env, out, tag, extra_meta=None):
    d = C.dom_node_snapshot(page, tag)
    rs = C.resource_snapshot(page, tag)
    h.write_json(out / ("resource-%s.json" % tag), rs)
    if extra_meta: d.update(extra_meta)
    return d


def open_measure(page, env, out, label, prefix):
    r = C.enter_measure(page, env, out, label, pfx=prefix)
    r["valid"] = None
    return r


def round_s0(page, env, out, round_doc, mon):
    res = {}
    nav = C.goto_conversation(page, env)
    round_doc["navigation"] = nav
    guard = getattr(page, "_guard", None)
    if guard: guard.check_during_round()
    nav = C.goto_conversation(page, env)
    round_doc["navigation"] = nav
    page.wait_for_timeout(350)
    m0 = snap_nodes(page, env, out, "M0-conversation")
    res["M0"] = m0
    op = open_measure(page, env, out, "S0-initial", "opening")
    res["opening"] = strip_opening(op)
    page.wait_for_timeout(300)
    m1 = snap_nodes(page, env, out, "M1-initial")
    res["M1"] = m1
    if guard: guard.check_during_round()
    sv0 = A.read_state_view(page)
    pan = A.blank_pan(page, 48, 32, steps=4, duration_ms=160)
    if guard: guard.check_during_round()
    page.wait_for_timeout(200)
    sv1 = A.read_state_view(page)
    res["lightPan"] = {"drag": pan, "before": sv0, "after": sv1, "deltaTx": round(sv1["tx"] - sv0["tx"], 2), "deltaTy": round(sv1["ty"] - sv0["ty"], 2)}
    w0 = time.time(); page.wait_for_timeout(1600); w1 = time.time()
    res["idle"] = {"startWall": w0, "endWall": w1, "wallMs": round((w1 - w0) * 1000, 2)}
    m1b = snap_nodes(page, env, out, "M1b-after-pan-idle")
    res["M1b"] = m1b
    t = time.time()
    pt, _ = C.click_mode(page, C.CONV_SEL)
    try:
        page.wait_for_function("() => !document.querySelector('.board-viewport')", timeout=8000)
        exited = True
    except rg.ResourceLimitAbort:
        raise
    except Exception as ex:
        exited = False; res["exitError"] = str(ex)[:200]
    res["exit"] = {"clickPoint": pt, "clickWall": t, "removedAfterWall": time.time(), "ok": exited}
    page.wait_for_timeout(400)
    m9 = snap_nodes(page, env, out, "M9-after-exit")
    res["M9"] = m9
    res["openingValidation"] = None
    return res


def strip_opening(op):
    """Keep compact opening summary + raw in its own opening.json (already written)."""
    snap = op.pop("snap", None)
    return op


def validate_opening(env, page, op, res, round_doc, extra=None):
    # Re-read exported raw file as source of truth (written before)
    snap = json.loads(Path(op["snapshotPath"]).read_text(encoding="utf-8"))
    reqs = snap.get("requests", [])
    contents = [r for r in reqs if r.get("kind") == "attachment-content" and not r.get("verify")]
    expected = set(env.layout["expectedVisibleImageAttachments"])
    observed = set(r.get("attachmentId") for r in contents if r.get("attachmentId"))
    extra_ids = sorted(observed - expected); missing = sorted(expected - observed)
    marks = op["marks"]; rel = op["relativeMs"]
    bstates = [(r.get("boardId"), r.get("method"), r.get("t0")) for r in reqs if r.get("kind") == "board-state"]
    frames = snap.get("frames", [])
    dom = A.view_dom_info(page); sv = A.read_state_view(page)
    checks = {"T0": "T0" in marks, "T1": "T1" in marks, "T2": "T2" in marks, "T3": "T3" in marks, "T4": "T4" in marks, "T5": "T5" in marks,
              "scopeObservedCurrentBoardAndTopic": any(f.get("kind") == "sample" and f.get("boardId") == env.board and f.get("topicId") == env.topic for f in frames),
              "domBoardMatches": dom and dom.get("board") == env.board, "domTopicMatches": dom and dom.get("topic") == env.topic,
              "targetBoardStateGET": any(b[0] == env.board and b[1] == "GET" for b in bstates)}
    if env.sc != "S0":
        # production canvas deliberately culls far cards and keeps only mounted/visible neighborhood in DOM.
        # Validate visible set (actual DOM visible cards) against fixture expected visible cards, not total mounted count.
        visible_dom_ids = sorted([c["id"] for c in dom["cards"] if c.get("visible")]) if dom else []
        if expected:
            checks.update({"T7": "T7" in marks, "T8": "T8" in marks, "T9": "T9" in marks, "noUnexpectedAttachments": not extra_ids, "allExpectedAttachments": not missing})
        else:
            # S3 pure-text control has no images by design: T7 is N/A (not a failure); T8/T9 still must be observed.
            checks.update({"T9": "T9" in marks, "noImageCardsByDesign": not observed and not extra_ids})
    else:
        checks["domCardsZero"] = dom and dom["totalCards"] == 0
    if env.sc != "S0":
        checks["visibleCardsMatchFixture"] = sorted([c["id"] for c in dom["cards"] if c.get("visible")]) == sorted(env.seed_doc["visibleCardsAtIdentity"])
    invalid = [k for k, v in checks.items() if not v]
    v = {"checks": checks, "valid": not invalid, "invalidReasons": invalid, "checksN_A": ["T7"] if not expected else [], "expectedAttachmentIds": sorted(expected), "observedAttachmentIds": sorted(observed),
         "visibleDomIds": sorted([c["id"] for c in dom["cards"] if c.get("visible")]) if dom else [], "expectedVisibleIds": sorted(env.layout.get("visibleCardsAtIdentity") or []),
         "domCoversEnd": sum(1 for c in dom["cards"] if c.get("cover")) if dom else None, "liteEnd": dom.get("liteCanvas") if dom else None,
         "unexpectedAttachmentIds": extra_ids, "missingAttachmentIds": missing, "boardStateRequests": bstates,
         "attachmentContentRequestCount": len(contents), "attachmentContentBytes": sum(int(r.get("bytes") or 0) for r in contents),
         "allAttachmentRequests": [{"kind": r.get("kind"), "attachmentId": r.get("attachmentId"), "method": r.get("method"), "t0": r.get("t0"), "tDone": r.get("tDone"), "status": r.get("status"), "bytes": r.get("bytes"), "outcome": r.get("outcome"), "verify": r.get("verify")} for r in reqs if str(r.get("kind", "")).startswith("attachment")],
         "domCardsEnd": dom["totalCards"] if dom else None, "viewEnd": sv, "targets": (snap.get("state") or {}).get("targets"),
         "lateAbortedRequests": [{"kind": r.get("kind"), "attachmentId": r.get("attachmentId"), "outcome": r.get("outcome"), "errorName": r.get("errorName")} for r in reqs if r.get("outcome") in ("error", "rejected", "threw")],
         "autoMarks": snap.get("autoMarks")}
    res["openingValidation"] = v
    if not v["valid"]: round_doc["invalidReasons"].extend(["opening:" + k for k in invalid])
    return v


def round_s1s2s3(sc, page, env, out, round_doc, mon):
    res = {}
    guard = getattr(page, "_guard", None)
    if guard: guard.check_during_round()
    # ---------- conversation bootstrap settled (M0)
    nav = C.goto_conversation(page, env)
    round_doc["navigation"] = nav
    page.wait_for_timeout(350)
    m0 = snap_nodes(page, env, out, "M0-conversation"); res["M0"] = m0
    # ---------- opening measurement (fresh click)
    op = open_measure(page, env, out, sc + "-initial", "opening")
    res["opening"] = strip_opening(op)
    v = validate_opening(env, page, op, res, round_doc)
    page.wait_for_timeout(200)
    m2 = snap_nodes(page, env, out, "M2-first-prompt" if sc != "S3" else "M4-first-screen-text"); res["M2"] = m2
    m3 = snap_nodes(page, env, out, "M3-images-complete" if sc != "S3" else "M4b-text-complete"); res["M3"] = m3

    if sc == "S1":
        # pan to another region, wait images ready, return; exit and re-enter in same document
        t = time.time()
        pan = C.pan_to_ty(page, -1180.0, max_drags=20, duration_ms=150)
        page.wait_for_timeout(120)
        sv = A.read_state_view(page); dom = A.view_dom_info(page)
        vis = [c["id"] for c in dom["cards"] if c.get("visible")]; vis_img = [c["id"] for c in dom["cards"] if c.get("visible") and c.get("cover")]
        ready = C.wait_visible_ready(page, vis_img, 25000) if vis_img else {"ok": True, "reasons": []}
        res["regionPan"] = {"pan": pan, "view": sv, "domCards": dom["totalCards"], "visibleIds": vis, "visibleImageIds": vis_img, "imageReady": compact_ready(ready), "imgReqDelta": None}
        m5 = snap_nodes(page, env, out, "M5-after-regions"); res["M5"] = m5
        back = C.pan_to_ty(page, 0.0, max_drags=20, duration_ms=150)
        page.wait_for_timeout(150)
        svb = A.read_state_view(page); vsb = A.view_dom_info(page); vis_img_b = [c["id"] for c in vsb["cards"] if c.get("visible") and c.get("cover")]
        rb = C.wait_visible_ready(page, vis_img_b, 25000) if vis_img_b else {"ok": True}
        res["regionReturn"] = {"pan": back, "view": svb, "visibleImageIds": vis_img_b, "imageReady": compact_ready(rb), "domCards": vsb["totalCards"]}
    else:
        # other region pan for multi-region coverage (S2 & S3); S2 keeps gesture suite afterward
        pan = C.pan_to_ty(page, -1180.0, max_drags=20, duration_ms=150)
        page.wait_for_timeout(120)
        sv = A.read_state_view(page); dom = A.view_dom_info(page)
        vis = [c["id"] for c in dom["cards"] if c.get("visible")]; vis_img = [c["id"] for c in dom["cards"] if c.get("visible") and c.get("cover")]
        ready = C.wait_visible_ready(page, vis_img, 25000) if vis_img else {"ok": True}
        res["regionPan"] = {"pan": pan, "view": sv, "domCards": dom["totalCards"], "visibleIds": vis, "visibleImageIds": vis_img, "imageReady": compact_ready(ready)}
        m5 = snap_nodes(page, env, out, "M4b-after-region"); res["M5"] = m5
        back = C.pan_to_ty(page, 0.0, max_drags=20, duration_ms=150)
        page.wait_for_timeout(150)
        svb = A.read_state_view(page); vsb = A.view_dom_info(page); vis_img_b = [c["id"] for c in vsb["cards"] if c.get("visible") and c.get("cover")]
        rb = C.wait_visible_ready(page, vis_img_b, 25000) if vis_img_b else {"ok": True}
        res["regionReturn"] = {"pan": back, "view": svb, "visibleImageIds": vis_img_b, "imageReady": compact_ready(rb), "domCards": vsb["totalCards"]}

    # ---------- continuous operations suite (S2 & S3) or S1 no suite
    if guard: guard.check_during_round()
    if sc in ("S2", "S3"):
        res["gestures"] = C.run_gesture_suite(page, env, out, guard=guard)
        if guard: guard.check_during_round()
        m8 = snap_nodes(page, env, out, "M8-stable"); res["M8"] = m8
        page.wait_for_timeout(300)
        m8b = snap_nodes(page, env, out, "M8b-stable"); res["M8b"] = m8b
    # ---------- S1 exit and re-enter (normal switch, same document)
    if guard: guard.check_during_round()
    if sc == "S1":
        res["exitBeforeReenter"] = exit_to_conversation(page)
        page.wait_for_timeout(500)
        res["M9-after-exit"] = snap_nodes(page, env, out, "M9-after-exit")
        if guard: guard.check_during_round()
        res["reenter"] = reenter_same_document(page, env, out, "reenter", "reenter")
        page.wait_for_timeout(120)
        res["M10-after-reenter"] = snap_nodes(page, env, out, "M10-after-reenter")
        # after reenter settle, snapshot idle (stays in interactive mode for end-of-round snapshot)
        page.wait_for_timeout(500)
        res["M8-reenter-idle"] = snap_nodes(page, env, out, "M8-reenter-idle")
    else:
        res["exit"] = exit_to_conversation(page)
        page.wait_for_timeout(500)
        res["M9-after-exit"] = snap_nodes(page, env, out, "M9-after-exit")
        page.wait_for_timeout(2500)
        res["M10-after-exit-settle"] = snap_nodes(page, env, out, "M10-after-exit-settle")
    return res


def compact_ready(rdy):
    ok = bool(rdy.get("ok"))
    return {"ok": ok, "elapsedMs": round(rdy.get("allComplete", 0) - rdy.get("started", 0), 1) if ok and rdy.get("allComplete") is not None else None,
            "firstValidMs": round(rdy.get("firstValid", 0) - rdy.get("started", 0), 1) if ok else None,
            "firstByCardRel": {k: round(v - rdy.get("started", 0), 1) for k, v in (rdy.get("firstByCard") or {}).items()},
            "pending": rdy.get("pending"), "empty": bool(rdy.get("empty"))}


def exit_to_conversation(page):
    t = time.time()
    pt, _ = C.click_mode(page, C.CONV_SEL)
    try:
        page.wait_for_function("() => !document.querySelector('.board-viewport')", timeout=8000); ok = True
    except rg.ResourceLimitAbort:
        raise
    except Exception as ex:
        ok = False
    return {"clickPoint": pt, "clickWall": t, "removedWall": time.time(), "ok": ok}


def reenter_same_document(page, env, out, label, pfx):
    # We are in conversation mode in same document; reset opening probe fresh (keeps config) then click interactive
    page.wait_for_timeout(350)
    guard = getattr(page, "_guard", None)
    if guard: guard.check_during_round()
    r = C.enter_measure(page, env, out, label, pfx=pfx)
    if guard: guard.check_during_round()
    snap = json.loads(Path(r["snapshotPath"]).read_text(encoding="utf-8"))
    reqs = snap.get("requests", [])
    contents = [x for x in reqs if x.get("kind") == "attachment-content" and not x.get("verify")]
    expected = set(env.layout["expectedVisibleImageAttachments"]); observed = set(x.get("attachmentId") for x in contents if x.get("attachmentId"))
    r["reenterValidation"] = {"valid": bool(r.get("phase") in ("settled", "timeout") and "T8" in r["marks"] and "T9" in r["marks"] and not (observed - expected) and not (expected - observed)),
                             "unexpected": sorted(observed - expected), "missing": sorted(expected - observed), "contentRequests": len(contents), "contentBytes": sum(int(x.get("bytes") or 0) for x in contents),
                             "allAttachmentRequests": [{"kind": x.get("kind"), "attachmentId": x.get("attachmentId"), "t0": x.get("t0"), "tDone": x.get("tDone"), "status": x.get("status"), "bytes": x.get("bytes"), "outcome": x.get("outcome")} for x in reqs if str(x.get("kind", "")).startswith("attachment")],
                             "autoMarks": snap.get("autoMarks"), "domCards": A.view_dom_info(page)["totalCards"]}
    return r


def round_s4(pw, env, out, round_doc, mon):
    """S4: one browser process, one backend, SAME document across 3 enter/exit cycles on S2 data."""
    # We launch page here (not in caller) to control document keeping
    pass


def admit_for_launch(guard):
    """One admission per attempt; refusal allocates no browser/backend and writes no r<N> stats."""
    report = guard.before_round()
    if report.get("phase") == "measuring" and not report.get("aborted") and not report.get("invalidSample"):
        return report, True
    # A new overall attempt begins only when this attempt is refused/aborted before launch.
    # Keep the refusal in history; do not silently retry an invalid preflight.
    return report, False


def write_blocked_round(result_dir, sc, round_i, report):
    blocked = Path(result_dir) / "invalid-resource-limit" / sc / ("r%d-%s" % (round_i, report.get("outcome", "BLOCKED")))
    blocked.mkdir(parents=True, exist_ok=True)
    doc = {"scenario": sc, "round": round_i, "valid": False, "sampleClassification": report.get("outcome", "BLOCKED"), "invalidReasons": ["resource-guard-start-blocked"], "errors": [], "started": False, "resourceGuard": report}
    h.write_json(blocked / "resource-guard.json", report); h.write_json(blocked / "round.json", doc)
    return doc


def run_s4_group(args, run_dir, result_dir, guard=None):
    out = Path(result_dir) / "S4"
    guard = guard or rg.ResourceGuard()
    round_doc = {"scenario": "S4", "group": 1, "version": "A1", "baseline": C.A1_SHA, "startedAt": h.now_iso(), "valid": False, "invalidReasons": [], "errors": [], "cycles": []}
    pre, admitted = admit_for_launch(guard)
    if not admitted:
        doc = write_blocked_round(result_dir, "S4", 1, pre)
        log("[resource-guard] S4 round NOT started:", pre.get("outcome"), [r.get("code") for r in pre.get("abortReasons", [])])
        try: guard.finish()
        except Exception: pass
        return doc
    out.mkdir(parents=True, exist_ok=True)
    env = C.ScenarioEnv("S4", args.dist, args.src, Path(run_dir), Path(result_dir), sys.executable)
    t_round0 = time.time(); mon = None; br = None
    round_doc["seed"] = None; h.write_json(out / "round.json", round_doc)
    try:
        env.prepare(reset=True); round_doc["dataDirReusedFromS2"] = False; round_doc["seed"] = env.seed_doc; h.write_json(out / "seed.json", env.seed_doc)
        with sync_playwright() as pw:
            br, ctx, raw_page, errs = C.new_page(pw, env, out)
            guard.register_process(env.be.proc.pid, "isolated-backend"); guard.register_owned_descendants("round-browser-or-driver")
            mon = rm.MonitorThread(root_pids=[env.be.proc.pid], pids=registered_pids(guard), exclude_pids=[os.getpid()], measurement_pid=os.getpid(), embedded=True, interval_s=guard.interval_s, thresholds=guard.monitor_thresholds(), out_path=str(out / "monitor.jsonl"), summary_path=str(out / "monitor-summary.json"), abort_file=str(out / "monitor-abort.json"))
            guard.attach_monitor(mon); guard._monitor = mon; guard.observe_launched(mon)
            guard.register_cleanup(*guard_closer("owned-playwright-page", raw_page.close))
            guard.register_cleanup(*guard_closer("owned-playwright-context", ctx.close))
            guard.register_cleanup(*guard_closer("owned-playwright-browser", br.close))
            guard.register_cleanup(*guard_closer("owned-isolated-backend-static-fake", env.stop))
            mon.start(); guard.check_during_round()
            page = rg.GuardedPage(raw_page, guard)
            round_doc["monitorPidsAtStart"] = {"backend": env.be.proc.pid, "ownership": "only this run launched backend/Playwright driver/Chrome processes"}
            nav = C.goto_conversation(page, env); round_doc["navigation"] = nav; page.wait_for_timeout(400)
            round_doc["M0"] = snap_nodes(page, env, out, "M0-conversation")
            for cycle in (1, 2, 3):
                guard.check_during_round()
                cy = {"cycle": cycle, "phase": "entering"}
                op = C.enter_measure(page, env, out, "S4-cycle%d" % cycle, pfx="opening-cycle%d" % cycle)
                guard.check_during_round()
                cy["opening"] = strip_opening(op)
                snap = json.loads(Path(op["snapshotPath"]).read_text(encoding="utf-8"))
                reqs = snap.get("requests", []); cont = [r for r in reqs if r.get("kind") == "attachment-content" and not r.get("verify")]
                exp = set(env.layout["expectedVisibleImageAttachments"]); obs = set(r.get("attachmentId") for r in cont if r.get("attachmentId"))
                cy["valid"] = bool(op["marks"].get("T8", {}).get("detail", {}).get("activeDecode") is False and "T8" in op["marks"] and "T9" in op["marks"] and not (obs - exp) and obs == exp)
                cy["openingReqSummary"] = {"contentCount": len(cont), "contentBytes": sum(int(r.get("bytes") or 0) for r in cont), "unexpected": sorted(obs - exp), "missing": sorted(exp - obs)}
                page.wait_for_timeout(100); cy["M_in"] = snap_nodes(page, env, out, "M%d-initial" % cycle)
                guard.check_during_round(); pan1 = C.pan_to_ty(page, -1180.0, max_drags=20, duration_ms=150); guard.check_during_round()
                page.wait_for_timeout(100)
                dom = A.view_dom_info(page); vis_img = [c["id"] for c in dom["cards"] if c.get("visible") and c.get("cover")]
                rdy = C.wait_visible_ready(page, vis_img, 25000) if vis_img else {"ok": True}
                cy["region"] = {"pan": pan1, "visibleImageIds": vis_img, "ready": compact_ready(rdy), "view": A.read_state_view(page)}
                page.wait_for_timeout(100); cy["M_browse"] = snap_nodes(page, env, out, "M%d-browse" % cycle)
                guard.check_during_round(); pan2 = C.pan_to_ty(page, 0.0, max_drags=20, duration_ms=150); guard.check_during_round()
                page.wait_for_timeout(100); cy["return"] = {"pan": pan2, "view": A.read_state_view(page)}
                guard.check_during_round(); ex = exit_to_conversation(page); cy["exit"] = ex; guard.check_during_round()
                w0 = time.time(); page.wait_for_timeout(500); cy["M9-after-exit-0.5s"] = snap_nodes(page, env, out, "M%d-exit-0.5s" % cycle)
                wait2 = 3000 if cycle < 3 else 7000; page.wait_for_timeout(wait2)
                cy["M10-after-exit-%dms" % (500 + wait2)] = snap_nodes(page, env, out, "M%d-exit-%dms" % (cycle, 500 + wait2))
                guard.check_during_round(); cy["phase"] = "done"; cy["exitSettleWallMs"] = round((time.time() - w0) * 1000, 1)
                round_doc["cycles"].append(cy); round_doc["cyclesStarted"] = len(round_doc["cycles"])
                log("[S4 cycle]", cycle, "T8", op["relativeMs"].get("T8"), "T9", op["relativeMs"].get("T9"), "content", len(cont), "ok", cy["valid"])
                if not cy["valid"]: round_doc["invalidReasons"].append("cycle%d:opening-invalid" % cycle)
            round_doc["pageErrors"] = errs[:20]
    except BaseException as ex:
        guard.end_attempt(error=str(ex)[:300]); round_doc["errors"].append(str(ex)[:600]); round_doc["traceback"] = traceback.format_exc()[-3500:]
        if isinstance(ex, rg.ResourceLimitAbort): round_doc["resourceAbort"] = str(ex); round_doc["sampleClassification"] = rg.INVALID; round_doc["valid"] = False
        log("[ERROR] S4", traceback.format_exc()[-1500:])
    finally:
        ms_out = None
        try:
            if mon is not None:
                mon.request_stop("s4_complete"); mon.join(timeout=8); ms_out = mon.summary
                if ms_out:
                    round_doc["monitorSummary"] = {k: ms_out.get(k) for k in ("sample_count", "duration_s", "interval_s", "status", "exceedances", "hard_exceedance_count", "heuristic_exceedance_count")}
                    round_doc["monitorSummaryFull"] = ms_out
        except Exception: log("monitor stop err", traceback.format_exc()[-300:])
        try: round_doc["ownedShutdown"] = guard.shutdown_owned_processes()
        except Exception: log("guard shutdown err", traceback.format_exc()[-300:])
        try: env.stop()
        except Exception: pass
        try: guard.end_attempt(error=None if not round_doc.get("errors") else round_doc["errors"][0][:240])
        except Exception: pass
        try: guard.finish()
        except Exception: pass
        record_guard_result(round_doc, guard, out, "S4-r1")
    round_doc["endedAt"] = h.now_iso(); round_doc["elapsedWallMs"] = round((time.time() - t_round0) * 1000, 1)
    if round_doc.get("sampleClassification") != rg.INVALID:
        round_doc["valid"] = len(round_doc["invalidReasons"]) == 0 and len(round_doc["errors"]) == 0 and len(round_doc["cycles"]) == 3
    final_path = Path(round_doc.get("invalidArchive", out))
    h.write_json(final_path / "round.json", round_doc)
    return round_doc


def run_round(sc, round_i, args, run_dir, result_dir, guard=None):
    guard = guard or rg.ResourceGuard()
    round_doc = {"scenario": sc, "round": round_i, "version": "A1", "baseline": C.A1_SHA, "startedAt": h.now_iso(), "valid": False, "invalidReasons": [], "errors": []}
    t_round0 = time.time(); mon = None; br = None; env = None; env_prepared = False
    pre, admitted = admit_for_launch(guard)
    if not admitted:
        doc = write_blocked_round(result_dir, sc, round_i, pre)
        log("[resource-guard]", sc, round_i, "round NOT started:", pre.get("outcome"), [r.get("code") for r in pre.get("abortReasons", [])])
        try: guard.finish()
        except Exception: pass
        return doc
    out = Path(result_dir) / sc / ("r%d" % round_i); out.mkdir(parents=True, exist_ok=True)
    env = C.ScenarioEnv(sc, args.dist, args.src, Path(run_dir), Path(result_dir), sys.executable)
    h.write_json(out / "round.json", round_doc); h.write_json(out / "resource-guard.json", guard.report())
    try:
        env.prepare(reset=True); env_prepared = True; round_doc["seed"] = env.seed_doc
        guard.register_process(env.be.proc.pid, "isolated-backend"); guard.register_owned_descendants("round-browser-or-driver")
        guard.check_during_round()
        with sync_playwright() as pw:
            br, ctx, raw_page, errs = C.new_page(pw, env, out)
            guard.register_owned_descendants("round-browser-or-driver")
            mon = rm.MonitorThread(root_pids=[env.be.proc.pid], pids=registered_pids(guard), exclude_pids=[os.getpid()], measurement_pid=os.getpid(), embedded=True, interval_s=guard.interval_s, thresholds=guard.monitor_thresholds(), out_path=str(out / "monitor.jsonl"), summary_path=str(out / "monitor-summary.json"), abort_file=str(out / "monitor-abort.json"))
            guard.attach_monitor(mon); guard._monitor = mon; guard.observe_launched(mon)
            guard.register_cleanup(*guard_closer("owned-playwright-page", raw_page.close))
            guard.register_cleanup(*guard_closer("owned-playwright-context", ctx.close))
            guard.register_cleanup(*guard_closer("owned-playwright-browser", br.close))
            guard.register_cleanup(*guard_closer("owned-isolated-backend-static-fake", env.stop))
            mon.start(); guard.check_during_round()
            page = rg.GuardedPage(raw_page, guard)
            round_doc["monitorPidsAtStart"] = {"backend": env.be.proc.pid, "ownership": "only this run launched backend/Playwright driver/Chrome processes"}
            round_doc["browserVersion"] = br.version
            if sc == "S0":
                res = round_s0(page, env, out, round_doc, mon)
                round_doc.update(res)
                round_doc["valid"] = round_doc["opening"]["phase"] in ("settled", "timeout") and "T4" in round_doc["opening"]["marks"] and round_doc["lightPan"]["drag"].get("wallMs", 0) > 0
            else:
                res = round_s1s2s3(sc, page, env, out, round_doc, mon)
                round_doc.update(res)
                round_doc["valid"] = bool(round_doc.get("openingValidation", {}).get("valid")) and round_doc["opening"]["marks"].get("T8", {}).get("detail", {}).get("activeDecode") is False
                if sc == "S1":
                    round_doc["valid"] = round_doc["valid"] and "T8" in res["reenter"]["marks"] and "T9" in res["reenter"]["marks"] and res["reenter"]["reenterValidation"]["valid"]
                if sc in ("S2", "S3"):
                    imp = round_doc.get("gestures", {})
                    round_doc["segmentsStarted"] = [s["label"] for s in imp.get("segments", [])]
            round_doc["pageErrors"] = errs[:20]
            guard.check_during_round()
    except BaseException as ex:
        guard.end_attempt(error=str(ex)[:300]); round_doc["errors"].append(str(ex)[:600]); round_doc["traceback"] = traceback.format_exc()[-3500:]
        if isinstance(ex, rg.ResourceLimitAbort):
            round_doc["resourceAbort"] = str(ex); round_doc["sampleClassification"] = rg.INVALID; round_doc["valid"] = False
            if mon is not None and guard.aborted:
                try: mon.request_stop_after_sample("resource_guard_abort")
                except Exception: pass
        log("[ERROR]", sc, round_i, traceback.format_exc()[-1500:])
    finally:
        try:
            if mon is not None:
                mon.request_stop("round_complete"); mon.join(timeout=8); ms = mon.summary
                if ms:
                    round_doc["monitorSummary"] = {k: ms.get(k) for k in ("sample_count", "duration_s", "interval_s", "status", "exceedances", "hard_exceedance_count", "heuristic_exceedance_count")}
                    round_doc["monitorSummaryFull"] = ms
        except Exception: log("monitor stop err", traceback.format_exc()[-300:])
        try: round_doc["ownedShutdown"] = guard.shutdown_owned_processes()
        except Exception: log("guard shutdown err", traceback.format_exc()[-300:])
        try:
            if env is not None: env.stop()
        except Exception: pass
        guard.end_attempt(error=None if not round_doc.get("errors") else round_doc["errors"][0][:240])
        record_guard_result(round_doc, guard, out, "%s-r%d" % (sc, round_i))
        guard.finish()
    round_doc["endedAt"] = h.now_iso(); round_doc["elapsedWallMs"] = round((time.time() - t_round0) * 1000, 1)
    final_path = Path(round_doc.get("invalidArchive", out))
    h.write_json(final_path / "round.json", round_doc)
    h.write_json(final_path / "resource-guard.json", guard.report())
    return round_doc


def run_with_limited_recovery(guard, attempt_fn, result_dir, label):
    """Stop -> admit after sustained recovery -> at most one retry for a resource-aborted sample.

    attempt_fn must execute one complete owned attempt with this guard and finish its
    resource cleanup before returning. Waiting for recovery is outside the timed sample.
    Failed/invalid attempt remains archived; recovery failure is UNVERIFIED, never normal.
    """
    doc = attempt_fn(guard)
    retries = 0; recovery = None
    if doc.get("sampleClassification") == rg.INVALID and doc.get("resourceAbort") and guard.outcome == rg.INVALID:
        recovery = guard.wait_until_recovered()
        # Recovery is lease-protected and capped (max_recovery_wait_s); never loop on failure.
        if recovery.get("recovery", {}).get("allowed") and recovery.get("phase") == "recovered":
            retries = 1
            retry_out = Path(result_dir) / "invalid-resource-limit" / label
            retry_out.mkdir(parents=True, exist_ok=True)
            h.write_json(retry_out / "before-retry-recovery.json", recovery)
            doc = attempt_fn(guard)
        else:
            doc["resourceRecovery"] = recovery
    if retries:
        doc["resourceRetriedOnce"] = True
    return doc


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scenario", required=True, choices=["S0", "S1", "S2", "S3", "S4"])
    ap.add_argument("--round", type=int, default=1)
    ap.add_argument("--dist", default=os.environ.get("A3_DIST", C.DIST_DEFAULT))
    ap.add_argument("--src", default=os.environ.get("A3_SRC", C.SRC_DEFAULT))
    ap.add_argument("--run-dir", default=os.environ.get("A3_RUN", C.RUN_DEFAULT))
    ap.add_argument("--result-dir", default=os.environ.get("A3_RESULT", C.RESULT_DEFAULT))
    a = ap.parse_args()
    guard = rg.ResourceGuard()
    if a.scenario == "S4" and a.round == 1:
        doc = run_with_limited_recovery(guard, lambda g: run_s4_group(a, a.run_dir, a.result_dir, guard=g), a.result_dir, "S4-group1")
    else:
        doc = run_with_limited_recovery(guard, lambda g: run_round(a.scenario, a.round, a, a.run_dir, a.result_dir, guard=g), a.result_dir, "%s-r%d" % (a.scenario, a.round))
    log("[done]", a.scenario, a.round, "valid", doc.get("valid"), "reasons", doc.get("invalidReasons"), "errors", doc.get("errors"), "elapsedMs", doc.get("elapsedWallMs"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
