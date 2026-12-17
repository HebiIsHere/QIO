# -*- coding: utf-8 -*-
"""Summarize R6 raw measurement samples into lightweight committed summaries.

Raw stays in local/ignored evidence. Backward compatible with pre-R6 raw.json: missing
new fields are omitted/null rather than fabricated as PASS. Summaries are descriptive
(median/P50/P95/etc) and never promote a candidate build to final T by themselves."""
import sys, json, argparse, datetime
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import phase3b_f_core as CORE

ACTION_KINDS = ("dragCard", "pan", "zoom", "viewAll")

def _vals(rows, fn):
    out = []
    for r in rows:
        try:
            v = fn(r)
            if isinstance(v, (int, float)) and not isinstance(v, bool): out.append(v)
        except Exception: pass
    return out

def _new_timing_summary(vals):
    """Aggregate R6 input/render split fields for valid action rows."""
    def getv(name, nested="split"):
        return [v.get(nested, {}).get(name) for v in vals if isinstance(v.get(nested), dict) and isinstance(v.get(nested, {}).get(name), (int, float))]
    return {
        "inputTrajectoryMs": CORE.summarize_values([v.get("inputTrajectoryMs") for v in vals]),
        "driverWallMs": CORE.summarize_values([v.get("driverWallMs") for v in vals]),
        "pointerEventMs": CORE.summarize_values([v.get("eventMs") for v in vals if v.get("eventMs") is not None] or [v.get("split", {}).get("pointerEventMs") for v in vals if v.get("split", {}).get("pointerEventMs") is not None]),
        "firstInputToFirstFrameChangeMs": CORE.summarize_values(getv("firstInputToFirstFrameChangeMs")),
        "firstInputToTargetCardMoveMs": CORE.summarize_values(getv("firstInputToTargetCardMoveMs")),
        "inputEndToStableMs": CORE.summarize_values(getv("inputEndToStableMs")),
        "maxFrameGapMs": CORE.summarize_values(getv("maxFrameGapMs")),
        "frameIntervalP50Ms": CORE.summarize_values(getv("frameIntervalP50Ms")),
        "frameIntervalP95Ms": CORE.summarize_values(getv("frameIntervalP95Ms")),
        "framesOver33": CORE.summarize_values(getv("framesOver33")),
        "framesOver50": CORE.summarize_values(getv("framesOver50")),
        "framesOver100": CORE.summarize_values(getv("framesOver100")),
        "longTaskTotalMs": CORE.summarize_values(getv("longTaskTotalMs")),
        "styleRecalcMs": CORE.summarize_values(_vals(vals, lambda v: v.get("perf", {}).get("styleRecalcMs"))),
        "layoutMs": CORE.summarize_values(_vals(vals, lambda v: v.get("perf", {}).get("layoutMs"))),
        "scriptMs": CORE.summarize_values(_vals(vals, lambda v: v.get("perf", {}).get("scriptMs"))),
        "taskMs": CORE.summarize_values(_vals(vals, lambda v: v.get("perf", {}).get("taskMs"))),
        "paintMs": CORE.summarize_values(_vals(vals, lambda v: v.get("perf", {}).get("paintMs"))) if any(v.get("perf", {}).get("paintMs") is not None for v in vals) else {"n": 0, "median": None, "note": "not exposed by Chromium Performance.getMetrics in R6; see paintNote"},
        "framesTotal": CORE.summarize_values(getv("framesTotal")),
        "verificationPassCount": sum(1 for v in vals if v.get("ok") is True),
        "verificationFailCount": sum(1 for v in vals if v.get("ok") is not True),
        "formalStateVerifiedCount": sum(1 for v in vals if isinstance(v.get("verification"), dict) and v.get("verification", {}).get("formalStateVerified") is True),
        "failedReasons": sorted({reason for v in vals for reason in (v.get("verification", {}) or {}).get("reasons", [])})[:20],
    }

