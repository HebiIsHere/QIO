# -*- coding: utf-8 -*-
"""Build docs/performance/phase4a3/results-summary.json from raw formal rounds only. Deterministic recompute."""
import json, statistics, sys
from pathlib import Path
HERE = Path(__file__).resolve().parent
DATA = HERE.parent / "data"

def load(p): return json.loads(Path(p).read_text(encoding="utf-8"))

def stat(vals):
    v = [x for x in vals if isinstance(x, (int, float))]
    if not v: return None
    return {"values": [round(x, 3) for x in v], "n": len(v), "median": round(statistics.median(v), 3), "min": round(min(v), 3), "max": round(max(v), 3)}

def rnd(r):
    return r

def round_at(sc, n):
    return [load(DATA / sc / ("r%d" % i) / "round.json") for i in range(1, n + 1)]

def resource_file(sc, i, name):
    return load(DATA / sc / ("r%d" % i) / ("resource-%s.json" % name))

def snap_summary(snap):
    s = snap.get("snapshot") or {}; u = s.get("url") or {}; d = s.get("decode") or {}; ib = s.get("imageBitmap") or {}; ci = ((s.get("dom", {}).get("cardDomImages") or {}).get("cover") or {})
    return {"createdUrls": u.get("createdTotal"), "revokedUrls": u.get("revokedTotal"), "activeUrls": u.get("activeUrls"), "activeBlobBytes": u.get("activeBlobBytes"),
            "decodeCalls": d.get("calls"), "decodeDurationTotalMs": d.get("durationTotalMs"), "decodeDurationMaxMs": d.get("durationMaxMs"),
            "imageBitmapCreateCalls": ib.get("createCalls"), "imageBitmapCloseCalls": ib.get("closeCalls"), "imageBitmapOpenEstimate": ib.get("openEstimate"),
            "domCoverImages": ci.get("count"), "domCoverComplete": ci.get("complete"), "domCoverPending": ci.get("pending"),
            "theoreticalDecodedLoadedBytes": ci.get("theoreticalDecodedBytesLoaded")}

