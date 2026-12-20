#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Recompute R4 closeout evidence only from committed historical raw and new raw files.

No browser/backend is launched. Never fabricates a pan sample or upgrades a
resource-invalid sample. Reports driver errors separately and retains raw JSON.
"""
from __future__ import annotations
import argparse, hashlib, json, math, statistics, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
DOC = HERE.parent
DATA = DOC / "data"
OUT = DATA / "closeout" / "r4-closeout-recompute.json"
BASE = "f339ef2cd65b7fab2904625aebd59e83a0b62ffc"
PROD = "5996e4a4c6e5c5c5e58ca2aa56c0d7c32329fb9f"
VALID = "VALID_RESOURCE_GUARD_OK"
INVALID = "INVALID_RESOURCE_LIMIT"


def load(p):
    return json.loads(Path(p).read_text(encoding="utf-8"))


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def stats(vals):
    vals = [float(v) for v in vals if isinstance(v, (int, float)) and not isinstance(v, bool)]
    return {"n": len(vals), "values": vals, "median": round(statistics.median(vals), 3), "min": min(vals), "max": max(vals)} if vals else {"n": 0, "values": [], "median": None, "min": None, "max": None}


def raw_marks(snap):
    assert snap["version"] == "4a3-opening-2", "new raw should be passive opening probe v2"
    auto = [m for m in snap["marks"] if m["source"] == "auto"]
    first = {}
    for m in auto:
        first.setdefault(m["name"], m)
    t0 = first["T0"]["t"]
    req_id = first["T2"]["detail"]["requestId"]
    req = next(r for r in snap["requests"] if r["id"] == req_id)
    assert req["kind"] == "board-state" and req["method"] == "GET" and req["boardId"] == snap["config"]["boardId"]
    assert first["T2"]["detail"]["boardId"] == req["boardId"] == first["T3"]["detail"]["boardId"]
    assert req["t0"] == first["T2"]["t"], "T2 must use raw request issue t0"
    assert req["tDone"] == first["T3"]["t"], "T3 must use raw request body done tDone"
    assert req["outcome"] == "done" and req["status"] == 200
    t4 = first["T4"]["t"]
    marks_ms = {k: round(m["t"] - t0, 3) for k, m in first.items()}
    return {"t0": t0, "marksMs": marks_ms, "rawClock": {k: m["t"] for k, m in first.items()},
            "targetRequest": {k: req.get(k) for k in ("id", "kind", "method", "boardId", "t0", "tResponse", "tDone", "status", "bytes", "outcome")},
            "requestDurationMs": round(req["tDone"] - req["t0"], 3),
            "correctedT3Ms": round(req["tDone"] - t0, 3),
            "correctedT2Ms": round(req["t0"] - t0, 3),
            "postResponseWaitToT4Ms": round(t4 - req["tDone"], 3),
            "t8MinusT4Ms": round(first["T8"]["t"] - t4, 3) if "T8" in first else None,
            "sameRequestId_T2_T3_TargetRequest": req["id"] == first["T2"]["detail"]["requestId"] == first["T3"]["detail"]["requestId"],
            "sameTargetBoard_T2_T3_TargetRequest_Config": req["boardId"] == first["T2"]["detail"]["boardId"] == first["T3"]["detail"]["boardId"] == snap["config"]["boardId"],
            "probeMeasurementMode": snap.get("measurementMode"), "probeDiagnosticEnabled": snap.get("diagnosticDecode", {}).get("enabled"),
            "probeDiagnosticCalls": snap.get("diagnosticDecode", {}).get("calls"),
            "T7ActiveDecode": first.get("T7", {}).get("detail", {}).get("activeDecode"), "T8ActiveDecode": first.get("T8", {}).get("detail", {}).get("activeDecode"),
            "T7Criteria": first.get("T7", {}).get("detail", {}).get("criteria"), "T8Criteria": first.get("T8", {}).get("detail", {}).get("criteria"),
            "T8StableFrames": first.get("T8", {}).get("detail", {}).get("stableFrames"), "T8ReadyCount": first.get("T8", {}).get("detail", {}).get("readyCount"),
            "targetImageCount": first.get("T8", {}).get("detail", {}).get("targetImageCount"), "targets": snap["config"].get("targetAttachmentIds")}


def historical_prefix():
    rows = {}
    for sc in ("S0", "S1", "S2", "S3"):
        rr = []
        for f in sorted((DATA / sc).glob("r*/opening.json")):
            s = load(f); reqs = s["requests"]
            m = {x["name"]: x for x in s["marks"] if x["source"] == "auto"}
            t0 = m["T0"]["t"]; t1 = m["T1"]["t"]; t2 = m["T2"]["detail"]["tIssue"]
            default_prefix = "/api/interactive/boards/board_default/"
            df = sorted([r for r in reqs if default_prefix in str(r.get("path", ""))], key=lambda r: r["t0"])
            assert len(df) == 6, (sc, f, [(r["kind"], r["path"]) for r in df])
            assert [r["method"] for r in df] == ["GET"] * 6
            assert all(r["tResponse"] is not None and r["tDone"] is not None and r["outcome"] == "done" for r in df)
            topic_req = next(r for r in reqs if r["kind"] == "topic-board")
            board_list = next(r for r in reqs if r["kind"] == "board-list")
            assert df[0]["kind"] == "board-state" and df[0]["boardId"] == "board_default"
            assert len({r["kind"] for r in df}) == 6 and all(a["tDone"] <= b["t0"] for a, b in zip(df, df[1:]))
            row = {"round": int(f.parent.name[1:]), "rawSha256": sha(f), "T1RelativeT0Ms": round(t1 - t0, 3), "T2RelativeT0Ms": round(t2 - t0, 3),
                   "T1ToT2SpanMs": round(t2 - t1, 3), "T1ToDefaultStateIssueMs": round(df[0]["t0"] - t1, 3),
                   "defaultStateRequestDurationMs": round(df[0]["tDone"] - df[0]["t0"], 3), "defaultChainDurationMs": round(df[-1]["tDone"] - df[0]["t0"], 3),
                   "defaultChainIssueToDone": [{"kind": r["kind"], "path": r.get("path"), "method": r["method"], "t0RelativeT0Ms": round(r["t0"] - t0, 3), "tDoneRelativeT0Ms": round(r["tDone"] - t0, 3), "durationMs": round(r["tDone"] - r["t0"], 3)} for r in df],
                   "afterDefaultChainUntilT2IssueMs": round(t2 - df[-1]["tDone"], 3), "topicBoardResolveMs": round(topic_req["tDone"] - topic_req["t0"], 3), "boardListMs": round(board_list["tDone"] - board_list["t0"], 3),
                   "topicBoardResolveStartsAfterT1Ms": round(topic_req["t0"] - t1, 3), "T2StartsAfterTopicBoardResolvedMs": round(t2 - topic_req["tDone"], 3)}
            rr.append(row)
        rows[sc] = {"rounds": rr, "medians": {k: stats([r[k] for r in rr]) for k in ("T1RelativeT0Ms", "T2RelativeT0Ms", "T1ToT2SpanMs", "T1ToDefaultStateIssueMs", "defaultStateRequestDurationMs", "defaultChainDurationMs", "afterDefaultChainUntilT2IssueMs")}}
    return {"method": "raw requests only; default chain = six default-board GET kinds from default state issue through executions done, sequential original timeline; not a savings estimate; T1ToT2 includes scheduling, topic-board resolve and board-list",
            "scenarios": rows}


def r4_audit():
    root = DATA / "closeout"
    allr = sorted([p for p in root.rglob("round.json")])
    invalid_tool = []; invalid_res=[]; raws=[]; normal=[]; other=[]
    for p in allr:
        rd = load(p); rel = str(p.parent.relative_to(root)).replace("\\", "/")
        rawp = p.parent / "opening.json"
        item = {"artifactsDir": rel, "purpose": rd.get("purpose"), "scenario": rd.get("scenario"), "round": rd.get("round"),
                "valid": rd.get("valid"), "sampleClassification": rd.get("sampleClassification"), "errors": rd.get("errors", []),
                "rawPresent": rawp.exists(), "started": rd.get("started", True)}
        if rawp.exists(): item["rawFileSha256"] = sha(rawp); item["rawRecordedExportSha256"] = rd.get("rawSnapshotSha256")
        if rd.get("resourceGuard"):
            g = rd["resourceGuard"]; item["resourceOutcome"] = g.get("outcome"); item["abortReasons"] = g.get("abortReasons", []); item["samplesSeen"] = g.get("samplesSeen", 0)
        if rawp.exists():
            raw = load(rawp); raws.append((item, raw, rd))
        if rd.get("sampleClassification") == INVALID:
            item["category"] = "invalid-resource-limit"; invalid_res.append(item)
        elif rd.get("valid") is True and rd.get("sampleClassification") == VALID:
            item["category"] = "valid-real-input"; normal.append(item)
        elif rd.get("sampleClassification") == "INVALID_OTHER_ERROR":
            item["category"] = "measurement-driver-error-not-resource-invalid"; invalid_tool.append(item)
        else: item["category"] = "other"; other.append(item)
    return {"schema": "qio-phase4a3-closeout-r4-recompute/v1", "baselineCloseout": BASE, "productionBaseline": PROD,
            "method": "all statistics and validity checks below from closeout raw opening.json and round.json only. No new launches; do not fill missing cells.",
            "roundFileInventory": [i for group in (normal, invalid_tool, invalid_res, other) for i in group]}


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--out", type=Path, default=OUT)
    a = ap.parse_args(); root = DATA / "closeout"; out = r4_audit()
    out["historicalContext"] = {"requestRecomputeFile": "data/closeout/r1-opening-recompute.json", "requestRecomputeScript": "scripts/closeout_r1_recompute.py",
        "correctedMedians": {sc: {k: v["median"] for k, v in load(root/"r1-opening-recompute.json")["scenarios"][sc]["medians"].items()} for sc in ("S0","S1","S2","S3")},
        "preTargetDefaultPrefix": historical_prefix(),
        "WARN_historicalR4_probeDifferences": "Historical T7/T8 distinct active decode() resolved criterion; new R4 passive is complete+naturalWidth/height>0+positive rect/intersection/style. Do not mix or infer a speed-up from method difference."}
    raw = []
    for item, s, rd in sorted([(x, y, z) for x, y, z in []], key=lambda t: t[0]): pass
    # inventory raw from all folder locations
    for p in sorted(root.rglob("opening.json")):
        rel = str(p.parent.relative_to(root)).replace("\\", "/")
        s = load(p); rd = load(p.parent/"round.json")
        # raw marks can be parsed even if probe strictly v2; report only our new raw
        par = raw_marks(s)
        entry = {"artifactsDir": rel, "rawFileSha256": sha(p), "wrapperRoundFileSampleClassification": rd.get("sampleClassification"),
                 "wrapperRoundFileValid": rd.get("valid"), "wrapperRoundErrors": rd.get("errors", []), "raw": par}
        if rel == "invalid-tooling-attempts/r1-passive-post-measure-driver-error":
            entry["evidenceClassification"] = "RAW_ONLY_OBSERVATION; wrapper round invalid due post-measure driver variable error; passive single-run raw fully readable; not counted as normal resource-guard-valid sample"
            entry["rawChecks"] = {"formalPassiveMode": par["probeMeasurementMode"] == "formal-passive-load-and-visibility", "diagnosticDisabled": par["probeDiagnosticEnabled"] is False, "probeActiveDecodeCallsZero": par["probeDiagnosticCalls"] == 0,
                                  "T2_T3MatchSameSuccessfulTargetRequest": par["sameRequestId_T2_T3_TargetRequest"] and par["sameTargetBoard_T2_T3_TargetRequest_Config"] and "t2EqualsRequestT0" not in par,
                                  "request_duration_T2_detail_equals_T3_detail": par["targetRequest"]["tDone"] == s["marks"][2]["detail"].get("tBodyDone"),
                                  "T7Passive": par["T7ActiveDecode"] is False, "T8Passive": par["T8ActiveDecode"] is False, "stableThreeFrames": par["T8StableFrames"] == 3 and par["T8ReadyCount"] == 8 and par["targetImageCount"] == 8,
                                  "passiveToolCriterionOnly": "formal passive" in par["T8Criteria"] and "not final decode/raster/composite proof" in par["T8Criteria"]}
            entry["toolingError"] = rd.get("errors")
            entry["postFormalDiagnostic"] = None
        elif rel == "S1/r3":
            entry["evidenceClassification"] = VALID
            entry["t6RealInputWitness"] = {"T6Input": rd.get("T6Input"), "T6Select": rd.get("T6Select"), "T6Pan": None,
                "T6InputRelativeT0Ms": round(rd["T6Input"] - par["t0"], 3), "T6SelectRelativeT0Ms": round(rd["T6Select"] - par["t0"], 3),
                "T6SelectMinusT6InputMs": round(rd["T6Select"] - rd["T6Input"], 3), "T8MinusT6SelectMs": round(par["rawClock"]["T8"] - rd["T6Select"], 3), "T7MinusT6SelectMs": round(par["rawClock"]["T7"] - rd["T6Select"], 3),
                "realInputAPIs": rd["realInput"]["actualBrowserAPIs"], "inputType": rd["realInput"]["type"], "point": rd["realInput"]["point"], "cardId": rd["realInput"]["cardId"],
                "hitReadyObservedRelativeT0Ms": round(rd["realInput"]["hitReady"]["observedAt"] - par["t0"], 3), "inputArmedRelativeT0Ms": round(rd["realInput"]["armedAt"] - par["t0"], 3),
                "selectionChanges": rd.get("selectionChangeAfterRealClick"), "trustedPointerEvents": [e for e in rd.get("afterInput", {}).get("inputs", []) if e["type"] in ("pointerdown", "mousedown", "pointerup", "mouseup", "click")],
                "notOverwrittenAfterInit": rd.get("notOverwrittenAfterInit"), "persistedSelected": rd.get("afterInitPersistence", {}).get("selected"),
                "editingCardsAfter": rd.get("afterInitPersistence", {}).get("editingCards"), "targetWasInT5": rd.get("targetTextCardWasInT5"), "pageErrors": rd.get("pageErrors"),
                "interpretation": "One real CDP trusted mousePressed after hit-test/visibility eligible; selected class changed and stayed after init. This is the first real input witness; selected state was confirmed before T8/T7 passive conditions. This does not mean the full press-release click event completed before T8 or that T6 is the theoretical earliest software-reactable instant."}
            entry["rawChecks"] = {"formalPassiveMode": par["probeMeasurementMode"] == "formal-passive-load-and-visibility", "diagnosticDisabledBeforeFreeze": par["probeDiagnosticEnabled"] is False,
                                  "probeActiveDecodeCallsZeroBeforeFreeze": par["probeDiagnosticCalls"] == 0, "sameRequestAndBoard": par["sameRequestId_T2_T3_TargetRequest"] and par["sameTargetBoard_T2_T3_TargetRequest_Config"],
                                  "T7Passive": par["T7ActiveDecode"] is False, "T8Passive": par["T8ActiveDecode"] is False, "T8StableFrames": par["T8StableFrames"], "T8ReadyCount": par["T8ReadyCount"]}
            diag = load(p.parent / "diagnostic-decode.json"); entry["postFormalDiagnostic"] = {"calls": diag["diagnosticDecode"]["calls"], "entries": len(diag["diagnosticDecode"]["entries"]), "measurementMode": diag["measurementMode"],
                "enabled": diag["diagnosticDecode"]["enabled"], "formalRawExportSha256Match": rd.get("diagnosticDecodeAfterFormal", {}).get("formalSnapshotSha256") == rd.get("rawSnapshotSha256"), "formalRawExportSha256": rd.get("diagnosticDecodeAfterFormal", {}).get("formalSnapshotSha256"),
                "formalRawPrettyFileSha256": sha(p), "noteOfHashDifference": "rawSnapshotSha256 is hash of the exported in-memory JSON string before pretty-printing; rawFileSha256 is of the committed pretty JSON. Match export hash, not pretty hash.", "diagnosticRawFileSha256": sha(p.parent / "diagnostic-decode.json")}
        elif rel == "invalid-tooling-attempts/r3-select-diagnostic-tool-error":
            entry["evidenceClassification"] = "INVALID_MEASUREMENT_ATTEMPT_NOT_NORMAL_PERFORMANCE_SAMPLE"
            entry["note"] = "real single click succeeded after T8 relative=%.3f; round.json has legacy fields and no normalized rawCheck schema from final lean driver. Driver-side diagnostic branch closed with KeyError; preserved for audit only, NOT T6 evidence." % rd["metricsMs"]["T6SelectMinusT0"]
        raw.append(entry)
    out["r4"] = raw
    audits = r4_audit()
    out["r4Inventory"] = {"totalRoundFiles": len(audits["roundFileInventory"]), "validRealInput": [x["artifactsDir"] for x in audits["roundFileInventory"] if x["category"] == "valid-real-input"],
        "rawOnlyPassiveObservationNotNormallyValid": ["invalid-tooling-attempts/r1-passive-post-measure-driver-error"], "invalidOtherToolingAttempts": [x["artifactsDir"] for x in audits["roundFileInventory"] if x["category"].startswith("measurement-driver-error")],
        "invalidResourceLimited": [x for x in audits["roundFileInventory"] if x["category"] == "invalid-resource-limit"], "normalStatsIncluded": ["S1/r3 only"], "unverified": ["T6Pan", "all-target passive condition for S2 (no new measurement)"]}
    # Resource maxima including all R4 attempts, and separately final valid r3 only. These are observations of the owned working-set sum, not exclusive RAM.
    ms_rows = []
    for p in sorted(root.rglob("monitor-summary.json")):
        s = load(p); sy = s.get("system", {}); ow = s.get("owned", {})
        r = {"source": str(p.relative_to(root)).replace("\\", "/"), "samples": s.get("sample_count"), "availableMinimumBytes": sy.get("vm_available_min_bytes"), "systemCpuPeakPercent": sy.get("cpu_percent_peak"),
             "ownedRssPeakBytes": ow.get("peak_rss_sum_bytes"), "ownedPrivatePeakBytes": ow.get("peak_private_sum_bytes"), "ownedUssPeakBytes": ow.get("peak_uss_sum_bytes"), "ownedCpuPeakSingleCorePercent": ow.get("cpu_percent_peak"),
             "ownedCpuPeakWholeMachinePercent": ow.get("cpu_percent_peak_whole_machine"), "ownedCpuAvgSingleCorePercent": ow.get("cpu_percent_avg"), "ownedCpuAvgWholeMachinePercent": ow.get("cpu_percent_avg_whole_machine"),
             "measurementPythonPeakRssBytes": (s.get("measurement_python") or {}).get("rss_bytes_peak"), "processCountPeak": ow.get("peak_process_count"), "hardExceedCount": s.get("hard_exceedance_count"), "heuristicExceedCount": s.get("heuristic_exceedance_count")}
        ms_rows.append(r)
    def aggregate(rows):
        if not rows: return {}
        out = {"monitorSummaries": len(rows), "samplesSum": sum(x["samples"] or 0 for x in rows)}
        for k in ("availableMinimumBytes", "systemCpuPeakPercent", "ownedRssPeakBytes", "ownedPrivatePeakBytes", "ownedUssPeakBytes", "ownedCpuPeakSingleCorePercent", "ownedCpuPeakWholeMachinePercent", "ownedCpuAvgSingleCorePercent", "ownedCpuPeakWholeMachinePercent", "measurementPythonPeakRssBytes", "processCountPeak"):
            vals = [x[k] for x in rows if isinstance(x.get(k), (int, float))]; out[k + ("Min" if k == "availableMinimumBytes" else "Max")] = max(vals) if k == "availableMinimumBytes" else max(vals) if vals else None
            if k == "availableMinimumBytes" and vals: out["availableMinimumBytes"] = min(vals)
        return out
    valid_rows = [x for x in ms_rows if x["source"] == "S1/r3/monitor-summary.json"]
    out["r4Resource"] = {"allR4MonitorRows": ms_rows, "allR4Max": aggregate(ms_rows), "validFinalR3": aggregate(valid_rows), "units": {"RSS": "bytes, owned working-set sum (shared pages can be counted more than once); not exclusive physical RAM", "CPU": "systemCpuPeak is whole machine percent; ownedCpuPeakWholeMachinePercent is own CPU/16 cores; ownedCpuPeakSingleCorePercent uses 100=1 logical core and can exceed100"}}
    # Guard status in final r3; single-sample >25% task budget is visible and not claimed as sustained <=25 budget.
    g = load(root/"S1/r3/resource-guard.json")
    out["r4Resource"]["validFinalR3"]["guardStreaks"] = {k: g.get(k) for k in ("outcome", "abortReasons", "streakMaxima", "maxima", "lagDoesNotAloneAbort", "sampleValid")}
    out["r4Resource"]["inventoryDescription"] = "All R4 monitor summaries includes invalid resource-limit attempts made under an overbroad provisional sampling-latency-only stop rule (removed after inspection); they remain INVALID and excluded from normal stats. Max including invalid attempts: see allR4Max; final valid r3 separately."
    out["attemptCounts"] = {"r4BrowserExecutedAttempts": len(audits["roundFileInventory"]), "r4RawOpeningFiles": len(raw), "r4ValidResourceGuardRound": len(out["r4Inventory"]["validRealInput"]),
        "r4InvalidResourceLimitAttempts": len([x for x in audits["roundFileInventory"] if x["category"] == "invalid-resource-limit"]), "r4ToolingErrorAttempts": len([x for x in audits["roundFileInventory"] if x["category"].startswith("measurement-driver-error") or x["category"] == "other"]),
        "r4PanValidRounds": 0, "r4SelectValidRounds": 1, "r4PassiveRawReadable": 1, "r4NormalStatIncludedRounds": ["S1/r3"],
        "note": "Attempts include tooling-error runs before the final selection success; all invalid attempts were preserved in invalid subdirectories. Only S1/r3 is a normal VALID_RESOURCE_GUARD_OK sample. Raw-only passive r1 observation is audit-only; do not count invalid attempts as valid. No new test for B2 or other scenarios."}
    a.out.parent.mkdir(parents=True, exist_ok=True); a.out.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    print("wrote", a.out, "bytes", a.out.stat().st_size)
    print("R4 raw", [(x["artifactsDir"], x.get("evidenceClassification"), x["raw"].get("marksMs"), x["raw"].get("requestDurationMs"), x["raw"].get("postResponseWaitToT4Ms")) for x in raw])
    print("R4 resource all max", out["r4Resource"]["allR4Max"], "valid r3", out["r4Resource"]["validFinalR3"])
    print("HISTORICAL PREFIX", {sc: {k: v["median"] for k, v in r["medians"].items()} for sc, r in out["historicalContext"]["preTargetDefaultPrefix"]["scenarios"].items()})
    print("COUNTS", out["attemptCounts"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
