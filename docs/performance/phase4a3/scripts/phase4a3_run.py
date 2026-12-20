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
from playwright.sync_api import sync_playwright

log = C.log
SCENARIO_ROUNDS = {"S0": 2, "S1": 3, "S2": 3, "S3": 2}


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
    page.wait_for_timeout(350)
    m0 = snap_nodes(page, env, out, "M0-conversation")
    res["M0"] = m0
    # opening click
    op = open_measure(page, env, out, "S0-initial", "opening")
    res["opening"] = strip_opening(op)
    page.wait_for_timeout(300)
    m1 = snap_nodes(page, env, out, "M1-initial"); res["M1"] = m1
    # light real pan on blank and observe transform
    sv0 = A.read_state_view(page)
    pan = A.blank_pan(page, 48, 32, steps=4, duration_ms=160)
    page.wait_for_timeout(200)
    sv1 = A.read_state_view(page)
    res["lightPan"] = {"drag": pan, "before": sv0, "after": sv1, "deltaTx": round(sv1["tx"] - sv0["tx"], 2), "deltaTy": round(sv1["ty"] - sv0["ty"], 2)}
    # idle wait ~1.6s
    w0 = time.time(); page.wait_for_timeout(1600); w1 = time.time()
    res["idle"] = {"startWall": w0, "endWall": w1, "wallMs": round((w1 - w0) * 1000, 2)}
    m1b = snap_nodes(page, env, out, "M1b-after-pan-idle"); res["M1b"] = m1b
    # return to conversation via real product mode switch
    t = time.time()
    pt, _ = C.click_mode(page, C.CONV_SEL)
    try:
        page.wait_for_function("() => !document.querySelector('.board-viewport')", timeout=8000)
        exited = True
    except Exception as ex:
        exited = False; res["exitError"] = str(ex)[:200]
    res["exit"] = {"clickPoint": pt, "clickWall": t, "removedAfterWall": time.time(), "ok": exited}
    page.wait_for_timeout(400)
    m9 = snap_nodes(page, env, out, "M9-after-exit"); res["M9"] = m9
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
    if sc in ("S2", "S3"):
        res["gestures"] = C.run_gesture_suite(page, env, out)
        m8 = snap_nodes(page, env, out, "M8-stable"); res["M8"] = m8
        page.wait_for_timeout(300)
        m8b = snap_nodes(page, env, out, "M8b-stable"); res["M8b"] = m8b
    # ---------- S1 exit and re-enter (normal switch, same document)
    if sc == "S1":
        res["exitBeforeReenter"] = exit_to_conversation(page)
        page.wait_for_timeout(500)
        res["M9-after-exit"] = snap_nodes(page, env, out, "M9-after-exit")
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
    except Exception as ex:
        ok = False
    return {"clickPoint": pt, "clickWall": t, "removedWall": time.time(), "ok": ok}


def reenter_same_document(page, env, out, label, pfx):
    # We are in conversation mode in same document; reset opening probe fresh (keeps config) then click interactive
    page.wait_for_timeout(350)
    r = C.enter_measure(page, env, out, label, pfx=pfx)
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