def scenario_block(sc, n):
    rs = round_at(sc, n)
    out = {"rounds": []}
    names = ["T0", "T1", "T2", "T3", "T4", "T5", "T7", "T8", "T9"]
    for i, r in enumerate(rs):
        vv = r.get("openingValidation") or {}
        row = {"round": i + 1, "valid": r.get("valid"), "invalidReasons": r.get("invalidReasons"), "errors": r.get("errors"),
               "marksMs": r.get("opening", {}).get("relativeMs"), "phase": r.get("opening", {}).get("phase"),
               "contentReads": vv.get("attachmentContentRequestCount"), "contentBytes": vv.get("attachmentContentBytes"),
               "unexpectedAttachments": vv.get("unexpectedAttachmentIds"), "missingAttachments": vv.get("missingAttachmentIds"),
               "snapshots": {}, "monitor": {}}
        ms = r.get("monitorSummaryFull") or {}
        o = ms.get("owned") or {}; sy = ms.get("system") or {}
        row["monitor"] = {"peakRssSumBytes": o.get("peak_rss_sum_bytes"), "peakPrivateSumBytes": o.get("peak_private_sum_bytes"), "peakUssSumBytes": o.get("peak_uss_sum_bytes"), "rssCpuPercentAvg": o.get("cpu_percent_avg"), "rssCpuPercentPeak": o.get("cpu_percent_peak"), "systemCpuPercentAvg": sy.get("cpu_percent_avg"), "systemCpuPercentPeak": sy.get("cpu_percent_peak"), "availableMemoryMinBytes": sy.get("vm_available_min_bytes"),
                           "sampleCount": ms.get("sample_count"), "durationS": ms.get("duration_s"), "hardExceedances": ms.get("hard_exceedance_count"), "heuristicExceedances": ms.get("heuristic_exceedance_count"), "exceedanceCodes": sorted(set(e.get("code") for e in ms.get("exceedances", []))),
                           "measurementPythonPeakRssBytes": (ms.get("measurement_python") or {}).get("rss_bytes_peak"), "measurementPythonJSRole": (ms.get("measurement_python") or {}).get("role")}
        out["rounds"].append(row)
        for f in sorted((DATA / sc / ("r%d" % (i + 1))).glob("resource-*.json")):
            row["snapshots"][f.stem.replace("resource-", "")] = snap_summary(load(f))
    out["medians"] = {}
    for nm in names:
        s = stat([r.get("opening", {}).get("relativeMs", {}).get(nm) for r in rs])
        if s: out["medians"][nm] = s
    out["medians"]["contentReads"] = stat([(r.get("openingValidation") or {}).get("attachmentContentRequestCount") for r in rs])
    out["medians"]["contentBytes"] = stat([(r.get("openingValidation") or {}).get("attachmentContentBytes") for r in rs])
    out["medians"]["peakRssSumBytes"] = stat([(r.get("monitorSummaryFull") or {}).get("owned", {}).get("peak_rss_sum_bytes") for r in rs])
    out["medians"]["peakPrivateSumBytes"] = stat([(r.get("monitorSummaryFull") or {}).get("owned", {}).get("peak_private_sum_bytes") for r in rs])
    out["medians"]["peakUssSumBytes"] = stat([(r.get("monitorSummaryFull") or {}).get("owned", {}).get("peak_uss_sum_bytes") for r in rs])
    out["medians"]["availableMemoryMinGiB"] = stat([((r.get("monitorSummaryFull") or {}).get("system", {}).get("vm_available_min_bytes") or 0) / 1024**3 for r in rs])
    out["medians"]["systemCpuPercentPeak"] = stat([(r.get("monitorSummaryFull") or {}).get("system", {}).get("cpu_percent_peak") for r in rs])
    out["medians"]["ownedCpuPercentAverage"] = stat([(r.get("monitorSummaryFull") or {}).get("owned", {}).get("cpu_percent_avg") for r in rs])
    if sc == "S1":
        out["s1"] = {"reenter": [{"marksMs": r["reenter"]["relativeMs"], "marks": list(r["reenter"]["marks"].keys()), "contentReads": r["reenter"]["reenterValidation"]["contentRequests"], "contentBytes": r["reenter"]["reenterValidation"]["contentBytes"], "valid": r["reenter"]["reenterValidation"]["valid"]} for r in rs],
                     "regionPan": [{"ty": r["regionPan"]["view"]["ty"], "visibleImageReadyMs": r["regionPan"]["imageReady"].get("elapsedMs"), "ok": r["regionPan"]["imageReady"].get("ok")} for r in rs],
                     "regionReturn": [{"ty": r["regionReturn"]["view"]["ty"], "visibleImageReadyMs": r["regionReturn"]["imageReady"].get("elapsedMs"), "ok": r["regionReturn"]["imageReady"].get("ok")} for r in rs]}
    if sc in ("S2", "S3"):
        gl = {}
        for r in rs:
            for s in (r.get("gestures") or {}).get("segments", []):
                e = s["endSummary"]; a = s.get("action") or {}
                gl.setdefault(s["label"], []).append({"round": r["round"], "durationMs": e["durationMs"], "rafSamples": e["raf"]["samples"], "p50": e["raf"]["p50"], "p95": e["raf"]["p95"], "p99": e["raf"]["p99"], "max": e["raf"]["max"], "over16_7": e["raf"]["over16_7"], "over33_3": e["raf"]["over33_3"], "over50": e["raf"]["over50"], "over100": e["raf"]["over100"], "over250": e["raf"]["over250"], "longtaskCountOverlap": e["longtasks"]["overlapCount"], "longtaskTotalOverlapMs": e["longtasks"]["overlapTotalMs"], "longtaskMaxOverlapMs": e["longtasks"]["overlapMaxMs"], "actionWallMs": a.get("wallMs"), "ok": e["ok"]})
        out["gestures"] = gl
        out["gestureMedians"] = {}
        for label, rows in gl.items():
            out["gestureMedians"][label] = {k: stat([x[k] for x in rows]) for k in ("durationMs", "actionWallMs", "rafSamples", "p50", "p95", "p99", "max", "over16_7", "over33_3", "over50", "over100", "over250", "longtaskCountOverlap", "longtaskTotalOverlapMs", "longtaskMaxOverlapMs")}
        out["idleRaf"] = [{"round": r["round"], "idle": ((r.get("gestures") or {}).get("idle") or {}).get("summary", {}).get("idle"), "windowStartWall": ((r.get("gestures") or {}).get("idle") or {}).get("windowStartWall"), "windowEndWall": ((r.get("gestures") or {}).get("idle") or {}).get("windowEndWall")} for r in rs]
    if sc == "S0":
        out["s0"] = [{"lightPan": r.get("lightPan"), "idle": r.get("idle"), "exit": r.get("exit")} for r in rs]
    return out