def summarize_raw_v2(d, *, label="", generatedAt=None):
    """Pure summary builder for R6 raw ({meta,samples,errors}). Kept importable for unit tests."""
    samples = d.get("samples", []); meta = d.get("meta", {})
    groups = {}
    for s in samples:
        if s.get("warmup") or s.get("contaminated"): continue
        groups.setdefault(s["scenario"], []).append(s)
    ident = meta.get("buildIdentity") or {}
    out = {"label": label or meta.get("version", ""), "kind": meta.get("kind"), "version": meta.get("version"),
           "generatedAt": generatedAt or datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
           "buildIdentity": ident,
           "meta": {k: meta.get(k) for k in ("startedAt", "finishedAt", "dist", "distTree", "backendSrc", "rounds", "warmup", "scenarios", "isTauriRelease", "viewport", "dpr", "activeBoardId", "health")},
           "rawErrors": d.get("errors", []), "scenarios": {}}
    for name, rows in groups.items():
        valid = [r for r in rows if r.get("valid")]
        sc = {"samples": len(rows), "valid": len(valid), "invalid": len(rows) - len(valid), "accounting": {}, "timings": {}, "memory": {}, "screenshots": []}
        if valid:
            pre = valid[0].get("pre", {}).get("accounting", {}); post = valid[0].get("post", {}).get("accounting", {})
            for k in ("total", "expectedVisible", "actualVisible", "fullMounted", "lightweightPainted", "buffered", "missing", "duplicateCount", "coverageComplete", "disjoint"):
                v = pre.get(k); sc["accounting"][k] = v if not isinstance(v, list) else len(v)
            sc["accounting"]["postExpectedVisible"] = post.get("expectedVisible"); sc["accounting"]["postFullMounted"] = post.get("fullMounted")
            sc["accounting"]["postMissing"] = len(post.get("missing", [])) if isinstance(post.get("missing"), list) else post.get("missing")
            sc["accounting"]["allValidCoverageComplete"] = all(r.get("pre", {}).get("accounting", {}).get("coverageComplete") and not r.get("pre", {}).get("accounting", {}).get("missing") and r.get("pre", {}).get("accounting", {}).get("duplicateCount") == 0 for r in valid)
            if any(r.get("mountMetrics") for r in valid):
                mm = [r.get("mountMetrics") or {} for r in valid]
                sc["mount"] = {k: CORE.summarize_values([m.get(k) for m in mm]) for k in ("appStartupMs", "boardEnterMs", "boardFirstPaintMs", "boardStableMs", "boardDataReadyToPaintMs", "imageReadyMs")}
                sc["mount"]["excludedFromTiming"] = (valid[0].get("mountMetrics") or {}).get("excludedFromTiming", [])
            sc["openMs"] = CORE.summarize_values([r.get("openMs") for r in valid])
            sc["openMsNote"] = "legacy navigation->board-ready; includes startup/context/navigation/fixed wait; NOT the 500ms board mount metric. Use mount.* split metrics."
            for act in ACTION_KINDS:
                vals = [r.get("timings", {}).get(act, {}) for r in valid if r.get("timings", {}).get(act, {}).get("valid")]
                if not vals: continue
                timing = {"valid": len(vals)}
                timing.update(_new_timing_summary(vals))
                # Backward-compatible legacy fields preserved.
                timing["eventMs"] = CORE.summarize_values([v.get("eventMs") for v in vals if v.get("eventMs") is not None])
                timing["driverWallMs"] = CORE.summarize_values([v.get("driverWallMs") for v in vals])
                timing["maxFrameGapMs"] = CORE.summarize_values([v.get("frames", {}).get("maxGap") for v in vals])
                timing["over33"] = CORE.summarize_values([v.get("frames", {}).get("over33") for v in vals])
                timing["over50"] = CORE.summarize_values([v.get("frames", {}).get("over50") for v in vals])
                timing["frames"] = CORE.summarize_values([v.get("frames", {}).get("frames") for v in vals])
                sc["timings"][act] = timing
            if any(r.get("setupViewAll") for r in valid):
                sv = [r["setupViewAll"] for r in valid if r.get("setupViewAll", {}).get("valid")]
                sc["timings"]["viewAllSetup"] = {"valid": len(sv), "driverWallMs": CORE.summarize_values([v.get("driverWallMs") for v in sv]), "maxFrameGapMs": CORE.summarize_values([v.get("frames", {}).get("maxGap") for v in sv]), "scaleAfter": CORE.summarize_values([v.get("scaleAfter") for v in sv])}
            sc["memory"] = {"heapAfterGCUsedBytes": CORE.summarize_values([r.get("post", {}).get("heapAfterGC", {}).get("usedSize") for r in valid]), "domNodes": CORE.summarize_values([r.get("post", {}).get("domCounters", {}).get("nodes") for r in valid]), "jsEventListeners": CORE.summarize_values([r.get("post", {}).get("domCounters", {}).get("jsEventListeners") for r in valid]), "cdpNodes": CORE.summarize_values([r.get("post", {}).get("metrics", {}).get("Nodes") for r in valid]), "cdpJSEventListeners": CORE.summarize_values([r.get("post", {}).get("metrics", {}).get("JSEventListeners") for r in valid])}
            sc["screenshots"] = [{"scenario": r["scenario"], "round": r["round"], "pre": r.get("pre", {}).get("screenshot", {}).get("sha256"), "post": r.get("post", {}).get("screenshot", {}).get("sha256")} for r in valid if r.get("pre", {}).get("screenshot") or r.get("post", {}).get("screenshot")]
            sc["pageErrors"] = sum(len(r.get("pre", {}).get("pageErrors", [])) + len(r.get("post", {}).get("pageErrors", [])) for r in valid)
            sc["externalRequests"] = sum(len(r.get("pre", {}).get("externalRequests", [])) + len(r.get("post", {}).get("externalRequests", [])) for r in valid)
        out["scenarios"][name] = sc
    return out

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--raw", type=Path, required=True); ap.add_argument("--out", type=Path, required=True); ap.add_argument("--label", default=""); a = ap.parse_args()
    d = json.loads(a.raw.read_text(encoding="utf-8"))
    out = summarize_raw_v2(d, label=a.label)
    a.out.parent.mkdir(parents=True, exist_ok=True); a.out.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"out": str(a.out), "buildIdentity": out.get("buildIdentity"), "scenarios": {k: {"valid": v["valid"], "samples": v["samples"], "expectedVisible": v["accounting"].get("expectedVisible"), "fullMounted": v["accounting"].get("fullMounted"), "dragMs": v["timings"].get("dragCard", {}).get("eventMs", {}).get("median"), "panMs": v["timings"].get("pan", {}).get("eventMs", {}).get("median"), "zoomMs": v["timings"].get("zoom", {}).get("driverWallMs", {}).get("median")} for k, v in out["scenarios"].items()}}, ensure_ascii=False, indent=2))

if __name__ == "__main__":
    main()
