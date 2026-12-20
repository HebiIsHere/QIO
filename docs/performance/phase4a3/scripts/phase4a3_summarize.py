# -*- coding: utf-8 -*-
"""Compute descriptive statistics of formal QIO Phase 4A3 rounds from raw JSON files only (no synthetic filling)."""
from __future__ import annotations
import json, math, statistics, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA = HERE.parent / "data"


def load(p):
    return json.loads(Path(p).read_text(encoding="utf-8"))


def med(vals):
    vals = [v for v in vals if isinstance(v, (int, float))]
    return round(statistics.median(vals), 3) if vals else None


def rng(vals):
    vals = [v for v in vals if isinstance(v, (int, float))]
    return [min(vals), max(vals)] if vals else None


def allv(vals):
    return [None if v is None else (round(v, 3) if isinstance(v, float) else v) for v in vals]


def stat(vals):
    vals = [v for v in vals if isinstance(v, (int, float))]
    return {"values": vals, "median": med(vals), "min": min(vals) if vals else None, "max": max(vals) if vals else None, "n": len(vals)}


def rounds_of(sc, n):
    return [load(DATA / sc / ("r%d" % i) / "round.json") for i in range(1, n + 1)]


def opening_metrics(rds):
    o = {"marks": {}}
    names = ["T0", "T1", "T2", "T3", "T4", "T5", "T7", "T8", "T9"]
    for nm in names:
        vals = [r.get("opening", {}).get("relativeMs", {}).get(nm) for r in rds]
        if any(v is not None for v in vals):
            o["marks"][nm] = stat(vals)
    # opening phase & errs
    o["phase"] = [r.get("opening", {}).get("phase") for r in rds]
    o["valid"] = [r.get("valid") for r in rds]
    o["invalidReasons"] = [r.get("invalidReasons") for r in rds]
    o["contentReqCount"] = stat([r.get("openingValidation", {}).get("attachmentContentRequestCount") for r in rds])
    o["contentBytes"] = stat([r.get("openingValidation", {}).get("attachmentContentBytes") for r in rds])
    return o


def resource_node(r):
    """Summarize a sample resource snapshot from the in-page resource probe."""
    s = r.get("snapshot") or {}
    dom = s.get("dom") or {}
    ci = ((dom.get("cardDomImages") or {}).get("cover") or {})
    url = s.get("url") or {}
    return {"dom": r.get("domCards"), "domImgCovers": r.get("imgCovers"), "imgReady": r.get("imgReady"), "imgError": r.get("imgLoadError"), "view": r.get("view"),
            "lite": r.get("lite"), "pageMemory": r.get("pageMemory"), "url": {"created": url.get("createdTotal"), "revoked": url.get("revokedTotal"), "active": url.get("activeUrls"), "activeBlobBytes": url.get("activeBlobBytes")},
            "decode": s.get("decode"), "imageBitmap": {k: (s.get("imageBitmap") or {}).get(k) for k in ["createCalls", "openEstimate", "closeCalls", "closedTrackedTotal", "peakOpenEstimate", "theoreticalDecodedBytesCreatedTotal"]},
            "theoreticalLoaded": ci.get("theoreticalDecodedBytesLoaded")}


def per_round_summaries():
    out = {}
    for sc, n in (("S0", 2), ("S1", 3), ("S2", 3), ("S3", 2)):
        rds = rounds_of(sc, n)
        rows = []
        for r in rds:
            row = {"round": r.get("round"), "valid": r.get("valid"), "invalidReasons": r.get("invalidReasons"), "opening": r.get("opening", {}).get("relativeMs"),
                   "openingPhase": r.get("opening", {}).get("phase"), "contentReads": r.get("openingValidation", {}).get("attachmentContentRequestCount"), "contentBytes": r.get("openingValidation", {}).get("attachmentContentBytes")}
            for key in ("M0", "M1", "M1b", "M2", "M3", "M5"):
                if key in r: row[key] = resource_node(r[key])
            ms = r.get("monitorSummaryFull") or {}
            row["monitor"] = {"peakRssBytes": ms.get("owned", {}).get("peak_rss_sum_bytes"), "peakPrivateBytes": ms.get("owned", {}).get("peak_private_sum_bytes"), "peakUssBytes": ms.get("owned", {}).get("peak_uss_sum_bytes"),
                              "sysCpuAvg": ms.get("system", {}).get("cpu_percent_avg"), "sysCpuPeak": ms.get("system", {}).get("cpu_percent_peak"), "ownedCpuAvg": ms.get("owned", {}).get("cpu_percent_avg"), "ownedCpuPeak": ms.get("owned", {}).get("cpu_percent_peak"),
                              "availMinGiB": ms.get("system", {}).get("vm_available_min_gib"), "samples": ms.get("sample_count"), "durationS": ms.get("duration_s"), "measurementPythonPeakRss": (ms.get("measurement_python") or {}).get("rss_bytes_peak"),
                              "hardExceed": ms.get("hard_exceedance_count"), "heuristicExceed": ms.get("heuristic_exceedance_count")}
            rows.append(row)
        out[sc] = rows
    return out


def gesture_rows(sc, n):
    by = {}
    rds = rounds_of(sc, n)
    for r in rds:
        g = r.get("gestures") or {}
        for s in g.get("segments", []):
            e = s["endSummary"]; a = s.get("action") or {}
            by.setdefault(s["label"], []).append({"round": r["round"], "durationMs": e["durationMs"], "samples": e["raf"]["samples"], "p50": e["raf"]["p50"], "p95": e["raf"]["p95"], "p99": e["raf"]["p99"], "max": e["raf"]["max"],
                                                   "over16_7": e["raf"]["over16_7"], "over33_3": e["raf"]["over33_3"], "over50": e["raf"]["over50"], "over100": e["raf"]["over100"], "over250": e["raf"]["over250"],
                                                   "longtaskCount": e["longtasks"]["overlapCount"], "longtaskTotalMs": e["longtasks"]["overlapTotalMs"], "longtaskMaxMs": e["longtasks"]["overlapMaxMs"],
                                                   "actionWallMs": a.get("wallMs"), "actionEvents": a.get("events") or a.get("dragEvents"), "ok": e["ok"]})
    return by


if __name__ == "__main__":
    out = {"rounds": per_round_summaries(), "gestures": {sc: gesture_rows(sc, n) for sc, n in (("S2", 3), ("S3", 2))}}
    print(json.dumps({"roundsOpening": {sc: [row["opening"] for row in rows] for sc, rows in out["rounds"].items()}}, ensure_ascii=False, indent=1))