def s4_block():
    r = load(DATA / "S4" / "round.json")
    out = {"valid": r.get("valid"), "invalidReasons": r.get("invalidReasons"), "errors": r.get("errors"), "cycles": []}
    for cy in r.get("cycles", []):
        c = {"cycle": cy["cycle"], "openingMarksMs": cy.get("opening", {}).get("relativeMs"), "openingValid": cy.get("valid"), "reads": cy.get("openingReqSummary"), "snapshots": {}}
        for k, v in cy.items():
            if isinstance(v, dict) and v.get("tag"):
                c["snapshots"][k] = {"tag": v.get("tag"), "wall": v.get("wall"), "domCards": v.get("domCards"), "imgCovers": v.get("imgCovers"), "imgReady": v.get("imgReady"), "view": v.get("view"), "lite": v.get("lite"), "heapUsedBytes": (v.get("pageMemory") or {}).get("usedJSHeapSize"), "boardSurface": v.get("boardSurface")}
        out["cycles"].append(c)
    out["resource"] = {}
    for f in sorted((DATA / "S4").glob("resource-*.json")):
        out["resource"][f.stem.replace("resource-", "")] = snap_summary(load(f))
    ms = r.get("monitorSummaryFull") or {}; o = ms.get("owned") or {}; sy = ms.get("system") or {}
    out["monitor"] = {"peakRssSumBytes": o.get("peak_rss_sum_bytes"), "peakPrivateSumBytes": o.get("peak_private_sum_bytes"), "peakUssSumBytes": o.get("peak_uss_sum_bytes"), "peakProcessCount": o.get("peak_process_count"), "ownedCpuPercentAvg": o.get("cpu_percent_avg"), "ownedCpuPercentPeak": o.get("cpu_percent_peak"), "systemCpuPercentAvg": sy.get("cpu_percent_avg"), "systemCpuPercentPeak": sy.get("cpu_percent_peak"), "availableMemoryMinBytes": sy.get("vm_available_min_bytes"), "sampleCount": ms.get("sample_count"), "durationS": ms.get("duration_s"), "exceedances": [{"code": e.get("code"), "severity": e.get("severity"), "value": e.get("value")} for e in ms.get("exceedances", [])], "measurementPythonPeakRssBytes": (ms.get("measurement_python") or {}).get("rss_bytes_peak")}
    # per-cycle RSS windows from monitor.jsonl
    rows = [json.loads(l) for l in open(DATA / "S4" / "monitor.jsonl", encoding="utf-8") if l.strip()]
    samples = [x for x in rows if x.get("type") == "sample"]
    for c in out["cycles"]:
        cy = r["cycles"][c["cycle"] - 1]
        # window from open click echo (navigation wall via timeOrigin at page load) not robust; use snapshot walls as bounds
        wlist = [v.get("wall") for v in cy.values() if isinstance(v, dict) and v.get("tag")]
        if wlist:
            w0 = min(wlist); w1 = max(v.get("wall") for k, v in cy.items() if isinstance(v, dict) and v.get("tag"))
            win = [s for s in samples if w0 <= s["ts"] <= w1]
            c["monitorWindow"] = {"startWall": w0, "endWall": w1, "samples": len(win), "rssSumMiB": [round(s["owned"]["rss_sum_bytes"] / 1048576, 1) for s in win], "privateSumMiB": [round(s["owned"].get("private_sum_bytes", 0) / 1048576, 1) for s in win], "ussSumMiB": [round(s["owned"].get("uss_sum_bytes", 0) / 1048576, 1) for s in win], "ownedCpuPercent": [s["owned"].get("cpu_percent") for s in win]}
    # monitor-wide RSS peak by sample seq
    out["rssPeakBreakdown"] = o.get("peak_rss_sum_breakdown_pid_to_rss_bytes")
    return out