def run_s4_group(args, run_dir, result_dir):
    out = Path(result_dir) / "S4"; out.mkdir(parents=True, exist_ok=True)
    env = C.ScenarioEnv("S4", args.dist, args.src, Path(run_dir), Path(result_dir), sys.executable)
    round_doc = {"scenario": "S4", "group": 1, "version": "A1", "baseline": C.A1_SHA, "startedAt": h.now_iso(), "valid": False, "invalidReasons": [], "errors": [], "cycles": []}
    # First S4 attempt reused S2's live data dir and env.prepare uploaded a second set of attachments (wrong expected ids).
    # Formal S4 now starts from a fresh isolated clone seeded with the identical deterministic S2 fixture/layout
    # (same script, seed, layout); no attachment reupload into an existing DB.
    reuse = False
    env.prepare(reset=True); round_doc["dataDirReusedFromS2"] = reuse; round_doc["seed"] = env.seed_doc; h.write_json(out / "seed.json", env.seed_doc)
    t_round0 = time.time(); mon = None; br = None
    try:
        with sync_playwright() as pw:
            br, ctx, page, errs = C.new_page(pw, env, out)
            import psutil
            me = psutil.Process(os.getpid()); desc = me.children(recursive=True)
            chrome_pids = [p.pid for p in desc if p.name().lower() in ("chrome.exe", "chromium.exe", "headless_shell.exe")]
            other_pids = [p.pid for p in desc if p.pid not in chrome_pids and "python" not in p.name().lower() and p.name().lower() not in ("conhost.exe",)]
            mon = rm.MonitorThread(root_pids=[env.be.proc.pid], pids=chrome_pids + other_pids, exclude_pids=[os.getpid()], measurement_pid=os.getpid(), embedded=True, interval_s=0.4, out_path=str(out / "monitor.jsonl"), summary_path=str(out / "monitor-summary.json"), abort_file=str(out / "monitor-abort.json"))
            mon.start()
            round_doc["monitorPidsAtStart"] = {"backend": env.be.proc.pid, "chrome": len(chrome_pids), "other_driver": len(other_pids)}
            nav = C.goto_conversation(page, env); round_doc["navigation"] = nav; page.wait_for_timeout(400)
            round_doc["M0"] = snap_nodes(page, env, out, "M0-conversation")
            for cycle in (1, 2, 3):
                cy = {"cycle": cycle, "phase": "entering"}
                # opening probe reset per cycle
                if cycle == 1:
                    op = C.enter_measure(page, env, out, "S4-cycle1", pfx="opening-cycle1")
                else:
                    # per-cycle separate snapshot file prefix
                    op = C.enter_measure(page, env, out, "S4-cycle%d" % cycle, pfx="opening-cycle%d" % cycle)
                cy["opening"] = strip_opening(op)
                snap = json.loads(Path(op["snapshotPath"]).read_text(encoding="utf-8"))
                reqs = snap.get("requests", []); cont = [r for r in reqs if r.get("kind") == "attachment-content" and not r.get("verify")]
                exp = set(env.layout["expectedVisibleImageAttachments"]); obs = set(r.get("attachmentId") for r in cont if r.get("attachmentId"))
                cy["valid"] = bool("T8" in op["marks"] and "T9" in op["marks"] and not (obs - exp) and obs == exp)
                cy["openingReqSummary"] = {"contentCount": len(cont), "contentBytes": sum(int(r.get("bytes") or 0) for r in cont), "unexpected": sorted(obs - exp), "missing": sorted(exp - obs)}
                page.wait_for_timeout(100)
                cy["M_in"] = snap_nodes(page, env, out, "M%d-initial" % cycle)
                # pan to next region (y=-1180), wait target images ready
                pan1 = C.pan_to_ty(page, -1180.0, max_drags=20, duration_ms=150)
                page.wait_for_timeout(100)
                dom = A.view_dom_info(page); vis_img = [c["id"] for c in dom["cards"] if c.get("visible") and c.get("cover")]
                rdy = C.wait_visible_ready(page, vis_img, 25000) if vis_img else {"ok": True}
                cy["region"] = {"pan": pan1, "visibleImageIds": vis_img, "ready": compact_ready(rdy), "view": A.read_state_view(page)}
                page.wait_for_timeout(100)
                cy["M_browse"] = snap_nodes(page, env, out, "M%d-browse" % cycle)
                # return to initial
                pan2 = C.pan_to_ty(page, 0.0, max_drags=20, duration_ms=150)
                page.wait_for_timeout(100)
                cy["return"] = {"pan": pan2, "view": A.read_state_view(page)}
                # exit via actual product switch, same document
                ex = exit_to_conversation(page); cy["exit"] = ex
                # fixed wait after exit: records at +0.5s and +3.5s (last cycle extended to ~8s)
                w0 = time.time(); page.wait_for_timeout(500)
                cy["M9-after-exit-0.5s"] = snap_nodes(page, env, out, "M%d-exit-0.5s" % cycle)
                wait2 = 3000 if cycle < 3 else 7000
                page.wait_for_timeout(wait2)
                cy["M10-after-exit-%dms" % (500 + wait2)] = snap_nodes(page, env, out, "M%d-exit-%dms" % (cycle, 500 + wait2))
                cy["phase"] = "done"; cy["exitSettleWallMs"] = round((time.time() - w0) * 1000, 1)
                round_doc["cycles"].append(cy)
                log("[S4 cycle]", cycle, "T8", op["relativeMs"].get("T8"), "T9", op["relativeMs"].get("T9"), "content", len(cont), "ok", cy["valid"])
                if not cy["valid"]: round_doc["invalidReasons"].append("cycle%d:opening-invalid" % cycle)
            round_doc["pageErrors"] = errs[:20]
            try: br.close()
            except Exception: pass
    except BaseException as ex:
        round_doc["errors"].append(str(ex)[:600]); round_doc["traceback"] = traceback.format_exc()[-3500:]; log("[ERROR] S4", traceback.format_exc()[-1500:])
    finally:
        try:
            if mon:
                mon.request_stop("s4_complete"); mon.join(timeout=10); ms = mon.summary
                if ms:
                    round_doc["monitorSummary"] = {k: ms.get(k) for k in ("sample_count", "duration_s", "interval_s", "status", "exceedances", "hard_exceedance_count", "heuristic_exceedance_count")}
                    round_doc["monitorSummaryFull"] = ms
        except Exception: log("monitor stop err", traceback.format_exc()[-300:])
        try: env.stop()
        except Exception: pass
    round_doc["endedAt"] = h.now_iso(); round_doc["elapsedWallMs"] = round((time.time() - t_round0) * 1000, 1)
    round_doc["valid"] = len(round_doc["invalidReasons"]) == 0 and len(round_doc["errors"]) == 0 and len(round_doc["cycles"]) == 3
    h.write_json(out / "round.json", round_doc)
    return round_doc


def run_round(sc, round_i, args, run_dir, result_dir):
    out = Path(result_dir) / sc / ("r%d" % round_i); out.mkdir(parents=True, exist_ok=True)
    env = C.ScenarioEnv(sc, args.dist, args.src, Path(run_dir), Path(result_dir), sys.executable)
    round_doc = {"scenario": sc, "round": round_i, "version": "A1", "baseline": C.A1_SHA, "startedAt": h.now_iso(), "valid": False, "invalidReasons": [], "errors": []}
    t_round0 = time.time(); mon = None; br = None
    env.prepare(reset=True)
    round_doc["seed"] = env.seed_doc
    try:
        with sync_playwright() as pw:
            br, ctx, page, errs = C.new_page(pw, env, out)
            import psutil
            me = psutil.Process(os.getpid()); desc = me.children(recursive=True)
            chrome_pids = [p.pid for p in desc if p.name().lower() in ("chrome.exe", "chromium.exe", "headless_shell.exe")]
            other_pids = [p.pid for p in desc if p.pid not in chrome_pids and "python" not in p.name().lower() and p.name().lower() not in ("conhost.exe",)]
            mon = rm.MonitorThread(root_pids=[env.be.proc.pid], pids=chrome_pids + other_pids, exclude_pids=[os.getpid()], measurement_pid=os.getpid(), embedded=True, interval_s=0.4, out_path=str(out / "monitor.jsonl"), summary_path=str(out / "monitor-summary.json"), abort_file=str(out / "monitor-abort.json"))
            mon.start()
            round_doc["monitorPidsAtStart"] = {"backend": env.be.proc.pid, "chrome": len(chrome_pids), "other_driver": len(other_pids)}
            round_doc["browserVersion"] = br.version
            if sc == "S0":
                res = round_s0(page, env, out, round_doc, mon)
                round_doc.update(res)
                round_doc["valid"] = round_doc["opening"]["phase"] in ("settled", "timeout") and "T4" in round_doc["opening"]["marks"] and round_doc["lightPan"]["drag"].get("wallMs", 0) > 0
            else:
                res = round_s1s2s3(sc, page, env, out, round_doc, mon)
                round_doc.update(res)
                round_doc["valid"] = bool(round_doc.get("openingValidation", {}).get("valid"))
                if sc == "S1":
                    round_doc["valid"] = round_doc["valid"] and "T8" in res["reenter"]["marks"] and "T9" in res["reenter"]["marks"] and res["reenter"]["reenterValidation"]["valid"]
                if sc in ("S2", "S3"):
                    imp = round_doc.get("gestures", {})
                    round_doc["segmentsStarted"] = [s["label"] for s in imp.get("segments", [])]
            round_doc["pageErrors"] = errs[:20]
            try: page.close(); ctx.close()
            except Exception: pass
            try: br.close()
            except Exception: pass
    except BaseException as ex:
        round_doc["errors"].append(str(ex)[:600]); round_doc["traceback"] = traceback.format_exc()[-3500:]; log("[ERROR]", sc, round_i, traceback.format_exc()[-1500:])
    finally:
        try:
            if mon:
                mon.request_stop("round_complete"); mon.join(timeout=8); ms = mon.summary
                if ms:
                    round_doc["monitorSummary"] = {k: ms.get(k) for k in ("sample_count", "duration_s", "interval_s", "status", "exceedances", "hard_exceedance_count", "heuristic_exceedance_count")}
                    round_doc["monitorSummaryFull"] = ms
        except Exception: log("monitor stop err", traceback.format_exc()[-300:])
        try: env.stop()
        except Exception: pass
    round_doc["endedAt"] = h.now_iso(); round_doc["elapsedWallMs"] = round((time.time() - t_round0) * 1000, 1)
    h.write_json(out / "round.json", round_doc)
    return round_doc


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scenario", required=True, choices=["S0", "S1", "S2", "S3", "S4"])
    ap.add_argument("--round", type=int, default=1)
    ap.add_argument("--dist", default=os.environ.get("A3_DIST", C.DIST_DEFAULT))
    ap.add_argument("--src", default=os.environ.get("A3_SRC", C.SRC_DEFAULT))
    ap.add_argument("--run-dir", default=os.environ.get("A3_RUN", C.RUN_DEFAULT))
    ap.add_argument("--result-dir", default=os.environ.get("A3_RESULT", C.RESULT_DEFAULT))
    a = ap.parse_args()
    if a.scenario == "S4" and a.round == 1:
        doc = run_s4_group(a, a.run_dir, a.result_dir)
    else:
        doc = run_round(a.scenario, a.round, a, a.run_dir, a.result_dir)
    log("[done]", a.scenario, a.round, "valid", doc.get("valid"), "reasons", doc.get("invalidReasons"), "errors", doc.get("errors"), "elapsedMs", doc.get("elapsedWallMs"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