def main():
    out = {"schema": "qio-phase4a3-results-summary-v1", "note": "Medians/values are descriptive only (n=2 or 3 rounds). Formal measurements in Chrome 159 headless Chromium + isolated real A1 backend (NOT Tauri desktop). RSS is sum of working sets of owned processes (backend python + Chromium + driver node); not exclusive physical memory. UNVERIFIED items are omitted rather than filled.", "baseline": "5996e4a4c6e5c5c5e58ca2aa56c0d7c32329fb9f", "scenarios": {}}
    for sc, n in (("S0", 2), ("S1", 3), ("S2", 3), ("S3", 2)):
        out["scenarios"][sc] = scenario_block(sc, n)
    out["scenarios"]["S4"] = s4_block()
    # latest evidence diagnostic summary pointers
    ep = HERE.parent / "evidence"
    diag = ep / "diagnostic-cdp-input" / "diagnostic.json"
    if diag.exists():
        d = load(diag); out["diagnostic"] = {"note": "SUPPLEMENTARY diagnostic with dense CDP-dispatched real input; NOT a formal sample and not pooled with formal medians", "operability": d.get("operability"), "openingDiagPhase": d.get("openingDiagPhase"), "segments": [{"label": s["label"], "durationMs": s["end"]["durationMs"], "raf": {k: s["end"]["raf"][k] for k in ("samples", "p50", "p95", "p99", "max", "over33_3", "over50", "over100", "over250")}, "longtasks": {k: s["end"]["longtasks"][k] for k in ("overlapCount", "overlapTotalMs", "overlapMaxMs")}, "actionWallMs": (s.get("action") or {}).get("wallMs")} for s in d.get("segments", [])], "preIdle": d.get("preIdle"), "postIdle": d.get("postIdle")}
    cp = ep / "diagnostic-input-control" / "control.json"
    if cp.exists():
        c = load(cp); out["inputControl"] = {"note": "Plain static HTML pointer-control vs real S2 board, dense CDP input, supplementary", "tests": [{"where": t["where"], "repeat": t.get("repeat"), "raf": t["raf"], "action": t["action"], "viewAfter": t.get("viewAfter")} for t in c.get("tests", [])]}
    (HERE.parent / "results-summary.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("wrote", HERE.parent / "results-summary.json")
    for sc in ("S0", "S1", "S2", "S3"):
        m = out["scenarios"][sc]["medians"]; print("==", sc, {k: ((v or {}).get("values"), (v or {}).get("median")) for k, v in m.items()})
    g = out["scenarios"]["S2"]["gestureMedians"]
    for k, v in g.items(): print("S2gesture", k, {kk: v[kk]["values"] for kk in ("p50", "p95", "p99", "max", "over33_3", "over50", "over100", "over250", "longtaskCountOverlap", "longtaskMaxOverlapMs", "rafSamples", "durationMs")})
    g3 = out["scenarios"]["S3"]["gestureMedians"]
    for k, v in g3.items(): print("S3gesture", k, {kk: v[kk]["values"] for kk in ("p50", "p95", "p99", "max", "over33_3", "over50", "over100", "over250", "longtaskCountOverlap", "longtaskMaxOverlapMs", "rafSamples", "durationMs")})
    print("=== S4 monitor", out["scenarios"]["S4"]["monitor"])
    for c in out["scenarios"]["S4"]["cycles"]:
        print("S4 cycle", c["cycle"], c["openingMarksMs"], "reads", c["reads"], "heap", [(k, (v.get("heapUsedBytes") or 0) / 1048576 if isinstance(v, dict) else None) for k, v in c["snapshots"].items()], "rss", c.get("monitorWindow", {}).get("rssSumMiB"), "cpupct", c.get("monitorWindow", {}).get("ownedCpuPercent"))

if __name__ == "__main__":
    main()
